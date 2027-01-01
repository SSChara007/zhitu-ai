# -*- coding: utf-8 -*-
"""模拟面试：出题、逐题对话、评估提交、本机复盘与流式答题接口。

负责：/interview、/interview/{start,play,answer,
followup_answer,skip_followup,mode,next,submit,answer_stream}、
/interview/history{,/save,/delete}。URL、endpoint 名与处理逻辑均保持不变。

状态迁移全部委托给 services/interview_flow.py；本模块只负责
「取参数 → 调状态机 → 写回会话 → 跳转」。
"""

import time

import config
from flask import flash, jsonify, redirect, render_template, request, session as flask_session, url_for
from markupsafe import Markup

from services import cache_util, qaudit, runlog
from services.interview import FOLLOWUP_LIMITS, init_state
from services.interview_flow import (
    advance,
    current_index,
    ensure_exchange,
    set_mode,
    skip_followup,
    submit_answer,
    submit_followup,
)
from services.report_actions import derive as derive_report_actions
from services.viz import followup_timeline, score_strip
from web.common import (
    job_title_from_jd,
    kb_empty_html,
    safe_append_trail,
    sse,
    stream_response,
    unpack_deps,
)


def _turns_by_qid(exchanges) -> dict:
    """报告页用：按题号取「这题的完整追问对话」+ 收尾理由。

    会话里的 exchanges 在评估后仍然保留（训练对话会被清，但访谈对话不在
    data.pop("train") 里），所以逐题卡片可以直接回放这题是怎么被追问下来的。
    """
    out: dict = {}
    for ex in exchanges or []:
        if not isinstance(ex, dict):
            continue
        qid = ex.get("qid")
        turns = [t for t in (ex.get("turns") or []) if isinstance(t, dict)]
        if qid and turns:
            out[qid] = {
                "turns": turns,
                "closing_reason": str(ex.get("closing_reason") or ""),
            }
    return out


def register(app, deps=None):
    """注册模拟面试全部路由。app 为已构造的 Flask 实例。

    deps: _get_session / _flash_redirect 由 app.py 注入，与 context_processor
          及其它 web 模块共用同一份会话存储（禁止反向导入 app 模块）。
    """
    d = unpack_deps(deps, "_get_session", "_flash_redirect")
    _get_session = d._get_session
    _flash_redirect = d._flash_redirect

    @app.route("/interview/start")
    def interview_start():
        """生成面试问题。"""
        data = _get_session()
        ok, hint = config.check_api_key()
        if not ok:
            return _flash_redirect(hint, "index", category="error", setup=1)
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        jd = data.get("jd", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")
        if not jd.strip():
            return _flash_redirect("请先粘贴岗位 JD。", "jd_page")

        from llm import LLMError
        from services.interview import KB_EMPTY_DETAIL, generate_questions, init_state

        # 同简历 + 同 JD 再次生成必须命中缓存：题目是判定型结果，
        # 重新出题既慢又没有意义，还会把用户已答的内容清掉。
        sid = flask_session.get("sid")
        # dev 关闭时连空 dict 都不分配，也不改调用链：calculate 仍是原来的两参调用。
        collect = {} if qaudit.enabled() else None
        t0 = time.time()
        if collect is None:
            calculate = lambda: generate_questions(plain, jd)
        else:
            calculate = lambda: generate_questions(plain, jd, collect=collect)
        try:
            with runlog.action("questions"):
                questions, _hit = cache_util.cached(
                    sid, "questions", (plain, jd), calculate,
                )
                if _hit:
                    runlog.record("questions", duration_ms=0, ok=True, cache_hit=True)
        except LLMError as e:
            # 题库为空是用户可自行修复的状态：给可点的 /kb 链接，而不是磁盘路径。
            if getattr(e, "detail", "") == KB_EMPTY_DETAIL:
                flash(Markup(kb_empty_html()), "error")
                return redirect(url_for("jd_page"))
            return _flash_redirect(str(e), "jd_page")
        # 缓存命中时根本没调 generate，collect 还是空 dict，不能记成一次出题。
        # 采集/写盘异常一律吞掉：质量统计不能把已经生成好的题目打回上一步。
        if collect is not None and not _hit:
            try:
                qaudit.record_questions(collect)
            except Exception:
                pass
        # 题目没变、而且用户已经在答：这是"回来继续答"，不是"重新开始"。
        # 以前无条件重置 state → 从进度页点「去模拟面试」转一圈，
        # 已答的题全被清空，用户看到的是"我刚才写的没了"。
        existing = data.get("questions")
        in_progress = (
            isinstance(existing, list) and existing
            and [q.get("q") for q in existing if isinstance(q, dict)] == [q.get("q") for q in questions if isinstance(q, dict)]
            and isinstance(data.get("interview_state"), dict)
            and (data["interview_state"].get("exchanges") or data.get("answers"))
            and not data.get("report")
        )
        if in_progress:
            # 只补上可能缺失的题目，保留答题状态
            data["questions"] = questions
            data.setdefault("followup_mode", "deep")
            return redirect(url_for("interview_play"))
        data["questions"] = questions
        data["interview_state"] = init_state(questions)  # 逐题对话状态初始化
        # 模式是会话级偏好：用户切过就一直沿用，没切过默认深度追问。
        data.setdefault("followup_mode", "deep")
        # 新题目 → 旧回答/旧报告/旧训练失效
        data.pop("answers", None)
        data.pop("report", None)
        data.pop("train", None)
        elapsed = round(time.time() - t0, 1)
        return redirect(url_for("interview_play"))

    # ---------- v3.0 反馈3：逐题对话式模拟面试 ----------

    @app.route("/interview/play")
    def interview_play():
        """逐题对话页：展示当前题 + 已完成对话历史 + 回答框 + 追问/下一题按钮。"""
        data = _get_session()
        # 快照方案：读方浅拷贝（R7）。渲染时后台线程可能仍在写 interview_state
        # （评估的 background 线程 / 另一标签页答题），浅拷贝隔离顶层 list/dict
        # 引用，保证 idx / current / done 取自同一时刻，避免读到半截状态。
        import copy

        state = copy.copy(data.get("interview_state") or {})
        exchanges = list(state.get("exchanges") or [])
        if not exchanges:
            # 没有访谈态：引导先生成问题（若已有旧 questions 则重建状态）
            questions = data.get("questions", [])
            if questions:
                data["interview_state"] = init_state(questions)
                state = data["interview_state"]
                exchanges = list(state.get("exchanges") or [])
            else:
                return _flash_redirect("请先生成面试问题。", "interview_start")
        idx = current_index(state)
        cur = exchanges[idx] if exchanges else None
        # 旧会话没有 followups/rounds/pending：渲染前补齐，模板与状态机读到同一套字段。
        for ex in exchanges:
            ensure_exchange(ex)
        mode = data.get("followup_mode")
        if mode not in FOLLOWUP_LIMITS:
            mode = "deep"
        return render_template(
            "interview.html",
            state=state,
            exchanges=exchanges,
            current=cur,
            idx=idx,
            total=len(exchanges),
            done=bool(state.get("done")),
            followup_mode=mode,
            followup_limit=FOLLOWUP_LIMITS[mode],
            report=data.get("report"),
            # 已答了几题：页面用它决定要不要给"不答了，先生成报告"的出口。
            answered_count=sum(
                1 for ex in exchanges
                if (ex.get("turns") or []) and (ex.get("answer") or "").strip()
            ),
        )

    @app.route("/interview/answer", methods=["POST"])
    def interview_answer():
        """保存当前题首次作答，状态迁移交给 interview_flow.submit_answer。"""
        data = _get_session()
        state = data.get("interview_state") or {}
        if not (state.get("exchanges") or []):
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        skip = request.form.get("skip") == "1"
        text = (request.form.get("answer", "") or "").strip()
        if not text and not skip:
            return _flash_redirect("还没写内容，写一句再提交吧。", "interview_play")
        # 这里可能触发一次「还要不要追问」的模型判定；skip/空文本不会调模型，
        # 因此不会产生账本行（账本按真实调用记，不按动作范围记）。
        with runlog.action("followup"):
            submit_answer(data, state, text, skip)
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/followup_answer", methods=["POST"])
    def interview_followup_answer():
        """提交追问回答；继续追问还是收尾推进由 interview_flow.submit_followup 决定。"""
        data = _get_session()
        state = data.get("interview_state") or {}
        if not (state.get("exchanges") or []):
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        skip = request.form.get("skip") == "1"
        text = (request.form.get("answer", "") or "").strip()
        with runlog.action("followup"):
            submit_followup(data, state, text, skip)
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/skip_followup", methods=["POST"])
    def interview_skip_followup():
        """用户点「够了，进入下一题」：结束本题追问并直接推进。"""
        data = _get_session()
        state = data.get("interview_state") or {}
        if not (state.get("exchanges") or []):
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        skip_followup(state)
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/mode", methods=["POST"])
    def interview_mode():
        """切换追问模式。只认 fast/deep，非法值静默忽略（保持当前设置）。"""
        data = _get_session()
        set_mode(data, (request.form.get("mode") or "").strip())
        return redirect(url_for("interview_play"))

    @app.route("/interview/next", methods=["POST"])
    def interview_next():
        """推进到下一题（或最后一题答完标记 done）。纯会话操作，不调模型。"""
        data = _get_session()
        state = data.get("interview_state") or {}
        if not (state.get("exchanges") or []):
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        advance(state, current_index(state))
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/submit", methods=["POST"])
    def interview_submit():
        """提交面试回答 → 生成评估报告。（v3.0 支持多轮对话；兼容旧单轮全量表单）"""
        data = _get_session()
        questions = data.get("questions", [])
        if not questions:
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        from services.interview import collect_answers, evaluate_answers
        import copy
        # 快照方案：浅拷贝（R7）。评估是「读后生成」，不写访谈态；拷贝隔离顶层，
        # 避免与并发答题线程读到同一份正在被 append 的 exchanges，保证 answers 一致。
        state = copy.copy(data.get("interview_state") or {})
        answers = collect_answers(questions, state, request.form)
        # 防御：一条作答都没有时不要生成报告（否则产出基于空答案的错误结论），对齐异步 _run_evaluate
        if not any((a.get("turns") or (a.get("answer") or "").strip()) for a in answers):
            return _flash_redirect(
                "还没有作答内容，先答一题再生成报告吧（如果题目是上一次会话留下的，重新生成一次题目即可）。",
                "interview_start",
            )
        data["answers"] = answers

        from llm import LLMError

        # dev 关闭时 collect 为 None：evaluate_answers 内部所有计数短路。
        collect = {} if qaudit.enabled() else None
        t0 = time.time()
        try:
            # 评估内部可能自己重试一次（两次 chat 调用）——账本按真实模型调用
            # 各记一行，而不是把整段评估合并成一行。
            with runlog.action("evaluate"):
                if collect is None:
                    report = evaluate_answers(questions, answers)
                else:
                    report = evaluate_answers(questions, answers, collect=collect)
        except LLMError as e:
            return _flash_redirect(str(e), "interview_start")
        if collect is not None:
            try:
                qaudit.record_evaluate(collect)
            except Exception:
                pass
        data["report"] = report
        # 评估成功后自动累积分数轨迹（岗位取 JD 首行）。写轨迹是旁路统计，
        # 失败由 safe_append_trail 静默兜底，绝不影响报告返回。
        safe_append_trail(
            "interview",
            report.get("overall_score"),
            job_title_from_jd(data.get("jd")),
            mode=data.get("followup_mode") or "deep",
            question_count=len(questions),
        )
        # 新报告 → 旧的逐题训练对话失效（重新开练）
        data.pop("train", None)
        elapsed = round(time.time() - t0, 1)
        exchanges = state.get("exchanges") or []
        return render_template(
            "report.html",
            report=report,
            elapsed=elapsed,
            questions=questions,
            train=data.get("train", {}),
            actions=derive_report_actions(report, questions),
            viz_strip=score_strip(report, questions),
            viz_timeline=followup_timeline(exchanges),
            turns_by_qid=_turns_by_qid(exchanges),
        )

    # ---------- 面试复盘：可选的本地历史 ----------
    # 只有用户在报告页显式勾选（enabled=1）才会写盘；未勾选时明确告知「没有保存」。

    def _history_answer_text(answer: dict) -> str:
        """把一题的作答整理成纯文本：多轮时只取用户说的话，不含 AI 追问。"""
        answer = answer if isinstance(answer, dict) else {}
        turns = answer.get("turns") or []
        texts = [
            (t.get("text") or "").strip()
            for t in turns
            if isinstance(t, dict) and t.get("role") == "user"
        ]
        texts = [t for t in texts if t]
        if texts:
            return "\n".join(texts)
        return (answer.get("answer") or "").strip()

    @app.route("/interview/history/save", methods=["POST"])
    def interview_history_save():
        """把当前会话的面试结果保存到本机（用户勾选后才落盘）。"""
        data = _get_session()
        if not data.get("report"):
            return _flash_redirect(
                "当前没有可保存的评估报告，请先完成一次模拟面试。", "interview_start"
            )
        if request.form.get("enabled") != "1":
            return _flash_redirect(
                "未勾选「保存到本机」，本次没有写入任何记录。", "interview_result"
            )

        from store.history import append_record

        questions = data.get("questions") or []
        answers = data.get("answers") or []
        answer_texts = [
            _history_answer_text(answers[i] if i < len(answers) else {})
            for i in range(len(questions))
        ]
        # 只截 JD 前 80 字做「目标岗位」标识，目的不是保存 JD 全文。
        job_title = " ".join((data.get("jd") or "").split())[:80]
        append_record(
            {
                "job_title": job_title,
                "questions": [
                    (q.get("q") or "") if isinstance(q, dict) else str(q)
                    for q in questions
                ],
                "answers": answer_texts,
                "report": data.get("report"),
            }
        )
        return _flash_redirect(
            "已保存到本机，可在「面试复盘」查看", "interview_result", category="ok"
        )

    @app.route("/interview/history/delete", methods=["POST"])
    def interview_history_delete():
        """删除单条或全部本地记录：id 为空表示删全部。"""
        from store.history import delete_all, delete_one

        record_id = (request.form.get("id") or "").strip()
        if record_id:
            delete_one(record_id)
        else:
            delete_all()
        return redirect(url_for("interview_history_page"))

    @app.route("/interview/history")
    def interview_history_page():
        """面试复盘页：只读本机 JSON，不调用模型、不发网络请求。"""
        from store import trail
        from store.history import load_all

        # 页面只露最近 10 个点；完整序列留给后面的成长曲线。
        return render_template(
            "history.html",
            records=load_all(),
            trail_points=trail.load_all()[-10:],
        )

    @app.route("/trail/clear", methods=["POST"])
    def trail_clear():
        """清空分数轨迹，但不动面试复盘记录（两个文件互不影响）。"""
        from store import trail

        trail.delete_all()
        return redirect(url_for("interview_history_page"))

    @app.route("/interview/answer_stream", methods=["POST"])
    def interview_answer_stream():
        """答题 → 追问（流式版）。前端当前未接线，接口形状保留。

        多轮判定要先看完整对话与已问列表，模型返回的是「问不问 + 问什么」的 JSON，
        没法逐字边判边吐，所以这里同步判定完再把追问作为一整块 SSE 推回去。
        """
        data = _get_session()
        state = data.get("interview_state") or {}
        exchanges = state.get("exchanges") or []
        if not exchanges:
            return jsonify({"error": "请先进入模拟面试。"}), 400

        text = (request.form.get("answer", "") or "").strip()
        if not text:
            return jsonify({"error": "还没写内容，写一句再提交吧。"}), 400

        idx = current_index(state)
        ex = ensure_exchange(exchanges[idx])
        q = next((x for x in data.get("questions", []) if x.get("id") == ex.get("qid")), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400

        with runlog.action("followup"):
            submit_answer(data, state, text, False)
        # 这个接口只负责取追问、不负责翻页：旧实现在判定后把 idx 钉回当前题，
        # 这里保持同样结果（submit_answer 的 advance 先走、随后被覆盖）。
        state["idx"] = idx
        data["interview_state"] = state
        prompt = ex.get("followup_prompt") if ex.get("pending") else ""

        def gen():
            if prompt:
                yield sse({"delta": prompt})
            yield sse({"done": True, "no_followup": not prompt})

        return stream_response(gen)

    def _normalize_report(report) -> dict:
        """把会话里的报告收敛成模板能安全消费的形状。

        不追求"修复"数据，只保证不崩：per_question 必须是"字典列表"，
        其余字段缺就补空。
        """
        from services.schema import as_list_of_dict

        if not isinstance(report, dict):
            report = {}
        out = dict(report)
        out["per_question"] = as_list_of_dict(out.get("per_question"))
        if not isinstance(out.get("summary"), str):
            out["summary"] = ""
        return out

    @app.route("/interview")
    def interview_result():
        """回溯：查看已完成的面试评估报告（未评估则提示先进入面试）。"""
        data = _get_session()
        if data.get("report"):
            questions = data.get("questions", [])
            exchanges = (data.get("interview_state") or {}).get("exchanges") or []
            # 报告页直接遍历 per_question 并读取每条的 score：会话里的数据一旦畸形
            # （旧版本遗留、手工改过、写入中断），模板会 500。
            # 在这里收敛成"列表 of 字典"，页面永远有一份能渲染的数据。
            report = _normalize_report(data.get("report"))
            return render_template(
                "report.html",
                report=report,
                elapsed=0,
                questions=questions,
                train=data.get("train", {}),
                actions=derive_report_actions(report, questions),
                viz_strip=score_strip(report, questions),
                viz_timeline=followup_timeline(exchanges),
                turns_by_qid=_turns_by_qid(exchanges),
            )
        if data.get("questions"):
            return _flash_redirect("尚未生成评估报告，请先完成面试作答。", "interview_play")
        # 无面试问题：引导去补前置（简历 → JD → 生成问题），不写\"前序步骤：模拟面试\"自指。
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        jd = data.get("jd", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历，再进入模拟面试。", "resume_page")
        if not jd.strip():
            return _flash_redirect("请先粘贴岗位 JD，再进入模拟面试。", "jd_page")
        return _flash_redirect("请先进入模拟面试生成问题，再回来查看评估报告。", "interview_start")

