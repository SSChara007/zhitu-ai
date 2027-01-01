# -*- coding: utf-8 -*-
"""首页、API 连通性检查与求职进度回溯。

负责：/、/health、/progress。
URL、endpoint 名与处理逻辑均保持不变。
"""

import json
import os

import config
from flask import flash, jsonify, redirect, render_template, request, url_for

from services import balance as balance_service
from web.common import unpack_deps


def _load_sample_experience() -> dict | None:
    """用户端「示例体验」的静态样例（examples/sample_experience.json，手写、不调模型）。"""
    try:
        path = config.resource_path(os.path.join("examples", "sample_experience.json"))
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:  # noqa: BLE001 —— 示例读不出来不该 500 整页，模板会说明
        return None
    return data if isinstance(data, dict) else None


def register(app, deps=None):
    """注册首页相关路由。app 为已构造的 Flask 实例。

    deps: 与其它 web 模块同一份依赖字典。/progress 的步骤状态由 app.py 的
          context_processor 注入，但"五步是否全做完"要读会话产物，因此这里取
          _get_session。
    """
    _get_session = unpack_deps(deps, "_get_session")._get_session

    # ---------- 首页 ----------

    @app.route("/")
    def index():
        # ?setup=1：已配置 Key 时也能重新打开填写表单，用来换 Key 或换服务商。
        # 以前只能先「重置 API Key」才能换，等于让用户在知道"我选错服务商"之前先删配置。
        force_setup = request.args.get("setup") == "1"
        has_key = bool(config.SILICONFLOW_API_KEY)
        return render_template(
            "index.html",
            can_start=has_key and not force_setup,
            has_api_key=has_key,
            # 模板据此决定是否渲染「手动指定来源 / 其它平台」的高级区。
            # 默认首屏只有主输入框，避免把选平台、填 URL 的复杂度摊给
            # 只想粘贴 DeepSeek/硅基流动 Key 的大多数用户。
            setup=force_setup,
        )

    @app.route("/api/balance")
    def balance_api():
        """首页「余额 …」提示用：查当前服务商还剩多少额度。

        只支持内置的两家（DeepSeek 官网 / 硅基流动）；自定义地址等不认识的平台
        返回 supported=False，首页就不显示余额，而不是显示一个假数字。
        """
        try:
            info = balance_service.check()
        except Exception:  # noqa: BLE001 —— 查余额失败不能把首页的提示请求打挂
            info = None
        if info is None:
            return jsonify({"supported": False, "ok": False, "line": "", "low": False})
        payload = {"supported": True}
        payload.update(info)
        return jsonify(payload)

    @app.route("/example")
    def example_page():
        """示例体验：不用 Key、不上传简历，先看一份诊断 + 一段追问（静态手写样例）。"""
        return render_template("example.html", sample=_load_sample_experience())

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
        # all_done：五步都完成时，页面底部给"下载成果 / 换岗位"的出口。
        # 判定看会话里四份产物是否齐全（简历上传 = 第 1 步，由 step_states 负责）。
        data = _get_session()
        all_done = all(
            data.get(k) for k in ("diagnosis", "match", "report", "optimized")
        )
        return render_template("progress.html", guides=guides, all_done=all_done)

