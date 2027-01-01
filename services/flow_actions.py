# -*- coding: utf-8 -*-
"""同步路由与异步任务共用的「动作实现」（2027-01-01 审核修复 P2-5）。

以前同一个动作写了两份：同步（web/flow.py、web/resume.py、web/interview.py）与
异步（routes_analyze._run_*）。两边注释里反复出现「异步此前漏了 / 同步没缓存」这类
漂移——每次改一处都要记得另一处。现在把「校验 + 缓存 + 写会话 + 失效 + 记账 + 轨迹」
收在这里；两条路径只差：
  - 同步：拿结果后渲染模板 / 重定向；
  - 异步：额外推进阶段（thinking.set_stage）、返回 url_for。
错误统一用 LLMError 抛出（调用方照旧各自 flash / 写 error 状态）。
"""
from __future__ import annotations

import copy
import time

from llm import LLMError
from services import cache_util, runlog
from services.session_keys import invalidate
from services.trail_util import job_title_from_jd, safe_append_trail

# 问卷式简历生成的字段（同步 /resume/build/submit 与异步 build 共用）
BUILD_KEYS = ("basic", "education", "experience", "skills", "awards", "summary")


def resume_text(data: dict) -> str:
    """当前这份简历的正文（_plain 优先，兼容旧会话的 _raw）。"""
    return (data.get("resume_plain") or data.get("resume_raw") or "").strip()


def ensure_not_stale(sid) -> None:
    """后台任务写回会话前先确认自己没被同一会话的新任务取代（2027-01-02 干净评审 P2-3）。

    同步路由（没有任务上下文）永远不 stale；看门狗判死 / 用户换输入重跑后，
    旧线程算完也会在这里被拦住，不覆盖新结果。抛 detail="stale" 的 LLMError。
    """
    try:
        import thinking

        if thinking.task_is_stale(sid):
            raise LLMError(
                "这一次分析已被更新的一次操作取代，结果没有写进会话。", kind="error", detail="stale"
            )
    except LLMError:
        raise
    except Exception:  # noqa: BLE001 —— 判定失败不影响正常流程
        return


def apply_resume_edit(data: dict, form, sid: str | None = None) -> str:
    """把简历编辑表单的正文写回会话；只有真的改了才作废旧下游。返回编辑后的正文。

    同步 /resume/update 与异步 diagnose（resume_view 的「保存并去诊断」）共用。
    逐字段优先、整段文本兜底、内容没变不失效——规则在 services.resume_form。
    """
    from services.resume_form import resolve_edited_text

    edited = resolve_edited_text(form or {}, data.get("resume_plain") or "")
    if not edited:
        return ""
    ensure_not_stale(sid)
    unchanged = edited.strip() == (data.get("resume_plain") or "").strip()
    data["resume_plain"] = edited
    data["resume_raw"] = edited
    if not unchanged:
        invalidate(data, "resume", sid=sid)
        # 用户手改过 → 不再是「问卷生成」那份，来源标记作废
        data.pop("resume_origin", None)
    return edited


def extract(data: dict, sid: str | None, raw: str) -> tuple[dict, bool]:
    """简历正文 → 结构化 JSON（带会话级缓存）。返回 (structured, 是否命中缓存)。

    同步 /resume/extract 与异步 extract 共用（以前同步版没接缓存）。
    """
    from services.extract import extract_structured, format_plain

    raw = (raw or "").strip()
    if not raw:
        raise LLMError("请先上传简历。", kind="error")
    with runlog.action("extract"):
        structured, hit = cache_util.cached(sid, "extract", (raw,), lambda: extract_structured(raw))
        if hit:
            runlog.record("extract", duration_ms=0, ok=True, cache_hit=True)
    ensure_not_stale(sid)
    data["structured"] = structured
    data["resume_plain"] = format_plain(structured)
    return structured, hit


def diagnose(data: dict, sid: str | None = None) -> tuple[dict, bool]:
    """简历诊断（带会话级缓存）。返回 (诊断结果, 是否命中缓存)。"""
    from services.diagnosis import diagnose as _diagnose

    plain = resume_text(data)
    if not plain:
        raise LLMError("请先上传简历。", kind="error")
    with runlog.action("diagnose"):
        result, hit = cache_util.cached(sid, "diagnose", (plain,), lambda: _diagnose(plain))
        if hit:
            runlog.record("diagnose", duration_ms=0, ok=True, cache_hit=True)
    ensure_not_stale(sid)
    data["diagnosis"] = result
    safe_append_trail("diagnosis", result.get("score"), cache_hit=hit)
    return result, hit


def resolve_jd(form, upload: dict | None = None) -> str:
    """从「上传的 JD 文件」或「粘贴的文本」取 JD 正文。

    upload: {"name": 文件名, "data": 字节} 或 None（同步/异步在各自线程里先把文件
    读成字节，解析失败抛 JDParseError，由调用方转成用户能看懂的提示）。
    """
    from services.resume_form import parse_jd_upload

    upload = upload or {}
    jd = ""
    if upload.get("name") and upload.get("data") is not None:
        jd = parse_jd_upload(upload, lambda: upload.get("data") or b"")
    if not (jd or "").strip():
        jd = (form.get("jd") if form is not None else "") or ""
    return (jd or "").strip()


def match(data: dict, sid: str | None, jd: str) -> tuple[dict, bool]:
    """简历 × JD 匹配（带缓存、JD 变化时作废旧下游）。返回 (匹配结果, 是否命中缓存)。"""
    from resume_parser import MAX_RESUME_CHARS, trunc_note
    from services.matching import match_jd

    jd = (jd or "").strip()
    if not jd:
        raise LLMError("请上传 JD 文件或直接粘贴岗位 JD。", kind="error")
    plain = resume_text(data)
    if not plain:
        raise LLMError("请先上传简历。", kind="error")
    if len(jd) > MAX_RESUME_CHARS:
        raise LLMError(
            f"JD 文本过长（{len(jd)} 字，上限 {MAX_RESUME_CHARS} 字）。"
            "请精简 JD 内容后重试，或将最核心的职责/要求写在前面。",
            kind="error",
        )
    # 只有 JD 真的变了才作废旧下游；同一个 JD 重跑匹配不应把报告清掉
    jd_changed = (data.get("jd") or "").strip() != jd
    if jd_changed:
        # 清缓存之前先判 stale（2027-01-02 验收修复 P1-2）：被取代的旧任务不能
        # 把新任务刚写进缓存的匹配结果顺手删掉。
        ensure_not_stale(sid)
        # JD 内容变了 → 会话输入版本 +1：其它动作正在跑的任务也不能再写回。
        try:
            import thinking

            thinking.bump_epoch(sid)
        except Exception:  # noqa: BLE001
            pass
        # 先清缓存再计算：旧岗位的匹配/问答结果已无复用价值，且必须赶在 compute
        # 之前清——否则刚写进去的新结果会被后面的 invalidate 顺手连锅端掉。
        cache_util.drop_sid(sid)
    with runlog.action("match"):
        result, hit = cache_util.cached(sid, "match", (plain, jd), lambda: match_jd(plain, jd))
        if hit:
            runlog.record("match", duration_ms=0, ok=True, cache_hit=True)
    ensure_not_stale(sid)
    data["trunc_note"] = trunc_note(len(jd), kind="jd")
    data["jd"] = jd
    if jd_changed:
        # 刻意不传 sid：缓存在上面已经清过，传了会把刚写进去的新结果一起删掉。
        invalidate(data, "jd")
    data["match"] = result
    return result, hit


def questions(data: dict, sid: str | None = None) -> tuple[list, bool]:
    """生成面试题（带缓存）。返回 (题目列表, 是否命中缓存)。

    同简历同 JD、且用户正在作答时保留答题状态（"回来继续答"而不是"重新开始"）；
    新题目才初始化访谈状态并作废旧回答/旧报告/旧训练。
    KB 为空抛带 detail=KB_EMPTY_DETAIL 的 LLMError，调用方各自决定怎么提示。
    """
    from services import qaudit
    from services.interview import generate_questions, init_state

    plain = resume_text(data)
    jd = (data.get("jd") or "").strip()
    if not plain:
        raise LLMError("请先上传简历。", kind="error")
    if not jd:
        raise LLMError("请先粘贴岗位 JD。", kind="error")

    # dev 关闭时 collect=None，调用链与以前一致；开启时才采集中间过程。
    collect = {} if qaudit.enabled() else None
    if collect is None:
        calculate = lambda: generate_questions(plain, jd)  # noqa: E731
    else:
        calculate = lambda: generate_questions(plain, jd, collect=collect)  # noqa: E731
    with runlog.action("questions"):
        qs, hit = cache_util.cached(sid, "questions", (plain, jd), calculate)
        if hit:
            runlog.record("questions", duration_ms=0, ok=True, cache_hit=True)
    if collect is not None and not hit:
        # 缓存命中没调 generate，不能写一条空记录；写盘失败不影响出题。
        try:
            qaudit.record_questions(collect)
        except Exception:  # noqa: BLE001
            pass
    ensure_not_stale(sid)

    # 题目没变、而且用户已经在答：这是"回来继续答"，不是"重新开始"。
    # 以前只有同步路由有这段判断，异步路径无条件重置 → 从进度页点「去模拟面试」
    # 转一圈，已答的题全被清空（2027-01-01 合并时一并统一）。
    existing = data.get("questions")
    in_progress = (
        isinstance(existing, list)
        and existing
        and [q.get("q") for q in existing if isinstance(q, dict)]
        == [q.get("q") for q in qs if isinstance(q, dict)]
        and isinstance(data.get("interview_state"), dict)
        and (data["interview_state"].get("exchanges") or data.get("answers"))
        and not data.get("report")
    )
    data["questions"] = qs
    data.setdefault("followup_mode", "deep")
    if in_progress:
        return qs, hit
    data["interview_state"] = init_state(qs)
    data.pop("answers", None)
    data.pop("report", None)
    data.pop("train", None)
    # 范文也是按 q1..q6 存在会话里的：新一轮的题号不变，不一起清就会看到
    # 上一轮回答对应的范文（流式接口优先读 data["demo_answers"]）。
    data.pop("demo_answers", None)
    return qs, hit


def evaluate(data: dict, sid: str | None = None, form=None) -> dict:
    """评估面试回答 → 报告（写回 data['answers'] / data['report'] 与分数轨迹）。"""
    from services import qaudit
    from services.interview import collect_answers, evaluate_answers

    questions = data.get("questions", [])
    if not questions:
        raise LLMError("请先进入模拟面试。", kind="error")
    # 快照：评估是「读后生成」。深拷贝隔离嵌套引用，避免并发答题线程写到半截。
    state = copy.deepcopy(data.get("interview_state") or {})
    answers = collect_answers(questions, state, form)
    # 防御：一条作答都没有时不要生成报告（否则产出基于空答案的错误结论）
    if not any((a.get("turns") or (a.get("answer") or "").strip()) for a in answers):
        raise LLMError(
            "还没有任何作答内容，无法生成评估报告。若面试题目是上一次会话的，请重新生成问题后再作答。",
            kind="error",
        )
    collect = {} if qaudit.enabled() else None
    with runlog.action("evaluate"):
        if collect is None:
            report = evaluate_answers(questions, answers)
        else:
            report = evaluate_answers(questions, answers, collect=collect)
    if collect is not None:
        try:
            qaudit.record_evaluate(collect)
        except Exception:  # noqa: BLE001
            pass
    ensure_not_stale(sid)
    data["answers"] = answers
    data["report"] = report
    safe_append_trail(
        "interview",
        report.get("overall_score"),
        job_title_from_jd(data.get("jd")),
        mode=data.get("followup_mode") or "deep",
        question_count=len(questions),
    )
    data.pop("train", None)
    # 重新评估 → 上一次报告期间生成的范文不再对应这轮回答，一起清掉
    # （同步接口按对话指纹缓存会自己重算；流式接口读的是 data["demo_answers"]）。
    data.pop("demo_answers", None)
    return report


def optimize(data: dict, sid: str | None = None) -> str:
    """按目标岗位重写简历关键段落，写回 data['optimized'] 并返回。"""
    from services.optimize import optimize_resume

    plain = resume_text(data)
    jd = (data.get("jd") or "").strip()
    if not plain:
        raise LLMError("请先上传简历。", kind="error")
    with runlog.action("optimize"):
        optimized = optimize_resume(plain, jd)
    ensure_not_stale(sid)
    data["optimized"] = optimized
    return optimized


def build(data: dict, sid: str | None, form) -> str:
    """问卷回答 → 规范文本简历（写回会话并作废旧下游）。"""
    from services.build_resume import build_resume

    answers = {k: ((form.get(k) if form is not None else "") or "").strip() for k in BUILD_KEYS}
    if not any(answers.values()):
        raise LLMError(
            "请至少填写一个板块（基本信息/教育/经历/技能/奖项/自我评价）。", kind="error"
        )
    with runlog.action("build"):
        text = build_resume(answers)
    ensure_not_stale(sid)
    data["resume_plain"] = text
    data["resume_raw"] = text
    data["resume_origin"] = "build"  # 标记由问卷生成，便于溯源说明
    invalidate(data, "build", sid=sid)
    return text
