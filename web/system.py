# -*- coding: utf-8 -*-
"""系统设置：会话重置、API Key 配置与知识库可视化。

负责：/reset、/api_key、/api_key/reset、/kb、
/kb/api/<lib>/<action>。URL、endpoint 名与处理逻辑均保持不变。
"""

import config
from flask import (
    jsonify,
    redirect,
    render_template,
    request,
    session as flask_session,
    url_for,
)

from web.common import unpack_deps


def register(app, deps=None):
    """注册系统设置 / 知识库路由。app 为已构造的 Flask 实例。

    deps: _SESSIONS（重置会话要直接删记录）/ _flash_redirect 由 app.py 注入，
          与 context_processor 共用同一份会话存储（禁止反向导入 app 模块）。
    """
    d = unpack_deps(deps, "_SESSIONS", "_flash_redirect")
    _SESSIONS = d._SESSIONS
    _flash_redirect = d._flash_redirect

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
            # 失败时 msg 可能是错误列表（整库校验会一次给出多处问题）：
            # error 保持「一句话」兼容旧前端，errors 交给页面逐条渲染。
            if ok:
                return {"ok": True, "error": "", "errors": [], "msg": msg}
            errors = [str(e) for e in msg] if isinstance(msg, list) else [str(msg)]
            return {
                "ok": False,
                "error": "；".join(errors),
                "errors": errors,
                "msg": "；".join(errors),
            }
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

