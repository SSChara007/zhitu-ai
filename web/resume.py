# -*- coding: utf-8 -*-
"""简历上传、结构化、提问式生成、优化与下载。

负责：/resume、/resume/process、/resume/extract、
/resume/update、/resume/build/*、/resume/result、/resume/optimize、
/resume/download{,.docx,.pdf}。URL、endpoint 名与处理逻辑均保持不变。
"""

import time

from flask import redirect, render_template, request, session as flask_session, url_for

import config
from resume_parser import MAX_UPLOAD_BYTES
from services import runlog
from services.export import text_to_docx, text_to_pdf
from services.session_keys import invalidate
from web.common import download_bytes, unpack_deps

# multipart 的边界/字段头会额外占几百字节。Content-Length 超出上限 + 这点余量
# 才拒绝，避免「文件正好 20MB、请求体 20MB+300B」被误杀。
_MULTIPART_OVERHEAD = 1024 * 1024


def _too_large_message() -> str:
    mb = MAX_UPLOAD_BYTES // 1024 // 1024
    return f"文件超过大小上限（{mb}MB），请压缩后重试或直接粘贴文本。"


def _read_upload_limited(stream, limit: int) -> bytes:
    """最多读 limit+1 字节：足够判断超限，又不会把大文件整个读进内存。"""
    chunks = []
    remaining = limit + 1
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _record_upload(started: float, *, ok: bool, source: str, error_kind: str = "") -> None:
    """记一次上传/粘贴解析。只是旁路统计，失败也不能影响主流程。

    只记动作、耗时、成败、失败类型和一句「是文件还是粘贴」；文件名与正文
    一律不进来——账本是开发者排查用的，不是用户资料的第二份副本。
    runlog.record 自己会判断开发者端是否开启。
    """
    runlog.record(
        "upload",
        duration_ms=int((time.time() - started) * 1000),
        ok=ok,
        error_kind="" if ok else error_kind,
        note=source,
    )


def register(app, deps=None):
    """注册简历流程路由。app 为已构造的 Flask 实例。

    deps: _get_session / _cleanup_expired / _flash_redirect 由 app.py 注入，
          与 context_processor 共用同一份会话存储（禁止反向导入 app 模块）。
    """
    d = unpack_deps(deps, "_get_session", "_cleanup_expired", "_flash_redirect")
    _get_session = d._get_session
    _cleanup_expired = d._cleanup_expired
    _flash_redirect = d._flash_redirect

    # ---------- 流程路由 ----------

    @app.route("/resume")
    def resume_page():
        """上传 / 粘贴简历。"""
        return render_template("upload.html")

    @app.route("/resume/process", methods=["POST"])
    def resume_process():
        """处理上传：解析 PDF/文本 → 暂存原始文本到会话 → 进入抽取页。"""
        data = _get_session()
        _cleanup_expired()

        # 没配 Key 的话，下一步抽取必然失败。先在这里说清楚，
        # 别让用户辛辛苦苦把文件传上来、点了「开始解析」才发现什么都做不了。
        ok, hint = config.check_api_key()
        if not ok:
            return _flash_redirect(hint, "index", category="error", setup=1)

        # 上传解析不调模型，账本里原本没有任何痕迹，产品链路页的上传节点
        # 永远是 0。这里从请求开始计时，成功/失败各记一行（见 _record_upload）。
        started = time.time()
        upload_source = ""
        raw_text = ""

        # 超大请求体先按 Content-Length 拒绝：不进入 multipart 解析，更不会
        # f.read() 把 1GB 文件整个读进内存。留 1MB 给 multipart 边界/字段头。
        if (
            request.content_length is not None
            and request.content_length > MAX_UPLOAD_BYTES + _MULTIPART_OVERHEAD
        ):
            _record_upload(started, ok=False, source="文件解析", error_kind="parse")
            return _flash_redirect(_too_large_message(), "resume_page")

        # 1) 处理上传的文件（PDF / Word .docx / 纯文本 .txt）：内存字节解析，零临时文件落盘
        #    （v3.0 输入管线加固：不再写临时路径 —— 规避路径含特殊字符/中文/权限的
        #    一切可能；也避免上传内容在磁盘上留下副本）
        if "file" in request.files and request.files["file"].filename:
            f = request.files["file"]
            upload_source = "文件解析"
            fname = f.filename.lower()
            is_pdf = fname.endswith(".pdf")
            is_docx = fname.endswith(".docx")
            is_txt = fname.endswith(".txt")
            if not (is_pdf or is_docx or is_txt):
                _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                return _flash_redirect("仅支持 .pdf / .docx / .txt 文件，请重新上传。", "resume_page")
            try:
                from resume_parser import (
                    ParseError,
                    extract_docx_text,
                    extract_pdf_text,
                    extract_txt_text,
                )
                # 客户端可能伪造 Content-Length（甚至用 chunked 不报长度），所以
                # 仍要读：但最多读上限 + 1 字节，判断出超限就停，不读完整文件。
                declared = getattr(f, "content_length", None)
                if declared is not None and declared > MAX_UPLOAD_BYTES:
                    _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                    return _flash_redirect(_too_large_message(), "resume_page")
                # 注意用独立变量 raw_bytes，勿复用会话字典 data（否则后续 data["resume_raw"]
                # / data.pop(...) 会在 bytes 上操作 → 'bytes' object does not support item assignment 500）。
                raw_bytes = _read_upload_limited(f.stream, MAX_UPLOAD_BYTES)
                if not raw_bytes:
                    _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                    return _flash_redirect("上传的文件为空，请重新上传。", "resume_page")
                if len(raw_bytes) > MAX_UPLOAD_BYTES:
                    _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                    return _flash_redirect(_too_large_message(), "resume_page")
                if is_pdf:
                    raw_text = extract_pdf_text(raw_bytes)
                elif is_docx:
                    raw_text = extract_docx_text(raw_bytes)
                else:
                    raw_text = extract_txt_text(raw_bytes)
            except ParseError as e:
                _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                return _flash_redirect(str(e), "resume_page")
            except Exception as e:
                _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                return _flash_redirect(f"文件解析失败：{e}\n（如反复失败，请直接粘贴简历文本。）", "resume_page")
        # 2) 或用户直接粘贴文本
        else:
            pasted = request.form.get("resume_text", "").strip()
            if not pasted:
                return _flash_redirect("请上传 PDF / Word / txt 文件或粘贴简历文本。", "resume_page")
            upload_source = "粘贴文本"
            from resume_parser import MAX_RESUME_CHARS, clean_text
            if len(pasted) > MAX_RESUME_CHARS:
                _record_upload(started, ok=False, source=upload_source, error_kind="parse")
                return _flash_redirect(
                    f"粘贴的简历过长（{len(pasted)} 字，上限 {MAX_RESUME_CHARS} 字）。"
                    "请精简后重试，或将最核心的经历放在最前面。",
                    "resume_page",
                )
            raw_text = clean_text(pasted)

        if not raw_text.strip():
            _record_upload(started, ok=False, source=upload_source, error_kind="parse")
            return _flash_redirect("未能从文件中提取到文本，请换用粘贴方式。", "resume_page")
        # 文本长度守卫（v3.0）：超过硬上限拒绝（避免撑爆服务内存/LLM 上下文）；
        # 未超过但超过服务侧截断点时，把「截取提示」存会话，由解析结果页明示给用户。
        from resume_parser import MAX_RESUME_CHARS, MIN_RESUME_CHARS, trunc_note

        if len(raw_text) < MIN_RESUME_CHARS:
            _record_upload(started, ok=False, source=upload_source, error_kind="parse")
            return _flash_redirect(
                f"这份简历只有 {len(raw_text)} 个字，可能是没粘贴完整。"
                f"至少要 {MIN_RESUME_CHARS} 个字，AI 才有东西可分析。",
                "resume_page",
            )
        if len(raw_text) > MAX_RESUME_CHARS:
            _record_upload(started, ok=False, source=upload_source, error_kind="parse")
            return _flash_redirect(
                f"简历文本过长（{len(raw_text)} 字，上限 {MAX_RESUME_CHARS} 字）。"
                "请精简后重试，或将最核心的经历放在最前面。",
                "resume_page",
            )
        data["trunc_note"] = trunc_note(len(raw_text))

        # 同一份简历重复上传/粘贴（复制粘贴两遍、刷新后再点一次）不该清空已有结果：
        # 内容没变就不是"换了简历"。
        unchanged = raw_text.strip() == (data.get("resume_plain") or data.get("resume_raw") or "").strip()
        data["resume_raw"] = raw_text
        if not unchanged:
            # 换了简历：结构化、诊断、JD 匹配、面试报告等全部下游结果都失效
            invalidate(data, "resume", sid=flask_session.get("sid"))
            # 上一份简历的抽取结果必须一起清掉：留着它，一旦新简历抽取失败，
            # 结果页会优先显示 resume_plain —— 用户看到的是昨天的简历，
            # 还以为新上传成功了。resume_origin 同理，否则上传的简历会被当成
            # "问卷生成"那份来展示。
            data.pop("resume_plain", None)
            data.pop("resume_origin", None)
        # 真正写进会话之后才记成功：早退路径已经各记了一行失败，不会重复。
        _record_upload(started, ok=True, source=upload_source)

        return redirect(url_for("resume_extract"))

    @app.route("/resume/extract")
    def resume_extract():
        """AI 结构化抽取页：展示抽取结果供人工编辑。"""
        data = _get_session()
        raw = data.get("resume_raw", "")
        if not raw:
            return _flash_redirect("请先上传简历。", "resume_page")

        from llm import LLMError
        from services.extract import extract_structured, format_plain

        t0 = time.time()
        try:
            with runlog.action("extract"):
                structured = extract_structured(raw)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_page")
        data["structured"] = structured
        plain = format_plain(structured)
        data["resume_plain"] = plain
        elapsed = round(time.time() - t0, 1)
        return render_template(
            "resume_view.html",
            structured=structured,
            plain=plain,
            elapsed=elapsed,
            trunc_note=data.get("trunc_note") or "",
        )

    @app.route("/resume/update", methods=["POST"])
    def resume_update():
        """用户人工修正结构化简历：接收编辑后的文本，覆盖会话中的简历正文。

        支持两种提交方式（原生 method=POST，永不走异步拦截）：
        1) 逐字段 <input name="name|phone|email|school|major|degree"> → 组装回与
           format_plain 完全一致的全文（【基本信息】+ 教育/实习/项目/技能/自我评价）
        2) 整段 <textarea name="resume_text"> → 直接覆盖
        逐字段输入优先；仅当所有字段为空（textarea 为唯一来源）时才用整段 textarea，
        保证对下游诊断/匹配输出格式可互换。
        """
        data = _get_session()
        from services.resume_form import resolve_edited_text

        # 逐字段优先，但「只改了整段文本框」时必须以整段为准：
        # 以前这里永远取字段，整段的修改被静默丢弃（页面照常跳转、诊断照常出结果，
        # 只是诊断的是旧内容）。判定规则见 resolve_edited_text。
        edited = resolve_edited_text(request.form, data.get("resume_plain") or "")
        # 这里不再把基本字段写回 structured.basic：下面 invalidate 会把整个
        # structured 清掉（编辑后的正文才是准的），写回等于立刻被丢弃。
        # 回溯页对 structured 缺失有兜底，会直接展示编辑后的全文。
        if not edited:
            return _flash_redirect("修改后的简历不能为空。", "resume_extract")
        # 内容没变就别当"改了简历"处理：用户可能只是再点一次「保存并去诊断」，
        # 而无条件 invalidate 会把诊断/匹配/面试/报告整套删掉——他什么都没改，
        # 回来发现结果全没了。
        unchanged = edited.strip() == (data.get("resume_plain") or "").strip()
        data["resume_plain"] = edited
        data["resume_raw"] = edited
        if not unchanged:
            # 人工改了简历正文，与重新上传同等对待：旧结果不能继续沿用
            invalidate(data, "resume", sid=flask_session.get("sid"))
        return redirect(url_for("step_diagnosis"))

    # ---------- 提问式简历生成（从零生成，纯文本，不调用语音） ----------

    @app.route("/resume/build/start")
    def resume_build_start():
        """提问式简历生成：分步问卷入口页。"""
        return render_template("build.html")

    @app.route("/resume/build/submit", methods=["POST"])
    def resume_build_submit():
        """接收问卷全部回答 → 一次 LLM 调用整理成规范文本简历 → 缓存到会话。"""
        data = _get_session()
        _cleanup_expired()

        keys = ("basic", "education", "experience", "skills", "awards", "summary")
        answers = {k: request.form.get(k, "").strip() for k in keys}
        if not any(answers.values()):
            return _flash_redirect("请至少填写一个板块（基本信息/教育/经历/技能/奖项/自我评价）。", "resume_build_start")

        from llm import LLMError
        from services.build_resume import build_resume

        t0 = time.time()
        try:
            with runlog.action("build"):
                text = build_resume(answers)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_build_start")
        data["resume_plain"] = text
        data["resume_raw"] = text
        data["resume_origin"] = "build"  # 标记由问卷生成，便于溯源说明

        # 换了简历，下游所有旧结果全部失效（build 与 resume 同一套依赖）
        invalidate(data, "build", sid=flask_session.get("sid"))

        elapsed = round(time.time() - t0, 1)
        return render_template("build_result.html", plain=text, elapsed=elapsed)

    @app.route("/resume/build/result")
    def resume_build_result():
        """回溯查看问卷生成结果（只读会话，不重新调用大模型）。"""
        data = _get_session()
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        if data.get("resume_origin") != "build" or not (plain and str(plain).strip()):
            return _flash_redirect("请先完成提问式简历生成。", "resume_build_start")
        return render_template("build_result.html", plain=plain, elapsed=0)

    @app.route("/resume/result")
    def resume_result():
        """回溯：查看步骤 1 的简历解析结果（只读会话，不重新调用大模型）。"""
        data = _get_session()
        raw = data.get("resume_plain") or data.get("resume_raw", "")
        if not (raw and str(raw).strip()):
            return _flash_redirect("请先上传简历。", "resume_page")
        if data.get("structured") is None:
            # 仅上传未抽取时以纯文本展示，避免 resume_view 依赖 structured 报错
            structured = {"basic": {}}
        else:
            structured = data["structured"]
        return render_template(
            "resume_view.html",
            structured=structured,
            plain=raw,
            elapsed=0,
            trunc_note=data.get("trunc_note") or "",
        )

    @app.route("/resume/optimize")
    def resume_optimize():
        """AI 优化简历。"""
        data = _get_session()
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        jd = data.get("jd", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")

        from llm import LLMError
        from services.optimize import optimize_resume

        t0 = time.time()
        try:
            with runlog.action("optimize"):
                optimized = optimize_resume(plain, jd)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_page")
        data["optimized"] = optimized
        elapsed = round(time.time() - t0, 1)
        return render_template("optimized.html", optimized=optimized, elapsed=elapsed)

    @app.route("/resume/download")
    def resume_download():
        """下载优化后简历（txt）。"""
        data = _get_session()
        optimized = data.get("optimized", "")
        if not optimized.strip():
            return _flash_redirect("请先完成简历优化。", "resume_optimize")
        from flask import Response
        resp = Response(
            optimized + "\n\n（本内容由 AI 生成，仅供参考，请人工复核后再投递）\n",
            mimetype="text/plain; charset=utf-8",
        )
        resp.headers["Content-Disposition"] = "attachment; filename=optimized_resume.txt"
        return resp

    # ---------- 导出 Word / PDF（v3.0 反馈4） ----------
    # 只读回溯、不调模型；文件名 ASCII（Content-Disposition 中文需 RFC 5987 转义，浏览器兼容性差）

    def _resume_text(data):
        """优化稿纯文本（下载 docx/pdf 共用；与 txt 下载保持同一份文案）。"""
        return data.get("optimized", "") + "\n\n（本内容由 AI 生成，仅供参考，请人工复核后再投递）\n"

    @app.route("/resume/download/docx")
    def resume_download_docx():
        """下载优化后简历（Word）。"""
        data = _get_session()
        if not str(data.get("optimized", "")).strip():
            return _flash_redirect("请先完成简历优化。", "resume_optimize")
        try:
            b = text_to_docx(_resume_text(data), title="职途AI · 优化后简历")
        except Exception as e:  # 库兼容异常 → 引导改用 txt
            return _flash_redirect(f"Word 导出失败（{e}），请改用 txt 或 PDF 下载。", "optimize_result")
        return download_bytes(b, "optimized_resume.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    @app.route("/resume/download/pdf")
    def resume_download_pdf():
        """下载优化后简历（PDF）。"""
        data = _get_session()
        if not str(data.get("optimized", "")).strip():
            return _flash_redirect("请先完成简历优化。", "resume_optimize")
        try:
            b = text_to_pdf(_resume_text(data), title="职途AI · 优化后简历")
        except Exception as e:
            return _flash_redirect(f"PDF 导出失败（{e}），请改用 txt 或 Word 下载。", "optimize_result")
        return download_bytes(b, "optimized_resume.pdf", "application/pdf")

