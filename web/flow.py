# -*- coding: utf-8 -*-
"""诊断、JD 匹配与简历优化的结果页。

负责：/resume/diagnosis、/jd、/jd/match、/diagnosis、
/match、/optimize。URL、endpoint 名与处理逻辑均保持不变。
"""

import time

from flask import redirect, render_template, request, session as flask_session, url_for

from services import cache_util, runlog
from services.session_keys import invalidate
from services.viz import health_card
from web.common import safe_append_trail, unpack_deps


def register(app, deps=None):
    """注册诊断 / 匹配 / 优化流程路由。app 为已构造的 Flask 实例。

    deps: _get_session / _flash_redirect 由 app.py 注入，与其它 web 模块
          及 context_processor 共用同一份会话存储（禁止反向导入 app 模块）。
    """
    d = unpack_deps(deps, "_get_session", "_flash_redirect")
    _get_session = d._get_session
    _flash_redirect = d._flash_redirect

    @app.route("/resume/diagnosis")
    def step_diagnosis():
        """简历诊断页。"""
        data = _get_session()
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")

        from llm import LLMError
        from services.diagnosis import diagnose

        # 与异步路径同源：sid 由 _get_session 写入 flask session，命中判定型缓存
        # 时直接复用上次结果，用户第二次进入诊断页就是“秒开”。
        sid = flask_session.get("sid")
        t0 = time.time()
        try:
            # action 只是给运行账本标动作：命中缓存时没有 chat 调用，由这里补记一行
            # cache_hit（duration_ms=0）；未命中时由 llm.chat 自己记录真实耗时。
            with runlog.action("diagnose"):
                result, _hit = cache_util.cached(sid, "diagnose", (plain,), lambda: diagnose(plain))
                if _hit:
                    runlog.record("diagnose", duration_ms=0, ok=True, cache_hit=True)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_page")
        data["diagnosis"] = result
        # 诊断成功即累积一个分数点（成长曲线的另一条线）。写入失败不影响诊断结果。
        # cache_hit 必须带出去：同一份简历第二次诊断只是复用结果，不该在试点汇总里
        # 被当成「又做了一次练习」拉高样本量。
        safe_append_trail("diagnosis", result.get("score"), cache_hit=_hit)
        elapsed = round(time.time() - t0, 1)
        return render_template("diagnosis.html", diagnosis=result, elapsed=elapsed)

    @app.route("/jd")
    def jd_page():
        """粘贴岗位 JD。"""
        data = _get_session()
        jd = data.get("jd", "")
        return render_template("jd.html", jd=jd)

    @app.route("/jd/match", methods=["POST"])
    def jd_match():
        """JD 岗位匹配分析。"""
        data = _get_session()
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")

        # 文本长度/文件守卫（与简历一致）：内存解析、类型/大小守卫、超长拒绝、截断提示
        from resume_parser import (
            MAX_RESUME_CHARS,
            MAX_UPLOAD_BYTES,
            ParseError,
            extract_docx_text,
            extract_pdf_text,
            trunc_note,
        )

        # JD 输入来源二选一：上传的 PDF/Word 文件，或直接粘贴文本（与简历一致：内存解析、类型/大小守卫）
        jd = ""
        if "file" in request.files and request.files["file"].filename:
            f = request.files["file"]
            fname = f.filename.lower()
            is_pdf = fname.endswith(".pdf")
            is_docx = fname.endswith(".docx")
            if not (is_pdf or is_docx):
                return _flash_redirect("JD 文件仅支持 .pdf / .docx，请重新上传或直接粘贴。", "jd_page")
            raw_bytes = f.read()
            if not raw_bytes:
                return _flash_redirect("上传的 JD 文件为空，请重新上传。", "jd_page")
            if len(raw_bytes) > MAX_UPLOAD_BYTES:
                return _flash_redirect(
                    f"JD 文件超过大小上限（{MAX_UPLOAD_BYTES // 1024 // 1024}MB），请压缩后重试或直接粘贴 JD 文本。",
                    "jd_page",
                )
            try:
                jd = extract_pdf_text(raw_bytes) if is_pdf else extract_docx_text(raw_bytes)
            except ParseError as e:
                return _flash_redirect(str(e), "jd_page")
            except Exception as e:
                return _flash_redirect(f"JD 文件解析失败：{e}\n（如反复失败，请直接粘贴 JD 文本。）", "jd_page")
        else:
            jd = request.form.get("jd", "").strip()

        if not jd.strip():
            return _flash_redirect("请上传 JD 文件或直接粘贴岗位 JD。", "jd_page")
        # 文本长度守卫（与简历一致）：超过硬上限直接拒绝并提示精简，避免超长文本撑爆 LLM 上下文。
        if len(jd) > MAX_RESUME_CHARS:
            return _flash_redirect(
                f"JD 文本过长（{len(jd)} 字，上限 {MAX_RESUME_CHARS} 字）。"
                "请精简 JD 内容后重试，或将最核心的职责/要求写在前面。",
                "jd_page",
            )
        # 超过 LLM 截断点给用户明示「截取前 N 字」，由匹配结果页展示。
        data["trunc_note"] = trunc_note(len(jd))

        from llm import LLMError
        from services.matching import match_jd

        # 只有 JD 真的变了才作废旧下游；同一个 JD 重跑匹配不应把报告清掉
        jd_changed = (data.get("jd") or "").strip() != jd.strip()
        sid = flask_session.get("sid")
        if jd_changed:
            # 换 JD 时先清缓存再计算：旧岗位的匹配/问答结果已无复用价值，
            # 且必须赶在 compute 之前清——否则刚算出的新结果会被后面的
            # invalidate 顺手连锅端掉，白白 miss 一次。
            cache_util.drop_sid(sid)
        t0 = time.time()
        try:
            with runlog.action("match"):
                result, _hit = cache_util.cached(sid, "match", (plain, jd), lambda: match_jd(plain, jd))
                if _hit:
                    runlog.record("match", duration_ms=0, ok=True, cache_hit=True)
        except LLMError as e:
            return _flash_redirect(str(e), "jd_page")
        data["jd"] = jd
        if jd_changed:
            # JD 变了：旧的匹配/面试题/报告/训练/范文都基于上一个岗位，必须作废。
            # 这里刻意不传 sid —— 缓存在 compute 之前已经清过，传了会把刚写进去的
            # 新匹配结果一起删掉。
            invalidate(data, "jd")
        data["match"] = result
        elapsed = round(time.time() - t0, 1)
        return render_template(
            "match_result.html",
            match=result,
            elapsed=elapsed,
            viz_health=health_card(data.get("diagnosis") or {}, result),
        )

    @app.route("/diagnosis")
    def diagnosis_result():
        """回溯：查看已完成的简历诊断结果。"""
        data = _get_session()
        if not data.get("diagnosis"):
            # 查看简历诊断的前提是已上传简历、完成了诊断 —— 空会话/未诊断时
            # 直接引导去上传简历（这是该流程第一步，而非自指"先完成简历诊断"）。
            return _flash_redirect("请先上传简历并完成简历诊断，再回来查看结果。", "resume_page")
        return render_template(
            "diagnosis.html",
            diagnosis=data.get("diagnosis"),
            elapsed=0,  # 回溯查看，不重新计算耗时
        )

    @app.route("/match")
    def match_result():
        """回溯：查看已完成的岗位匹配结果。"""
        data = _get_session()
        if not data.get("match"):
            # 查看匹配结果的前置是「简历 + JD」：缺哪个就引导去补哪个，不写\"前序步骤：岗位匹配\"自指。
            plain = data.get("resume_plain") or data.get("resume_raw", "")
            if not plain.strip():
                return _flash_redirect("请先上传简历，再去做岗位匹配。", "resume_page")
            if not (data.get("jd") or "").strip():
                return _flash_redirect("请先粘贴岗位 JD，再去做岗位匹配。", "jd_page")
            return _flash_redirect("请先完成岗位匹配，再回来查看结果。", "jd_page")
        match = data.get("match")
        return render_template(
            "match_result.html",
            match=match,
            elapsed=0,
            viz_health=health_card(data.get("diagnosis") or {}, match or {}),
        )

    @app.route("/optimize")
    def optimize_result():
        """回溯：查看已完成的简历优化结果。"""
        data = _get_session()
        if not (data.get("optimized") and str(data.get("optimized")).strip()):
            # 查看优化结果的前置是「已上传简历」（最好已有 JD）：缺简历跳上传，不写\"前序步骤：简历优化\"自指。
            plain = data.get("resume_plain") or data.get("resume_raw", "")
            if not plain.strip():
                return _flash_redirect("请先上传简历，再做简历优化。", "resume_page")
            if not (data.get("jd") or "").strip():
                return _flash_redirect("请先粘贴岗位 JD，再做简历优化。", "jd_page")
            return _flash_redirect("请先完成简历优化，再回来查看结果。", "resume_optimize")
        return render_template(
            "optimized.html",
            optimized=data.get("optimized"),
            elapsed=0,
        )

