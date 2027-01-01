# -*- coding: utf-8 -*-
"""职途 AI 异步分析接口层（纯模块拆分，零行为变化）。

从 app.py 拆出「智能体思考流」：POST /api/analyze 创建后台任务 → 后台线程跑对应
LLM service → 前端轮询 GET /api/analyze/<task_id> 拿阶段进度。
结果写回会话字段，完成后由前端跳到既有的只读回溯路由渲染。

设计约束：
- 保持 view function 名一字不改（analyze_start / analyze_status / _run_*）。
- URL 路径一字不改（base.html 全局脚本硬编码 /api/analyze，绝不能动）。
- 不在模块顶层 import app —— 由 app.py 装配阶段调用 register(app)。
"""

import time

from flask import (
    jsonify,
    request,
    session as flask_session,
    url_for,
)

from services import runlog
from services.session_keys import invalidate
from web.common import job_title_from_jd, kb_empty_html, safe_append_trail


def register(app, deps=None):
    """注册异步分析接口全部路由。app 为已构造的 Flask 实例。

    deps: 依赖注入字典（消除 `from app import` 导致的「python app.py 双模块副本」
          会话分裂问题）：
        - _SESSIONS / _new_session / _get_session
    由 app.py 在装配时传入，保证前台与后台线程共用同一份会话存储。
    """
    deps = deps or {}
    _SESSIONS = deps["_SESSIONS"]
    _SESSIONS_LOCK = deps["_SESSIONS_LOCK"]  # 与 _SESSIONS 同源注入，保证持同一把锁
    _new_session = deps["_new_session"]
    _get_session = deps["_get_session"]

    import thinking

    def _session_data(sid: str) -> dict:
        """按 sid 直接取内存会话数据（后台线程用，避开 request 上下文）。
        锁内 get-or-create（setdefault 非原子：并发首次同 sid 会各自 new 覆盖，R3）。"""
        with _SESSIONS_LOCK:
            rec = _SESSIONS.get(sid) or _new_session()
            _SESSIONS[sid] = rec
            return rec["data"]

    def _invalidate_after_resume(data: dict, sid: str | None = None):
        """更换简历后，下游所有旧结果失效（依赖表集中在 services/session_keys）。

        sid 非空时顺带清该会话的 LLM 缓存——与同步路由同一口径；仅由真正覆盖
        了简历正文的调用方传入，避免同内容重跑时白白清缓存。
        """
        invalidate(data, "resume", sid=sid)

    def _invalidate_after_build(data: dict, sid: str | None = None):
        """问卷生成简历后，下游全部失效（依赖表集中在 services/session_keys）。

        sid 非空时与同步路径（web/resume.py resume_build_submit）一样顺带清该
        会话的 LLM 缓存——两条路径的缓存清理语义必须一致。
        """
        invalidate(data, "build", sid=sid)

    def _run_extract(task_id, sid, form, files):
        import thinking
        from llm import LLMError
        from resume_parser import (
            clean_text,
            extract_docx_text,
            extract_pdf_text,
            extract_txt_text,
        )
        from services import cache_util
        from services.extract import extract_structured, format_plain

        data = _session_data(sid)
        # v3.0 输入管道加固：与同步路径共用同一守卫/常量/错误分类（双路径一致）
        from resume_parser import (
            MAX_RESUME_CHARS,
            MAX_UPLOAD_BYTES,
            ParseError,
            trunc_note,
        )
        started = time.time()
        finfo = (files.get("file") if files else None) or {}
        upload_source = "文件解析" if finfo and finfo.get("data") else "粘贴文本"
        raw = ""

        # 用户选了文件但文件是空的（0 字节）：同步路径会明确拒绝，
        # 异步这里必须一致 —— 否则会掉进下面的"粘贴文本"回落分支，
        # 把会话里上一份简历当成这次上传的内容重新解析，
        # 用户看到"上传成功"，其实传的是旧简历。
        if finfo and finfo.get("name") and not finfo.get("data"):
            upload_source = "文件解析"
            runlog.record(
                "upload", duration_ms=int((time.time() - started) * 1000),
                ok=False, error_kind="parse", note=upload_source,
            )
            raise LLMError("上传的文件为空，请重新上传。", kind="error")

        def _upload_failed(message: str):
            """解析/守卫失败时先记账本再抛错：失败也是链路上的一次真实尝试。

            只记 ok=False + error_kind=parse，不带文件名或正文。
            """
            runlog.record(
                "upload",
                duration_ms=int((time.time() - started) * 1000),
                ok=False,
                error_kind="parse",
                note=upload_source,
            )
            raise LLMError(message, kind="error")

        if finfo and finfo.get("data"):
            fname = (finfo.get("name") or "").lower()
            fbytes = finfo["data"]
            if len(fbytes) > MAX_UPLOAD_BYTES:
                _upload_failed(
                    f"文件超过大小上限（{MAX_UPLOAD_BYTES // 1024 // 1024}MB），请压缩后重试或直接粘贴文本。"
                )
            if fname.endswith(".pdf"):
                try:
                    raw = extract_pdf_text(fbytes)
                except ParseError as e:
                    _upload_failed(str(e))
            elif fname.endswith(".docx"):
                try:
                    raw = extract_docx_text(fbytes)
                except ParseError as e:
                    _upload_failed(str(e))
            elif fname.endswith(".txt"):
                try:
                    raw = extract_txt_text(fbytes)
                except ParseError as e:
                    _upload_failed(str(e))
            else:
                _upload_failed("仅支持 .pdf / .docx / .txt 文件，请重新上传。")
        else:
            # 既没有文件、也没粘贴文本：以前会回落去用会话里的旧 resume_raw，
            # 用户点了「开始解析」却什么都没提供，结果拿到的是上一份简历，
            # 任务还显示成功。同步路径在 web/resume.py 是直接拒绝的。
            pasted = form.get("resume_text", "").strip()
            if not pasted:
                _upload_failed("请上传 PDF / Word / txt 文件或粘贴简历文本。")
            raw = pasted
            if raw:
                if len(raw) > MAX_RESUME_CHARS:
                    _upload_failed(
                        f"粘贴的简历过长（{len(raw)} 字，上限 {MAX_RESUME_CHARS} 字）。请精简后重试。"
                    )
                raw = clean_text(raw)
        if not raw.strip():
            _upload_failed("请上传 PDF / Word / txt 文件或粘贴简历文本。")
        if len(raw) > MAX_RESUME_CHARS:
            _upload_failed(
                f"简历文本过长（{len(raw)} 字，上限 {MAX_RESUME_CHARS} 字）。请精简后重试。"
            )
        from resume_parser import MIN_RESUME_CHARS

        if len(raw.strip()) < MIN_RESUME_CHARS:
            _upload_failed(
                f"这份简历只有 {len(raw.strip())} 个字，可能是没粘贴完整。"
                f"至少要 {MIN_RESUME_CHARS} 个字，AI 才有东西可分析。"
            )
        data["resume_raw"] = raw
        data["trunc_note"] = trunc_note(len(raw))
        # 解析成功、正文已进会话：这一步没有模型调用，账本里靠这一行才能看见。
        runlog.record(
            "upload",
            duration_ms=int((time.time() - started) * 1000),
            ok=True,
            note=upload_source,
        )
        # 与同步上传一致：传 sid 才能在换了新简历时把该会话的旧缓存一起清掉；
        # 否则同 sid 的 extract/diagnose 缓存会继续返回上一份简历的结果。
        _invalidate_after_resume(data, sid=sid)
        # 与同步上传一致：上一份简历的抽取结果必须清掉，否则新简历抽取失败时
        # 结果页会优先显示 resume_plain —— 用户看到的是旧简历，却以为这次成功了。
        data.pop("resume_plain", None)
        data.pop("resume_origin", None)
        thinking.set_stage(task_id, 1)
        # 缓存命中时跳过真实抽取（同 sid 同简历二次进入直接复用）。
        # 命中分支没有 chat 调用，由这里补记一行 cache_hit；未命中由 llm.chat 记录。
        with runlog.action("extract"):
            structured, _cached = cache_util.cached(sid, "extract", (raw,), lambda: extract_structured(raw))
            if _cached:
                runlog.record("extract", duration_ms=0, ok=True, cache_hit=True)
        if _cached:
            thinking.mark_cached(task_id)
        # 大模型返回后、写结果前，推进到「匹配知识库/生成结果」阶段，
        # 让前端轮询能看到 读取→抽取→知识库→完成 逐步推进（不再一次性写完）。
        thinking.set_stage(task_id, 2)
        data["structured"] = structured
        data["resume_plain"] = format_plain(structured)
        return url_for("resume_result")

    def _run_diagnose(task_id, sid, form=None, files=None):
        import thinking
        from llm import LLMError
        from services import cache_util
        from services.diagnosis import diagnose

        from services.resume_form import assemble_resume_text

        data = _session_data(sid)
        # resume_view 的「保存并去诊断」提交的是逐字段输入
        # （name/school/edu_*[]/exp_*[]/...），不是整段 resume_text；页面里的
        # textarea 反而预填着旧全文。若直接读 resume_text，用户改的字段会被
        # 旧全文覆盖——页面正常跳转、诊断正常出结果，修改却已静默丢失。
        # 因此先按同步 /resume/update 的方式逐字段组装；组装为空（如 build_result
        # 只有整段 textarea）才退回 resume_text 保持兼容。
        from services.resume_form import resolve_edited_text

        edited = resolve_edited_text(form or {}, data.get("resume_plain") or "")
        if edited:
            # 同同步路径：只有正文真的变了才作废旧结果，否则"原样再保存一次"
            # 会把用户已有的诊断/面试/报告全部清空。
            unchanged = edited.strip() == (data.get("resume_plain") or "").strip()
            data["resume_plain"] = edited
            data["resume_raw"] = edited
            if not unchanged:
                # 改了简历正文：旧诊断/匹配/题目/报告/训练/范文全部失效。同步路由
                # 一直这么做，异步此前漏了 → 「改了简历但旧报告还在」。
                _invalidate_after_resume(data, sid=sid)
                # 只清"来源标记"：plain 紧接着会被赋成本次正文，不能弹掉。
                data.pop("resume_origin", None)
        plain = (data.get("resume_plain") or data.get("resume_raw") or "").strip()
        if not plain:
            raise LLMError("请先上传简历。", kind="error")
        thinking.set_stage(task_id, 1)
        # 缓存命中时跳过真实诊断（同简历二次诊断直接复用）
        with runlog.action("diagnose"):
            data["diagnosis"], _cachedD = cache_util.cached(sid, "diagnose", (plain,), lambda: diagnose(plain))
            if _cachedD:
                runlog.record("diagnose", duration_ms=0, ok=True, cache_hit=True)
        # 异步诊断与同步路由同一口径：成功即记一个分数点；写失败不影响结果。
        # 缓存命中同样要标出来，否则试点汇总会把「复用结果」重复计入样本。
        safe_append_trail(
            "diagnosis",
            (data.get("diagnosis") or {}).get("score"),
            cache_hit=_cachedD,
        )
        if _cachedD:
            thinking.mark_cached(task_id)
        thinking.set_stage(task_id, 2)
        return url_for("diagnosis_result")

    def _run_match(task_id, sid, form, files=None):
        import thinking
        from llm import LLMError
        from services import cache_util
        from services.matching import match_jd

        from services.resume_form import JDParseError, parse_jd_upload

        # JD 来源与同步 /jd/match 一致：优先上传文件，其次文本框。
        # files 是 analyze_start 在请求线程里预先读好的内存字节（后台线程不能再
        # 碰已被请求关闭的流），解析规则与同步路径共用 parse_jd_upload。
        finfo = (files or {}).get("file") or {}
        jd = ""
        if finfo:
            try:
                jd = parse_jd_upload(finfo, lambda: finfo.get("data") or b"")
            except JDParseError as e:
                raise LLMError(str(e), kind="error") from e
        if not jd.strip():
            jd = form.get("jd", "").strip()
        if not jd:
            # 与同步路由文案一致：用户才知道「上传文件也可以」，不会误以为
            # 只是自己没粘贴。
            raise LLMError("请上传 JD 文件或直接粘贴岗位 JD。", kind="error")
        data = _session_data(sid)
        plain = (data.get("resume_plain") or data.get("resume_raw") or "").strip()
        if not plain:
            raise LLMError("请先上传简历。", kind="error")
        # JD 长度守卫必须与同步 /jd/match 同一口径：超过硬上限直接拒绝（避免
        # 撑爆 LLM 上下文），超过服务侧截断点时把「截取前 N 字」写进会话，
        # 由匹配结果页展示，否则异步路径会静默截断、用户毫无感知。
        from resume_parser import MAX_RESUME_CHARS, trunc_note

        if len(jd) > MAX_RESUME_CHARS:
            raise LLMError(
                f"JD 文本过长（{len(jd)} 字，上限 {MAX_RESUME_CHARS} 字）。"
                "请精简 JD 内容后重试，或将最核心的职责/要求写在前面。",
                kind="error",
            )
        data["trunc_note"] = trunc_note(len(jd), kind="jd")
        thinking.set_stage(task_id, 1)
        # 只有 JD 真的变了才作废旧下游；同一个 JD 重跑匹配不应把报告清掉
        jd_changed = (data.get("jd") or "").strip() != jd.strip()
        data["jd"] = jd
        if jd_changed:
            # JD 变了：旧的匹配/面试题/报告/训练/范文都基于上一个岗位，必须作废
            invalidate(data, "jd")
        # 缓存命中时跳过真实匹配（同简历+同 JD 二次匹配直接复用）
        with runlog.action("match"):
            data["match"], _cachedM = cache_util.cached(sid, "match", (plain, jd), lambda: match_jd(plain, jd))
            if _cachedM:
                runlog.record("match", duration_ms=0, ok=True, cache_hit=True)
        if _cachedM:
            thinking.mark_cached(task_id)
        thinking.set_stage(task_id, 2)
        return url_for("match_result")

    def _run_questions(task_id, sid, form=None, files=None):
        import thinking
        from llm import LLMError
        from services import cache_util, qaudit
        from services.interview import KB_EMPTY_DETAIL, generate_questions, init_state

        data = _session_data(sid)
        plain = (data.get("resume_plain") or data.get("resume_raw") or "").strip()
        jd = (data.get("jd") or "").strip()
        if not plain:
            raise LLMError("请先上传简历。", kind="error")
        if not jd:
            raise LLMError("请先粘贴岗位 JD。", kind="error")
        thinking.set_stage(task_id, 1)
        # dev 关闭时 collect=None，调用链与以前一致；开启时才采集中间过程。
        collect = {} if qaudit.enabled() else None
        if collect is None:     # dev 关闭：调用链保持原来的两参版本
            calculate = lambda: generate_questions(plain, jd)
        else:
            calculate = lambda: generate_questions(plain, jd, collect=collect)
        # 缓存命中时跳过真实生成（同简历+同 JD 二次生成直接复用）
        try:
            with runlog.action("questions"):
                data["questions"], _cachedQ = cache_util.cached(
                    sid, "questions", (plain, jd), calculate,
                )
                if _cachedQ:
                    runlog.record("questions", duration_ms=0, ok=True, cache_hit=True)
        except LLMError as e:
            # 异步思考流用 innerHTML 展示 message：这里换成带 /kb 链接的版本，
            # 与同步路由的 flash 保持同一句话。
            if getattr(e, "detail", "") == KB_EMPTY_DETAIL:
                raise LLMError(kb_empty_html(), kind="error") from e
            raise
        if _cachedQ:
            thinking.mark_cached(task_id)
        elif collect is not None:
            # 缓存命中没调 generate，不能写一条空记录；写盘失败不影响出题。
            try:
                qaudit.record_questions(collect)
            except Exception:
                pass
        # 新题目 → 初始化逐题对话状态、失效旧回答/旧报告/旧训练
        data["interview_state"] = init_state(data["questions"])
        # 与同步 web/interview.py 同一口径：模式是会话级偏好，用户切过就沿用，
        # 没切过默认深度追问。异步漏写会导致两条路径的会话状态不一致。
        data.setdefault("followup_mode", "deep")
        data.pop("answers", None)
        data.pop("report", None)
        data.pop("train", None)
        thinking.set_stage(task_id, 2)
        return url_for("interview_play")

    def _run_evaluate(task_id, sid, form, files=None):
        import thinking
        from llm import LLMError
        from services import qaudit
        from services.interview import collect_answers, evaluate_answers

        data = _session_data(sid)
        questions = data.get("questions", [])
        if not questions:
            raise LLMError("请先进入模拟面试。", kind="error")

        # 快照方案：读方深拷贝（R4）。后台评估线程在跑 LLM 的几十秒里，前台线程
        # 可能仍在写 interview_state（答题）；深拷贝隔离嵌套引用，杜绝读到半截状态，
        # 且不持锁、零锁竞争（写方不动，照常直接写 data）。
        import copy

        state = copy.deepcopy(data.get("interview_state") or {})
        answers = collect_answers(questions, state, form)

        # 防御：一条作答都没有时不要生成报告（否则产出基于空答案的错误结论）
        if not any((a.get("turns") or (a.get("answer") or "").strip()) for a in answers):
            raise LLMError(
                "还没有任何作答内容，无法生成评估报告。若面试题目是上一次会话的，请重新生成问题后再作答。",
                kind="error",
            )

        thinking.set_stage(task_id, 1)
        data["answers"] = answers
        collect = {} if qaudit.enabled() else None
        with runlog.action("evaluate"):
            if collect is None:
                data["report"] = evaluate_answers(questions, answers)
            else:
                data["report"] = evaluate_answers(questions, answers, collect=collect)
        if collect is not None:
            # 采集是旁路：写盘异常不能把已经生成的报告变成失败任务。
            try:
                qaudit.record_evaluate(collect)
            except Exception:
                pass
        # 异步评估与同步 /interview/submit 同一口径：成功后累积面试分数。
        # mode/question_count 让汇总能区分「深度追问」与「快速模式」的样本构成。
        safe_append_trail(
            "interview",
            (data.get("report") or {}).get("overall_score"),
            job_title_from_jd(data.get("jd")),
            mode=data.get("followup_mode") or "deep",
            question_count=len(questions),
        )
        data.pop("train", None)          # 对齐同步路径 web/interview.py 的 interview_submit，避免旧深度训练残留
        thinking.set_stage(task_id, 2)
        return url_for("interview_result")

    def _run_optimize(task_id, sid, form=None, files=None):
        import thinking
        from llm import LLMError
        from services.optimize import optimize_resume

        data = _session_data(sid)
        plain = (data.get("resume_plain") or data.get("resume_raw") or "").strip()
        jd = (data.get("jd") or "").strip()
        if not plain:
            raise LLMError("请先上传简历。", kind="error")
        thinking.set_stage(task_id, 1)
        with runlog.action("optimize"):
            data["optimized"] = optimize_resume(plain, jd)
        thinking.set_stage(task_id, 2)
        return url_for("optimize_result")

    def _run_build(task_id, sid, form, files=None):
        import thinking
        from llm import LLMError
        from services.build_resume import build_resume

        keys = ("basic", "education", "experience", "skills", "awards", "summary")
        answers = {k: form.get(k, "").strip() for k in keys}
        if not any(answers.values()):
            raise LLMError("请至少填写一个板块（基本信息/教育/经历/技能/奖项/自我评价）。", kind="error")
        data = _session_data(sid)
        thinking.set_stage(task_id, 1)
        with runlog.action("build"):
            text = build_resume(answers)
        thinking.set_stage(task_id, 2)
        data["resume_plain"] = text
        data["resume_raw"] = text
        data["resume_origin"] = "build"
        _invalidate_after_build(data, sid)
        # 与同步 /resume/build/submit 一致：落到问卷生成结果页（“AI 已整理好你
        # 的简历”），而不是普通简历解析页。异步任务只传 URL，前端拿它跳转。
        return url_for("resume_build_result")

    _ANALYZE_ACTIONS = {
        "extract": _run_extract,
        "diagnose": _run_diagnose,
        "match": _run_match,
        "questions": _run_questions,
        "evaluate": _run_evaluate,
        "optimize": _run_optimize,
        "build": _run_build,
    }

    @app.route("/api/analyze", methods=["POST"])
    def analyze_start():
        """创建异步分析任务：立即返回 task_id，后台线程执行对应 service。"""
        thinking.cleanup_expired()
        sid = flask_session.get("sid")
        if not sid:
            import secrets
            sid = secrets.token_hex(8)
            flask_session["sid"] = sid
        action = request.form.get("action", "")
        if action not in _ANALYZE_ACTIONS:
            return {"error": "未知的分析操作。"}, 400
        # v3.0 输入管线加固：extract 预检（建任务前直接拒绝，不浪费后台线程）——
        # 文件大小/粘贴文本长度超限同步 400，前端直接展示错误，无需轮询。
        if action == "extract":
            import resume_parser as _rp

            f = request.files.get("file")
            if f and f.filename:
                f.seek(0, 2)
                size = f.tell()
                f.seek(0)  # 复位，后续 files 循环的 .read() 才能拿到完整字节
                if size > _rp.MAX_UPLOAD_BYTES:
                    return {
                        "error": f"文件超过大小上限（{_rp.MAX_UPLOAD_BYTES // 1024 // 1024}MB），请压缩后重试或直接粘贴文本。"
                    }, 400
            else:
                pasted = (request.form.get("resume_text") or "").strip()
                if len(pasted) > _rp.MAX_RESUME_CHARS:
                    return {
                        "error": f"粘贴的简历过长（{len(pasted)} 字，上限 {_rp.MAX_RESUME_CHARS} 字）。请精简后重试。"
                    }, 400
        # 用 MultiDict.copy() 而不是 dict()：简历编辑表单里 edu_*[]/exp_*[]/
        # skills[] 是重复字段，dict() 只会保留最后一个值；后台线程组装正文时
        # 必须能 getlist() 拿到全部行。copy() 是脱离请求对象的独立快照，后台
        # 线程读取安全。
        form = request.form.copy()
        # 立即把上传内容读成内存字节：后台线程里 request.files 的流已被请求关闭，
        # 线程内再 read() 会抛「I/O operation on closed file」（PDF 解析慢、线程晚于
        # 请求结束而必中；docx 偶发）。此处只存只读字节，线程不再碰底层流。
        files = {}
        for _k, _v in request.files.items():
            if _v and _v.filename:
                files[_k] = {"name": _v.filename, "data": _v.read()}

        # 在途任务去重（2027-01-01 审核修复）：同一会话 + 同一动作 + 同一份输入
        # 正在跑时复用 task_id。以前双击「生成」会并发跑两份付费调用，还互相覆盖会话。
        import hashlib

        h = hashlib.sha256()
        h.update(action.encode("utf-8"))
        for key in sorted(set(form.keys())):
            h.update(b"\x00")
            h.update(key.encode("utf-8"))
            h.update(b"=")
            h.update("\x01".join(form.getlist(key)).encode("utf-8"))
        for key in sorted(files):
            h.update(b"\x00file:")
            h.update(key.encode("utf-8"))
            h.update(hashlib.sha256(files[key]["data"]).digest())
        fingerprint = h.hexdigest()
        task_id, created = thinking.start_task(action, sid=sid, fingerprint=fingerprint)
        if created:
            thinking.run_task(
                task_id,
                lambda tid: _ANALYZE_ACTIONS[action](tid, sid, form, files),
                app,
            )
            # 诊断：确认后台线程已被启动、task_id 已创建
            print(f"[analyze] 已启动 action={action} task_id={task_id} -> 返回前端", flush=True)
        else:
            print(f"[analyze] 复用进行中的任务 action={action} task_id={task_id}", flush=True)
        return {"task_id": task_id}

    @app.route("/api/analyze/<task_id>")
    def analyze_status(task_id):
        """轮询任务状态：status / stage / steps / result_url / message。"""
        rec = thinking.get_task(task_id)
        # 诊断日志：只在任务不存在时记一行。2027-01-01 审核修复——以前每次轮询都
        # 打印一行（每秒 1-2 次、贯穿整次分析），把控制台刷成了日志垃圾。
        # 注意：切不可打印 stage 原文——它含 emoji（如 🔍），在 --windowed 打包的 exe 里
        # stderr 走 Windows GBK 控制台编码，会抛 UnicodeEncodeError，把整个轮询视图打成 500。
        if rec is None:
            print(f"[analyze] poll task_id={task_id} absent", flush=True)
            return {"error": "任务不存在"}, 404
        return jsonify(rec)
