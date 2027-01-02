# -*- coding: utf-8 -*-
"""诊断、JD 匹配与简历优化的结果页。

负责：/resume/diagnosis、/jd、/jd/match、/diagnosis、
/match、/optimize。URL、endpoint 名与处理逻辑均保持不变。
"""

import time

import config
from flask import redirect, render_template, request, session as flask_session, url_for

from services import cache_util, flow_actions, job_reco, runlog
from services.session_keys import invalidate
from services.viz import health_card
from web.common import safe_append_trail, unpack_deps
from web.system import _sentence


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
        if not flow_actions.resume_text(data):
            return _flash_redirect("请先上传简历。", "resume_page")

        from llm import LLMError

        # 与异步路径同源（2027-01-01 P2-5）：缓存 / 记账 / 轨迹收在
        # flow_actions.diagnose，这里只负责渲染（耗时 + 判断依据）。
        sid = flask_session.get("sid")
        t0 = time.time()
        try:
            result, _hit = flow_actions.diagnose(data, sid)
        except LLMError as e:
            return _flash_redirect(str(e), "resume_page")
        elapsed = round(time.time() - t0, 1)

        # 「它凭什么这么判断」：拿这份简历去检索知识库，命中的条目就是评分依据。
        # 可解释性必须出现在结果页——藏在设置页里没人会去找。
        kb_hits = []
        try:
            from services import kb_admin

            plain = data.get("resume_plain") or data.get("resume_raw", "")
            kb_hits = (kb_admin.search_preview("pitfalls", plain) or {}).get("items") or []
        except Exception:  # noqa: BLE001 —— 检索失败不能影响诊断结果
            kb_hits = []

        return render_template(
            "diagnosis.html",
            diagnosis=result,
            elapsed=elapsed,
            kb_hits=kb_hits[:8],
        )

    @app.route("/jd")
    def jd_page():
        """步骤 3：AI 按简历推荐方向/岗位，或自己粘贴 JD。

        页面里两块并列：上面是「根据简历推荐方向 → 选岗位 → 典型要求（可改）」，
        下面仍是原来的「上传/粘贴 JD」。下游的 /jd/match 完全没变。
        """
        data = _get_session()
        choice = data.get("job_choice") or None
        return render_template(
            "jd.html",
            jd=data.get("jd_draft") or data.get("jd", ""),
            reco=data.get("job_reco") or None,
            choice=choice,
            search_links=job_reco.platform_links((choice or {}).get("position") or ""),
        )

    @app.route("/jd/recommend", methods=["POST"])
    def jd_recommend():
        """模型读简历 → 推荐 3 个方向（每个方向 2~3 个岗位）。"""
        data = _get_session()
        ok, hint = config.check_api_key()
        if not ok:
            return _flash_redirect(hint, "index", category="error", setup=1)
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历，再来推荐岗位方向。", "resume_page")
        from llm import LLMError

        try:
            with runlog.action("job_reco"):
                reco, error = job_reco.recommend(plain)
        except LLMError as e:
            return _flash_redirect(str(e), "jd_page", category="error")
        if error or not reco:
            return _flash_redirect(
                "AI 这次没给成推荐：" + _sentence(error or "原因不明"), "jd_page", category="error"
            )
        data["job_reco"] = {"at": time.strftime("%Y-%m-%d %H:%M"), "directions": reco["directions"]}
        return _flash_redirect(
            "已按你的简历推荐了 3 个方向：点一个方向里的岗位，看看它的典型要求。", "jd_page", category="ok"
        )

    @app.route("/jd/typical", methods=["POST"])
    def jd_typical():
        """选中的岗位 → 模型写典型要求（不是实时招聘信息），填进 JD 草稿框。"""
        data = _get_session()
        ok, hint = config.check_api_key()
        if not ok:
            return _flash_redirect(hint, "index", category="error", setup=1)
        plain = data.get("resume_plain") or data.get("resume_raw", "")
        if not plain.strip():
            return _flash_redirect("请先上传简历。", "resume_page")
        direction = (request.form.get("direction") or "").strip()[:40]
        position = (request.form.get("position") or "").strip()[:60]
        if not position:
            return _flash_redirect("还没选岗位：从推荐方向里点一个岗位。", "jd_page", category="error")
        from llm import LLMError

        try:
            with runlog.action("job_typical"):
                result, error = job_reco.typical(position, direction)
        except LLMError as e:
            return _flash_redirect(str(e), "jd_page", category="error")
        if error or not result:
            return _flash_redirect(
                "AI 这次没写成岗位要求：" + _sentence(error or "原因不明"), "jd_page", category="error"
            )
        data["jd_draft"] = result["jd"]
        data["job_choice"] = {
            "direction": direction,
            "position": position,
            "jd_source": "ai_typical",
            "confidence": result.get("confidence") or "",
            "caveat": result.get("caveat") or "",
            "at": time.strftime("%Y-%m-%d %H:%M"),
        }
        return _flash_redirect(
            "已把「" + position + "」的典型要求填到下面的 JD 框（可改）。"
            "这不是实时招聘信息，投递前请去平台核对真实 JD。",
            "jd_page",
            category="ok",
            _anchor="recoChoice",  # 选完直接滚到「已选岗位」条（2027-01-03 作者反馈）
        )

    @app.route("/jd/match", methods=["POST"])
    def jd_match():
        """JD 岗位匹配分析。"""
        data = _get_session()
        ok, hint = config.check_api_key()
        if not ok:
            return _flash_redirect(hint, "index", category="error", setup=1)
        if not flow_actions.resume_text(data):
            return _flash_redirect("请先上传简历。", "resume_page")

        # JD 输入来源二选一：上传的 PDF/Word 文件，或直接粘贴文本。
        # 解析/守卫/换 JD 作废/缓存全在 flow_actions（同步/异步共用）；
        # 这里只把上传文件读成字节交给它。
        from services.resume_form import JDParseError

        upload = None
        if "file" in request.files and request.files["file"].filename:
            f = request.files["file"]
            upload = {"name": f.filename, "data": f.read()}
        try:
            jd = flow_actions.resolve_jd(request.form, upload)
        except JDParseError as e:
            return _flash_redirect(str(e), "jd_page")

        from llm import LLMError

        sid = flask_session.get("sid")
        t0 = time.time()
        try:
            result, _hit = flow_actions.match(data, sid, jd)
        except LLMError as e:
            return _flash_redirect(str(e), "jd_page")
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

