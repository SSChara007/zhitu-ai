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

    def _run_extract(task_id, sid, form, files):
        import thinking
        from llm import LLMError
        from resume_parser import (
            clean_text,
            extract_docx_text,
            extract_pdf_text,
            extract_txt_text,
        )
        from services import flow_actions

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
        # 2027-01-02 验收修复 P1-2：这些写入在 flow_actions.extract 的 stale 检查之前，
        # 旧线程仍可能覆盖新简历、清掉新结果 —— 先自己判一次。
        flow_actions.ensure_not_stale(sid)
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
        # 抽取（带会话级缓存）收在 services/flow_actions.extract：同步 /resume/extract
        # 与这里共用同一份实现（2027-01-01 P2-5 合并；同步版以前没有缓存）。
        structured, _cached = flow_actions.extract(data, sid, raw)
        if _cached:
            thinking.mark_cached(task_id)
        # 推进到「匹配知识库/生成结果」阶段，让前端轮询能看到逐步推进。
        thinking.set_stage(task_id, 2)
        return url_for("resume_result")

    def _run_diagnose(task_id, sid, form=None, files=None):
        import thinking
        from llm import LLMError
        from services import flow_actions

        data = _session_data(sid)
        # resume_view 的「保存并去诊断」提交的是逐字段输入（name/school/edu_*[]/…），
        # 不是整段 resume_text；编辑规则（逐字段优先、整段兜底、内容没变不失效）
        # 与同步 /resume/update 共用 flow_actions.apply_resume_edit。
        flow_actions.apply_resume_edit(data, form or {}, sid=sid)
        if not flow_actions.resume_text(data):
            raise LLMError("请先上传简历。", kind="error")
        thinking.set_stage(task_id, 1)
        _result, _cached = flow_actions.diagnose(data, sid)
        if _cached:
            thinking.mark_cached(task_id)
        thinking.set_stage(task_id, 2)
        return url_for("diagnosis_result")

    def _run_match(task_id, sid, form, files=None):
        import thinking
        from llm import LLMError
        from services import flow_actions
        from services.resume_form import JDParseError

        data = _session_data(sid)
        # JD 来源：优先上传文件，其次文本框（解析与同步 /jd/match 共用 resolve_jd）。
        try:
            jd = flow_actions.resolve_jd(form or {}, (files or {}).get("file") or {})
        except JDParseError as e:
            raise LLMError(str(e), kind="error") from e
        thinking.set_stage(task_id, 1)
        _result, _cached = flow_actions.match(data, sid, jd)
        if _cached:
            thinking.mark_cached(task_id)
        thinking.set_stage(task_id, 2)
        return url_for("match_result")

    def _run_questions(task_id, sid, form=None, files=None):
        import thinking
        from llm import LLMError
        from services import flow_actions
        from services.interview import KB_EMPTY_DETAIL, KB_EMPTY_MESSAGE

        data = _session_data(sid)
        thinking.set_stage(task_id, 1)
        try:
            _qs, _cached = flow_actions.questions(data, sid)
        except LLMError as e:
            # 2027-01-02 评审 P2-2：错误展示改 textContent 之后，message 里再塞
            # <a> 会被当成源码显示。改成纯文本 message + 结构化 link，前端用 DOM 生成链接。
            if getattr(e, "detail", "") == KB_EMPTY_DETAIL:
                err = LLMError(KB_EMPTY_MESSAGE, kind="error", detail=KB_EMPTY_DETAIL)
                err.link = "/kb"
                err.link_text = "打开知识库"
                raise err from e
            raise
        if _cached:
            thinking.mark_cached(task_id)
        thinking.set_stage(task_id, 2)
        return url_for("interview_play")

    def _run_evaluate(task_id, sid, form, files=None):
        import thinking
        from llm import LLMError
        from services import flow_actions

        data = _session_data(sid)
        if not data.get("questions"):
            raise LLMError("请先进入模拟面试。", kind="error")
        thinking.set_stage(task_id, 1)
        # 评估（含快照、空答案守卫、qaudit、轨迹、train 失效）在 flow_actions.evaluate，
        # 同步 /interview/submit 共用同一份。
        flow_actions.evaluate(data, sid, form)
        thinking.set_stage(task_id, 2)
        return url_for("interview_result")

    def _run_optimize(task_id, sid, form=None, files=None):
        import thinking
        from llm import LLMError
        from services import flow_actions

        data = _session_data(sid)
        if not flow_actions.resume_text(data):
            raise LLMError("请先上传简历。", kind="error")
        thinking.set_stage(task_id, 1)
        flow_actions.optimize(data, sid)
        thinking.set_stage(task_id, 2)
        return url_for("optimize_result")

    def _run_build(task_id, sid, form, files=None):
        import thinking
        from services import flow_actions

        data = _session_data(sid)
        thinking.set_stage(task_id, 1)
        flow_actions.build(data, sid, form)
        thinking.set_stage(task_id, 2)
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
        from resume_parser import MAX_UPLOAD_BYTES as _MAX_UPLOAD_BYTES

        for _k, _v in request.files.items():
            if _v and _v.filename:
                # 2027-01-02 验收修复 P2-4：先看大小再整块读入 —— 以前只有 extract
                # 预检，match 上传接近 64MB 的文件会先吃进内存再由解析器拒绝。
                _v.seek(0, 2)
                _size = _v.tell()
                _v.seek(0)
                if _size > _MAX_UPLOAD_BYTES:
                    return {
                        "error": f"文件超过大小上限（{_MAX_UPLOAD_BYTES // 1024 // 1024}MB），请压缩后重试或直接粘贴文本。"
                    }, 400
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
        # 去重只看输入本身；「在途任务是否还有效」由 thinking.start_task 按
        # epoch/gen 判定（任务自己改输入会把自身 epoch 同步更新，不会误杀自己的去重）。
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
