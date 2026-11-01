# -*- coding: utf-8 -*-
"""职途 AI 主流程路由层（纯模块拆分，零行为变化）。

从 app.py 拆出：同步五步流程路由（简历/诊断/匹配/面试/优化）、
提问式简历生成、api_key 配置、只读回溯路由。

设计约束：
- 不在模块顶层 import app —— 由 app.py 在装配阶段调用 register(app) 注册路由，
  保持 view function 名与 URL 路径一字不改（模板 url_for 依赖同名解析）。
- 共享会话/工具函数（_get_session/_cleanup_expired/_flash_redirect 等）从 app import
  —— 但这些模块只被 app.py 在 main 入口处延迟 import 注册，此时 app 已构造完成。
"""

import json
import os
import time

from services.session_keys import invalidate

from flask import (
    jsonify,
    redirect,
    render_template,
    request,
    session as flask_session,
    url_for,
    flash,
    Response,
    stream_with_context,
)


def register(app, deps=None):
    """注册主流程全部路由。app 为已构造的 Flask 实例。

    deps: 依赖注入字典（消除 `from app import` 导致的「python app.py 双模块副本」
          会话分裂问题）：
        - _SESSIONS / _get_session / _new_session / _cleanup_expired / _flash_redirect
        - _gen_id / _default_tmp_dir
    由 app.py 在装配时传入其当前模块作用域内的同名对象，保证 context_processor
    与路由处理器引用同一份会话存储。
    """
    deps = deps or {}
    _SESSIONS = deps["_SESSIONS"]
    _get_session = deps["_get_session"]
    _cleanup_expired = deps["_cleanup_expired"]
    _flash_redirect = deps["_flash_redirect"]
    _gen_id = deps["_gen_id"]
    _default_tmp_dir = deps["_default_tmp_dir"]

    import config
    from services.export import report_to_text, text_to_docx, text_to_pdf
    from services.interview import FOLLOWUP_LIMITS, ensure_exchange, init_state
    from services.viz import followup_timeline, health_card, score_strip

    # ---------- 首页 ----------

    @app.route("/")
    def index():
        return render_template(
            "index.html",
            can_start=bool(config.SILICONFLOW_API_KEY),
            has_api_key=bool(config.SILICONFLOW_API_KEY),
        )

    @app.route("/health")
    def health():
        """API 连通性检查页：调用一次模型验证 Key 与网络。"""
        from llm import LLMError, chat

        if not config.SILICONFLOW_API_KEY:
            # 提示语复用 config.check_api_key()：它会按当前服务商说明去哪拿 Key，
            # 避免在 DeepSeek 环境下让人去找 SILICONFLOW_API_KEY 这个变量名。
            _ok, hint = config.check_api_key()
            flash(hint, "error")
            return redirect(url_for("index"))
        try:
            reply = chat(
                "你是一个连通性测试助手，只用一句话回答。",
                "你好，请回复：连接正常。",
                max_tokens=20,
                temperature=0,
            )
            return render_template("health.html", result=reply.strip())
        except LLMError as e:
            flash(str(e), "error")
            return redirect(url_for("index"))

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

        raw_text = ""

        # 1) 处理上传的文件（PDF / Word .docx / 纯文本 .txt）：内存字节解析，零临时文件落盘
        #    （v3.0 输入管线加固：不再写临时路径 —— 规避路径含特殊字符/中文/权限的
        #    一切可能；也避免上传内容在磁盘上留下副本）
        if "file" in request.files and request.files["file"].filename:
            f = request.files["file"]
            fname = f.filename.lower()
            is_pdf = fname.endswith(".pdf")
            is_docx = fname.endswith(".docx")
            is_txt = fname.endswith(".txt")
            if not (is_pdf or is_docx or is_txt):
                return _flash_redirect("仅支持 .pdf / .docx / .txt 文件，请重新上传。", "resume_page")
            try:
                from resume_parser import (
                    MAX_UPLOAD_BYTES,
                    ParseError,
                    extract_docx_text,
                    extract_pdf_text,
                    extract_txt_text,
                )
                # 客户端可能伪造超长内容，先落字节再判大小（不依赖 Content-Length）。
                # 注意用独立变量 raw_bytes，勿复用会话字典 data（否则后续 data["resume_raw"]
                # / data.pop(...) 会在 bytes 上操作 → 'bytes' object does not support item assignment 500）。
                raw_bytes = f.read()
                if not raw_bytes:
                    return _flash_redirect("上传的文件为空，请重新上传。", "resume_page")
                if len(raw_bytes) > MAX_UPLOAD_BYTES:
                    return _flash_redirect(
                        f"文件超过大小上限（{MAX_UPLOAD_BYTES // 1024 // 1024}MB），请压缩后重试或直接粘贴文本。",
                        "resume_page",
                    )
                if is_pdf:
                    raw_text = extract_pdf_text(raw_bytes)
                elif is_docx:
                    raw_text = extract_docx_text(raw_bytes)
                else:
                    raw_text = extract_txt_text(raw_bytes)
            except ParseError as e:
                return _flash_redirect(str(e), "resume_page")
            except Exception as e:
                return _flash_redirect(f"文件解析失败：{e}\n（如反复失败，请直接粘贴简历文本。）", "resume_page")
        # 2) 或用户直接粘贴文本
        else:
            pasted = request.form.get("resume_text", "").strip()
            if not pasted:
                return _flash_redirect("请上传 PDF / Word / txt 文件或粘贴简历文本。", "resume_page")
            from resume_parser import MAX_RESUME_CHARS, clean_text
            if len(pasted) > MAX_RESUME_CHARS:
                return _flash_redirect(
                    f"粘贴的简历过长（{len(pasted)} 字，上限 {MAX_RESUME_CHARS} 字）。"
                    "请精简后重试，或将最核心的经历放在最前面。",
                    "resume_page",
                )
            raw_text = clean_text(pasted)

        if not raw_text.strip():
            return _flash_redirect("未能从文件中提取到文本，请换用粘贴方式。", "resume_page")
        # 文本长度守卫（v3.0）：超过硬上限拒绝（避免撑爆服务内存/LLM 上下文）；
        # 未超过但超过服务侧截断点时，把「截取提示」存会话，由解析结果页明示给用户。
        from resume_parser import MAX_RESUME_CHARS, trunc_note

        if len(raw_text) > MAX_RESUME_CHARS:
            return _flash_redirect(
                f"简历文本过长（{len(raw_text)} 字，上限 {MAX_RESUME_CHARS} 字）。"
                "请精简后重试，或将最核心的经历放在最前面。",
                "resume_page",
            )
        data["trunc_note"] = trunc_note(len(raw_text))

        data["resume_raw"] = raw_text
        # 换了简历：结构化、诊断、JD 匹配、面试报告等全部下游结果都失效
        invalidate(data, "resume")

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
        edited = request.form.get("resume_text", "").strip()
        old_plain = (data.get("resume_plain") or "").strip()
        fields = [
            ("name", "姓名"),
            ("phone", "电话"),
            ("email", "邮箱"),
            ("school", "学校"),
            ("major", "专业"),
            ("degree", "学历"),
            ("graduation_year", "毕业年份"),
        ]
        field_vals = {key: request.form.get(key, "").strip() for key, _ in fields}
        has_fields = any(field_vals.values())
        if has_fields:
            # 逐字段组装，完整镜像 format_plain 的结构，避免丢掉教育/实习/技能。
            lines = []
            basic = [f"{label}：{field_vals[key]}" for key, label in fields if field_vals[key]]
            if basic:
                lines += ["【基本信息】"] + basic + [""]

            def _section(title, keys):
                # keys: 逐行字段名后缀；同一行各字段用下标对齐（与 template 的 [] 名一致）
                vals = [request.form.getlist(k + "[]") for k in keys]
                n = max((len(v) for v in vals), default=0)
                built = []
                for i in range(n):
                    parts = []
                    for k_vals in vals:
                        if i < len(k_vals) and k_vals[i].strip():
                            parts.append(k_vals[i].strip())
                    if parts:
                        built.append(" | ".join(parts))
                if built:
                    lines.append(f"【{title}】")
                    lines.extend(built)   # 用 extend 而非 +=：避免嵌套函数内被当作局部变量
                    lines.append("")

            _section("教育背景", ["edu_time", "edu_school", "edu_major"])
            _section("实习经历", ["exp_time", "exp_org", "exp_role", "exp_detail"])
            _section("项目经历", ["proj_time", "proj_name", "proj_role", "proj_detail"])

            skills = [s.strip() for s in request.form.getlist("skills[]")]
            skills = [s for s in skills if s]
            if skills:
                lines.append("【技能】")
                lines.append("、".join(skills))
                lines.append("")

            summary = request.form.get("summary", "").strip()
            if summary:
                lines.append("【自我评价】")
                lines.append(summary)
                lines.append("")

            edited = "\n".join(lines)
            # 这里不再把基本字段写回 structured.basic：下面 invalidate 会把整个
            # structured 清掉（编辑后的正文才是准的），写回等于立刻被丢弃。
            # 回溯页对 structured 缺失有兜底，会直接展示编辑后的全文。
        if not edited:
            return _flash_redirect("修改后的简历不能为空。", "resume_extract")
        data["resume_plain"] = edited
        data["resume_raw"] = edited
        # 人工改了简历正文，与重新上传同等对待：旧诊断/匹配/面试报告不能继续沿用
        invalidate(data, "resume")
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
            text = build_resume(answers)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_build_start")
        data["resume_plain"] = text
        data["resume_raw"] = text
        data["resume_origin"] = "build"  # 标记由问卷生成，便于溯源说明

        # 换了简历，下游所有旧结果全部失效（build 与 resume 同一套依赖）
        invalidate(data, "build")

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

    @app.route("/resume/diagnosis")
    def step_diagnosis():
        """简历诊断页。"""
        data = _get_session()
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")

        from llm import LLMError
        from services.diagnosis import diagnose

        t0 = time.time()
        try:
            result = diagnose(plain)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_page")
        data["diagnosis"] = result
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

        t0 = time.time()
        try:
            result = match_jd(plain, jd)
        except LLMError as e:
            return _flash_redirect(str(e), "jd_page")
        # 只有 JD 真的变了才作废旧下游；同一个 JD 重跑匹配不应把报告清掉
        jd_changed = (data.get("jd") or "").strip() != jd.strip()
        data["jd"] = jd
        if jd_changed:
            # JD 变了：旧的匹配/面试题/报告/训练/范文都基于上一个岗位，必须作废
            invalidate(data, "jd")
        data["match"] = result
        elapsed = round(time.time() - t0, 1)
        return render_template(
            "match_result.html",
            match=result,
            elapsed=elapsed,
            viz_health=health_card(data.get("diagnosis") or {}, result),
        )

    @app.route("/interview/start")
    def interview_start():
        """生成面试问题。"""
        data = _get_session()
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        jd = data.get("jd", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")
        if not jd.strip():
            return _flash_redirect("请先粘贴岗位 JD。", "jd_page")

        from llm import LLMError
        from services.interview import generate_questions, init_state

        t0 = time.time()
        try:
            questions = generate_questions(plain, jd)
        except LLMError as e:
            return _flash_redirect(str(e), "jd_page")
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
        idx = min(int(state.get("idx") or 0), max(0, len(exchanges) - 1))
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
        )

    def _advance_if_last(state, idx):
        """推进到下一题；若已是末题则置 done。追问结束 / 跳过 / 下一题共用。"""
        exchanges = state.get("exchanges") or []
        nxt = min(int(state.get("idx") or 0) + 1, len(exchanges))
        if nxt >= len(exchanges):
            state["done"] = True
            state["idx"] = len(exchanges) - 1
        else:
            state["idx"] = nxt

    def _finish_exchange(ex):
        """本题追问收尾：清掉待答状态，同时同步兼容字段，旧模板逻辑仍可推导。"""
        ex["pending"] = False
        ex["followup_prompt"] = ""
        ex["followup_answered"] = True

    def _maybe_followup(data, state, ex, q) -> bool:
        """按当前轮数上限与 AI 判断，决定是否再追一轮；不改 idx。

        返回值 = 现在是否还有一条待答追问。调用方据此决定「停在本题」还是
        「进入下一题」：统一成"不再追问就自动往下走"，用户不必每题都点一次
        「下一题」（旧的单轮版本就是这样，改多轮时别把它改回去）。
        """
        from services.interview import decide_followup  # 延迟导入：测试可 patch 模块属性

        ex = ensure_exchange(ex)
        mode = data.get("followup_mode")
        if mode not in FOLLOWUP_LIMITS:
            mode = "deep"
        limit = FOLLOWUP_LIMITS[mode]
        rounds = int(ex.get("rounds") or 0)

        if not q or rounds >= limit:
            _finish_exchange(ex)
            return False

        # 判定异常时 decide_followup 自己会返回 need=False，这里再兜一层，
        # 保证任何意料之外的问题都不会把「答题」卡死。
        try:
            decision = decide_followup(
                q, ex.get("turns") or [], ex.get("followups") or [], limit - rounds
            )
        except Exception:
            decision = {"need": False, "question": ""}

        question = str((decision or {}).get("question") or "").strip()
        if (decision or {}).get("need") and question:
            ex["turns"].append({"role": "assistant", "text": question})
            ex["followups"].append(question)
            ex["rounds"] = rounds + 1
            ex["pending"] = True
            ex["followup_prompt"] = question
            ex["followup_answered"] = False
            return True
        _finish_exchange(ex)
        return False

    @app.route("/interview/answer", methods=["POST"])
    def interview_answer():
        """保存当前题首次作答，并让 AI 判断是否继续追问。

        - 提交正文：记录 user turn → 调 _maybe_followup（可能连追多轮的第一轮）。
          无论是否追问都停在本题，由用户点「下一题」推进。
        - 点「这题先跳过」：记特殊标记 → 不做追问判断 → 直接推进。
        """
        data = _get_session()
        state = data.get("interview_state") or {}
        exchanges = state.get("exchanges") or []
        if not exchanges:
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        idx = min(int(state.get("idx") or 0), max(0, len(exchanges) - 1))
        skip = request.form.get("skip") == "1"
        text = (request.form.get("answer", "") or "").strip()
        if not text and not skip:
            return _flash_redirect("还没写内容，写一句再提交吧。", "interview_play")
        ex = ensure_exchange(exchanges[idx])
        if skip:
            ex["turns"].append({"role": "user", "text": "（这题先跳过）"})
            _finish_exchange(ex)
            _advance_if_last(state, idx)
        else:
            ex["turns"].append({"role": "user", "text": text})
            q = next((x for x in data.get("questions", []) if x.get("id") == ex.get("qid")), None)
            if _maybe_followup(data, state, ex, q):
                state["idx"] = idx          # 有新一轮追问：停在本题让它被回答
            else:
                _advance_if_last(state, idx)  # 不再追问：直接进下一题
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/followup_answer", methods=["POST"])
    def interview_followup_answer():
        """用户提交对当前追问的回答 → 再让 AI 判断是否继续追问（多轮来源）。

        有下一轮：停在本题展示新追问；已收尾：也停在本题，等用户点「下一题」，
        避免回答刚提交就被页面跳走、还没看完就换了题。
        """
        data = _get_session()
        state = data.get("interview_state") or {}
        exchanges = state.get("exchanges") or []
        if not exchanges:
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        idx = min(int(state.get("idx") or 0), max(0, len(exchanges) - 1))
        ex = ensure_exchange(exchanges[idx])
        skip = request.form.get("skip") == "1"
        text = (request.form.get("answer", "") or "").strip()
        ex["turns"].append({"role": "user", "text": "（跳过追问）" if skip else (text or "（跳过追问）")})
        if skip or not text:
            # 用户已经明确不补充了，等同于停止条件里的「表示不清楚」，不再消耗一次模型判断。
            _finish_exchange(ex)
        else:
            q = next((x for x in data.get("questions", []) if x.get("id") == ex.get("qid")), None)
            if _maybe_followup(data, state, ex, q):
                state["idx"] = idx
            else:
                _advance_if_last(state, idx)
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/skip_followup", methods=["POST"])
    def interview_skip_followup():
        """用户点「够了，进入下一题」：结束本题追问并直接推进。"""
        data = _get_session()
        state = data.get("interview_state") or {}
        exchanges = state.get("exchanges") or []
        if not exchanges:
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        idx = min(int(state.get("idx") or 0), max(0, len(exchanges) - 1))
        ex = ensure_exchange(exchanges[idx])
        ex["turns"].append({"role": "user", "text": "（结束追问，进入下一题）"})
        _finish_exchange(ex)
        _advance_if_last(state, idx)
        data["interview_state"] = state
        return redirect(url_for("interview_play"))

    @app.route("/interview/mode", methods=["POST"])
    def interview_mode():
        """切换追问模式。只认 fast/deep，非法值静默忽略（保持当前设置）。"""
        data = _get_session()
        mode = (request.form.get("mode") or "").strip()
        if mode in FOLLOWUP_LIMITS:
            data["followup_mode"] = mode
        return redirect(url_for("interview_play"))

    @app.route("/interview/next", methods=["POST"])
    def interview_next():
        """推进到下一题（或最后一题答完标记 done）。纯会话操作，不调模型。"""
        data = _get_session()
        state = data.get("interview_state") or {}
        exchanges = state.get("exchanges") or []
        if not exchanges:
            return _flash_redirect("请先进入模拟面试。", "interview_start")
        _advance_if_last(state, int(state.get("idx") or 0))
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

        t0 = time.time()
        try:
            report = evaluate_answers(questions, answers)
        except LLMError as e:
            return _flash_redirect(str(e), "interview_start")
        data["report"] = report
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
            viz_strip=score_strip(report, questions),
            viz_timeline=followup_timeline(exchanges),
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

        from services.history import append_record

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
        from services.history import delete_all, delete_one

        record_id = (request.form.get("id") or "").strip()
        if record_id:
            delete_one(record_id)
        else:
            delete_all()
        return redirect(url_for("interview_history_page"))

    @app.route("/interview/history")
    def interview_history_page():
        """面试复盘页：只读本机 JSON，不调用模型、不发网络请求。"""
        from services.history import load_all

        return render_template("history.html", records=load_all())

    # ---------- 流式（SSE）：聊天类输出边生成边显示 ----------
    # 只给"聊天类"上流式：追问、深度训练、满分范文本来就是一段话，适合逐字长出来；
    # 诊断/匹配/评估输出的是 JSON，要先解析成卡片，流出来是一堆括号反而难看。
    #
    # 现状（2026-11-01）：三个接口已实现并通过后端实测（首块 2.8-3.7s，远早于整段完成），
    # 但前端接线在真浏览器里没跑通（气泡能长出来，结束后没切到下一状态），已回滚到
    # 同步 + 打字机的稳定路径。保留接口供下一轮重做接线用，前端当前不调用它们。
    def _sse(payload: dict) -> str:
        return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

    def _stream_response(gen):
        return Response(
            stream_with_context(gen()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",   # 关掉代理/浏览器的预缓冲，否则会攒一坨再吐
                "Connection": "keep-alive",
            },
        )

    @app.route("/report/train/<qid>/stream", methods=["POST"])
    def report_train_stream(qid):
        """深度训练（流式版）：先落用户这句，边生成边推，结束后落教练这轮回应。"""
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告，再进入逐题训练。"}), 400
        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400
        msg = (request.form.get("msg", "") or "").strip()
        if not msg:
            return jsonify({"error": "写一句你的困惑再发送吧。"}), 400

        trains = data.setdefault("train", {})
        turns = trains.setdefault(qid, {}).setdefault("turns", [])
        turns.append({"role": "user", "text": msg})

        from llm import LLMError
        from services.interview import generate_train_reply_stream

        def gen():
            acc = []
            try:
                for piece in generate_train_reply_stream(q, turns):
                    acc.append(piece)
                    yield _sse({"delta": piece})
            except LLMError as e:
                turns.pop()          # 回滚这句，避免留下没人答的问题
                yield _sse({"error": str(e)})
                return
            turns.append({"role": "assistant", "text": "".join(acc)})
            data["train"] = trains
            yield _sse({"done": True})

        return _stream_response(gen)

    @app.route("/report/answer/<qid>/stream", methods=["POST"])
    def report_answer_stream(qid):
        """满分范文（流式版）：点开就开写，边写边显示，结束后写进会话缓存。"""
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告。"}), 400
        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400

        cache = data.setdefault("demo_answers", {})
        if cache.get(qid):
            def cached():
                yield _sse({"delta": cache[qid]})
                yield _sse({"done": True, "cached": True})

            return _stream_response(cached)

        answers = data.get("answers") or []
        a = next((x for x in answers if x.get("id") == qid), {}) or {}

        from llm import LLMError
        from services.interview import generate_model_answer_stream

        def gen():
            acc = []
            try:
                for piece in generate_model_answer_stream(q, a.get("turns") or []):
                    acc.append(piece)
                    yield _sse({"delta": piece})
            except LLMError as e:
                yield _sse({"error": str(e)})
                return
            cache[qid] = "".join(acc).strip()
            yield _sse({"done": True})

        return _stream_response(gen)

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

        idx = min(int(state.get("idx") or 0), max(0, len(exchanges) - 1))
        ex = ensure_exchange(exchanges[idx])
        q = next((x for x in data.get("questions", []) if x.get("id") == ex.get("qid")), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400

        ex["turns"].append({"role": "user", "text": text})
        if not _maybe_followup(data, state, ex, q):
            _advance_if_last(state, idx)
        state["idx"] = idx
        data["interview_state"] = state
        prompt = ex.get("followup_prompt") if ex.get("pending") else ""

        def gen():
            if prompt:
                yield _sse({"delta": prompt})
            yield _sse({"done": True, "no_followup": not prompt})

        return _stream_response(gen)

    @app.route("/report/train/<qid>", methods=["POST"])
    def report_train(qid):
        """报告页逐题深度训练：追加一条求职者回答 → 生成面试官下一步回应。

        同步等待 LLM（短回复，失败时 llm.py 超时兜底）。**问答型，绝不进 LLM 缓存。**
        只读 report 校验；训练对话存 session[\"train\"]。返回 {reply} 或 {error}+错误状态码。
        """
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告，再进入逐题训练。"}), 400
        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400
        msg = (request.form.get("msg", "") or "").strip()
        if not msg:
            return jsonify({"error": "还没写内容。"}), 400

        trains = data.setdefault("train", {})
        turns = trains.setdefault(qid, {}).setdefault("turns", [])
        turns.append({"role": "user", "text": msg})  # 先暂存，失败则回滚

        from llm import LLMError
        from services.interview import generate_train_reply

        try:
            reply = generate_train_reply(q, turns)
        except LLMError as e:
            # 回滚本次 user turn，避免残留下一条没人答的问题
            turns.pop()
            if not turns and qid in trains:
                trains.pop(qid, None)
            return jsonify({"error": str(e)}), 500
        turns.append({"role": "assistant", "text": reply})
        data["train"] = trains
        return jsonify({"reply": reply})

    @app.route("/report/answer/<qid>", methods=["POST"])
    def report_answer(qid):
        """按需生成某题的满分示范回答（报告页「点开再生成」）。

        背景：评估报告原先要求 6 题各写 200 字范文，一次要吐 2000+ token，
        实测 41 秒。模板里范文本来就是折叠的，所以拆成懒加载：
        报告先出（10-15 秒），用户点开某题再单独调一次（3-6 秒），结果缓存在会话里。
        """
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告。"}), 400

        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400

        cache = data.setdefault("demo_answers", {})
        if cache.get(qid):
            return jsonify({"answer": cache[qid], "cached": True})

        answers = data.get("answers") or []
        a = next((x for x in answers if x.get("id") == qid), {}) or {}

        from llm import LLMError
        from services.interview import generate_model_answer

        try:
            text = generate_model_answer(q, a.get("turns") or [])
        except LLMError as e:
            return jsonify({"error": str(e)}), 502
        if not text:
            return jsonify({"error": "AI 没有返回内容，请重试。"}), 502

        cache[qid] = text
        return jsonify({"answer": text})

    # ---------- 步骤回溯路由（只读会话渲染结果页，不重新调用大模型） ----------

    @app.route("/progress")
    def progress_result():
        """回溯：5 步求职进度时间线（只读会话，不调用大模型）。

        用 context_processor 注入的 step_states（done/link 由会话结果实时判定）
        渲染时间线：已完成步骤打勾可点回看，未完成步骤给下一步引导按钮。
        首页「我的求职进度」卡片入口指向此页。
        """
        # 每步的引导：未完成时给出「为什么去这里 + 按钮」，已完成则只回看。
        guides = {
            1: {"desc": "把简历（PDF/Word/文本）交给 AI，是全流程的起点。",
                "btn": "去上传简历", "endpoint": "resume_page"},
            2: {"desc": "AI 逐段拆解简历，找出缺量化/排版/关键词硬伤。",
                "btn": "去简历诊断", "endpoint": "step_diagnosis"},
            3: {"desc": "粘贴目标岗位 JD，AI 对比给出匹配度与缺失项。",
                "btn": "去粘贴 JD", "endpoint": "jd_page"},
            4: {"desc": "基于简历 + JD 生成针对性面试问题并模拟作答。",
                "btn": "去模拟面试", "endpoint": "interview_start"},
            5: {"desc": "按目标岗位重写关键段落，让简历更贴合 JD。",
                "btn": "去简历优化", "endpoint": "resume_optimize"},
        }
        # 针对步骤 2：必须已有简历；步骤 3/4：需要简历（+JD）。模板用 next_target 判断。
        return render_template("progress.html", guides=guides)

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

    @app.route("/interview")
    def interview_result():
        """回溯：查看已完成的面试评估报告（未评估则提示先进入面试）。"""
        data = _get_session()
        if data.get("report"):
            questions = data.get("questions", [])
            exchanges = (data.get("interview_state") or {}).get("exchanges") or []
            report = data.get("report")
            return render_template(
                "report.html",
                report=report,
                elapsed=0,
                questions=questions,
                train=data.get("train", {}),
                viz_strip=score_strip(report, questions),
                viz_timeline=followup_timeline(exchanges),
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

    def _download_bytes(b: bytes, filename: str, mimetype: str):
        from flask import Response

        resp = Response(b, mimetype=mimetype)
        resp.headers["Content-Disposition"] = f"attachment; filename={filename}"
        return resp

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
        return _download_bytes(b, "optimized_resume.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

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
        return _download_bytes(b, "optimized_resume.pdf", "application/pdf")

    @app.route("/report/download/docx")
    def report_download_docx():
        """下载面试评估报告（Word）。"""
        data = _get_session()
        report = data.get("report")
        if not report:
            return _flash_redirect("请先生成面试评估报告。", "interview_result")
        try:
            b = text_to_docx(report_to_text(report), title="职途AI · 模拟面试评估报告")
        except Exception as e:
            return _flash_redirect(f"Word 导出失败（{e}），请改用 txt 或 PDF 下载。", "interview_result")
        return _download_bytes(b, "interview_report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    @app.route("/report/download/pdf")
    def report_download_pdf():
        """下载面试评估报告（PDF）。"""
        data = _get_session()
        report = data.get("report")
        if not report:
            return _flash_redirect("请先生成面试评估报告。", "interview_result")
        try:
            b = text_to_pdf(report_to_text(report), title="职途AI · 模拟面试评估报告")
        except Exception as e:
            return _flash_redirect(f"PDF 导出失败（{e}），请改用 txt 或 Word 下载。", "interview_result")
        return _download_bytes(b, "interview_report.pdf", "application/pdf")

    @app.route("/reset")
    def reset():
        """清空会话，重新开始。"""
        sid = flask_session.get("sid")
        if sid:
            _SESSIONS.pop(sid, None)
            flask_session.pop("sid", None)
        return redirect(url_for("index"))

    # ---------- api_key 配置（网页兜底） ----------

    @app.route("/api_key", methods=["POST"])
    def api_key_route():
        """网页端配置 API Key：保存到本机 config.json，重新加载后回到首页。

        网页兜底方案（替代 tkinter 弹窗，exe 打包后也能可靠工作）：
        - 用户在首页填入 Key → POST 到这里
        - 保存到 %USERPROFILE%/.zhitu_ai/config.json（本机，仅此一次写入）
        - 重新加载 config 使 Key 立即生效
        - 刷新回首页（此时已可正常使用）
        """
        key = request.form.get("api_key", "").strip()
        if not key:
            return _flash_redirect("API Key 不能为空。", "index")
        config.save_api_key(key)
        config.reload_api_key()
        # llm._get_client() 会按创建时的 Key 缓存客户端；不重置的话，填错 Key 触发 401
        # 后再改成正确的 Key 仍然是 401，直到重启进程。这里必须无条件重置。
        from llm import reset_client

        reset_client()
        return _flash_redirect("已保存并启用，开始使用。", "index", category="ok")

    @app.route("/api_key/reset")
    def api_key_reset():
        """重置 API Key：删除本机 config.json 中保存的 Key，回到首页重新填写。

        解决误填 Key 后没有修改入口的问题：删除后首页会重新显示输入框。
        """
        config.clear_api_key()
        config.reload_api_key()
        # 与保存路径同理：环境变量里可能仍有 Key（reload 后非空），但内存里的客户端
        # 还拿着旧的；无条件重置才能保证下一次调用用上当前配置。
        from llm import reset_client

        reset_client()
        return _flash_redirect("已重置 API Key，请重新填写正确的 Key。", "index", category="ok")

    # ---------- 知识库可视化（/kb，普通用户可增改，产品功能） ----------
    # 从原 routes_dev.py 迁入（该文件随 OPC 清理删除）；/kb 无 OPC 门控，
    # 依赖 services/kb_admin.py（保留）对 knowledge_base/*.json 做 CRUD。
    def _kb_handle(lib: str, action: str, dry: bool = False):
        """知识库管理核心处理（list/get/add/update/delete/move/search 共用逻辑）。"""
        from services import kb_admin

        spec_exists = lib in kb_admin.LIBS
        if not spec_exists:
            return {"ok": False, "error": "未知库"}
        if action == "list":
            return {"ok": True, "items": kb_admin.list_items(lib)}
        if action == "get":
            idx = request.args.get("idx", type=int)
            it = kb_admin.get_item(lib, idx)
            if it is None:
                return {"ok": False, "error": "索引越界"}
            return {"ok": True, "item": it}
        if action in ("add", "update", "delete", "move"):
            payload = request.get_json(silent=True) or {}
            if action == "add":
                ok, msg = kb_admin.add_item(lib, payload, dry=dry)
            elif action == "update":
                idx = int(payload.get("idx") or 0)
                ok, msg = kb_admin.update_item(lib, idx, payload, dry=dry)
            elif action == "delete":
                idx = int(payload.get("idx") or 0)
                ok, msg = kb_admin.delete_item(lib, idx, dry=dry)
            else:  # move
                idx = int(payload.get("idx") or 0)
                direction = payload.get("direction", "")
                ok, msg = kb_admin.move_item(lib, idx, direction, dry=dry)
            return {"ok": ok, "error": "" if ok else msg, "msg": msg}
        if action == "search":
            text = request.args.get("text", "")
            return {"ok": True, **kb_admin.search_preview(lib, text)}
        return {"ok": False, "error": "未知操作"}

    @app.route("/kb")
    def _kb_user_page():
        """知识库可视化页（普通用户入口，非 OPC 版，支持增改删）。"""
        from services import kb_admin
        return render_template(
            "kb_admin.html",
            kb=kb_admin.lib_meta(),
            kb_api_base="/kb/api",
        )

    @app.route("/kb/api/<lib>/<action>", methods=["GET", "POST"])
    def _kb_user_api(lib, action):
        """普通用户知识库 JSON API（list/get/add/update/delete/move/search）。"""
        try:
            dry = request.args.get("dry") == "1"
            return jsonify(_kb_handle(lib, action, dry=dry))
        except Exception as e:  # noqa: BLE001 —— 管理接口，把异常转成可读 JSON 而非 500
            return jsonify({"ok": False, "error": f"服务端异常：{type(e).__name__}: {e}"})
