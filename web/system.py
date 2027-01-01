# -*- coding: utf-8 -*-
"""系统设置：会话重置、API Key 配置与知识库可视化。

负责：/reset、/api_key、/api_key/reset、/kb、
/kb/api/<lib>/<action>。URL、endpoint 名与处理逻辑均保持不变。
"""

import config
from flask import (
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session as flask_session,
    url_for,
)

from web.common import unpack_deps

# 「先测一下」的硬上限：用户点按钮是在等一个结果，不是在等 AI 写文章。
# 15 秒还没回来就按超时失败处理，避免页面长时间转圈。
_PROBE_TIMEOUT_SECONDS = 15
# 只要求模型吐一两个 token，验证鉴权/网络即可（不产生可感知的费用）。
_PROBE_MAX_TOKENS = 8


def _sentence(text: str) -> str:
    """给一句提示补句号；已经以标点结尾就不再补，避免拼出「。。」。"""
    value = (text or "").strip()
    return value if value.endswith(("。", "！", "？")) else value + "。"


def _endpoint_label(url: str) -> str:
    """把用户填的接口地址缩成一句可读标签（给 custom 的成功/失败提示用）。

    只取主机名：完整 URL 可能很长，提示里用户只需要认出「是这一家」；
    从地址串里也能看出 Kimi(api.moonshot.cn) / 智谱 等平台，而 custom 的
    展示名统一是「其它平台」，单靠它无法告诉用户刚才连的是谁。
    """
    from urllib.parse import urlsplit

    value = (url or "").strip()
    try:
        host = urlsplit(value).netloc
    except Exception:
        host = ""
    return host or value or "自定义地址"


def _connection_error_text(err) -> str:
    """把 LLMError 收敛成一句用户能照着处理的失败原因。

    kind 比原始 message 稳定：401/余额/网络在 llm._normalize_error 里已经分类过，
    这里补一个短标签，保证「先测一下」不管走哪条异常路径都说人话。
    """
    kind = (getattr(err, "kind", "") or "").strip()
    raw = str(err).strip()
    label = {
        "no_key": "未配置 API Key",
        "auth": "API Key 无效或未授权（401）",
        "quota": "账户余额不足或额度已用完",
        "network": "网络连接失败",
        "timeout": "连接超时",
    }.get(kind)
    if label:
        # raw 里往往已经有更具体的原因（哪家服务商、怎么重置），保留它。
        return f"连接失败：{label}。{raw}" if raw and raw not in label else f"连接失败：{label}。"
    return f"连接失败：{raw}" if raw else "连接失败：未知错误，请稍后重试。"


def _probe_connection(
    tested_key: str,
    provider: str,
    base_url: str | None = None,
    model: str | None = None,
) -> tuple[bool, str]:
    """用指定 Key/服务商发一次极小的真实请求，返回 (是否成功, 可读文案)。

    base_url/model 只对 provider="custom" 生效：这两项由用户在设置页填写，
    不能拿内置服务商的默认端点去测（否则等于把 Key 发到别家）。
    为什么放在后台线程并 join 超时：llm.chat 自带重试与退避，网络半死时一次
    调用可能远超单次超时；页面必须按时返回，不能把「先测一下」变成永远转圈。

    关键约束：探测是**只读**操作，绝不能改写 config 的模块级配置。这里把
    「这一次的 Key/地址/模型/超时/重试」通过 llm.chat(override=...) 显式传入，
    全局配置和全局客户端在探测期间、探测结束后都保持原样——否则窗口内别的
    请求会误用探测用配置，探测结束时还会把用户刚保存的新 Key 恢复成旧值。
    """
    import threading

    from llm import LLMError, chat

    # 只读取当前生效值用于「沿用同一份配置」的判断，不写回。
    saved_base_url = config.SILICONFLOW_BASE_URL
    saved_model = config.MODEL_NAME
    saved_provider = config.PROVIDER
    provider = (provider or "").strip().lower()
    if provider not in config.PROVIDER_DEFAULTS:
        provider = saved_provider if saved_provider in config.PROVIDER_DEFAULTS else "siliconflow"

    base_url = (base_url or "").strip()
    model = (model or "").strip()
    if provider == "custom":
        # 只测用户这次填的地址/模型。两者都空时（例如不带表单的 /api_key/test）
        # 才回落到当前已保存的 custom 配置；只填一半则直接拒绝，避免拿半套
        # 配置去发请求、再返回一个看不出原因的 404。
        if not base_url and not model and provider == saved_provider:
            base_url, model = saved_base_url, saved_model
        if not (base_url and model):
            return False, "填了接口地址和模型名才能用。"
    # 同一家服务商沿用当前生效的 base_url/model（尊重环境变量里的自定义端点）；
    # 换了一家才用该服务商的默认值，否则会把 DeepSeek Key 发到硅基流动地址。
    elif provider == saved_provider:
        base_url, model = saved_base_url, saved_model
    else:
        base_url = config.PROVIDER_DEFAULTS[provider]["base_url"]
        model = config.PROVIDER_DEFAULTS[provider]["model"]

    # 本次最多等一次 15s；重试交给「再点一次」，不在页面里叠加重试。
    override = {
        "api_key": tested_key,
        "base_url": base_url,
        "model": model,
        "provider": provider,
        "timeout": min(
            config.LLM_TIMEOUT_SECONDS or _PROBE_TIMEOUT_SECONDS,
            _PROBE_TIMEOUT_SECONDS,
        ),
        "retries": 1,
    }

    result = {}

    def _work():
        try:
            reply = chat(
                "你是一个连通性测试助手，只用一句话回答。",
                "你好，请回复：连接正常。",
                max_tokens=_PROBE_MAX_TOKENS,
                temperature=0,
                override=override,
            )
            result["ok"] = True
            result["reply"] = (reply or "").strip()
        except LLMError as e:
            result["ok"] = False
            result["text"] = _connection_error_text(e)
        except Exception as e:  # noqa: BLE001 —— 测试按钮绝不能把页面打成 500
            result["ok"] = False
            result["text"] = f"连接失败：{type(e).__name__}: {e}"

    worker = threading.Thread(target=_work, name="api-key-probe", daemon=True)
    worker.start()
    worker.join(_PROBE_TIMEOUT_SECONDS)
    custom_note = (
        f"（接口 {_endpoint_label(base_url)}，模型 {model}；是不是地址或模型名填错了？）"
        if provider == "custom"
        else ""
    )
    if worker.is_alive():
        return (
            False,
            f"连接超时：{_PROBE_TIMEOUT_SECONDS} 秒内没有收到响应，请检查网络或稍后再试。"
            + custom_note,
        )
    if result.get("ok"):
        if provider == "custom":
            # custom 的展示名统一是「其它平台」，带上主机名用户才认得出刚连的是
            # Kimi(api.moonshot.cn) 还是别的平台；保存后的成功提示同理。
            return True, f"连接正常：{_endpoint_label(base_url)}（{model}）已可用。"
        name = config.provider_info(provider)["name"]
        return True, f"连接正常：{name}（{model}）已可用。"
    text = result.get("text") or "连接失败：未知错误，请稍后重试。"
    return False, text + custom_note


def register(app, deps=None):
    """注册系统设置 / 知识库路由。app 为已构造的 Flask 实例。

    deps: _SESSIONS（重置会话要直接删记录）/ _flash_redirect 由 app.py 注入，
          与 context_processor 共用同一份会话存储（禁止反向导入 app 模块）。
    """
    d = unpack_deps(deps, "_SESSIONS", "_flash_redirect")
    _SESSIONS = d._SESSIONS
    _flash_redirect = d._flash_redirect

    @app.route("/reset", methods=["POST"])
    def reset():
        """清空会话，重新开始。"""
        sid = flask_session.get("sid")
        if sid:
            _SESSIONS.pop(sid, None)
            # 缓存按 sid 存：会话没了、缓存还在就是孤儿，长跑进程里会一直涨。
            # TTL 清理（app.py 的 _cleanup_expired）已经这么做，这里保持一致。
            try:
                from services import cache_util

                cache_util.drop_sid(sid)
            except Exception:  # noqa: BLE001 —— 清缓存失败不能挡住"重新开始"
                pass
            try:
                from thinking import forget_session as _forget_task_gen

                _forget_task_gen(sid)
            except Exception:  # noqa: BLE001
                pass
            flask_session.pop("sid", None)
        return redirect(url_for("index"))

    # ---------- api_key 配置（网页兜底） ----------

    def _verify_saved_key() -> tuple[bool, str, str] | None:
        """用刚保存的配置发一次极小请求，返回 (ok, 可读原因)；无法判定时返回 None。

        只发 max_tokens=8 的一次调用，最慢几秒；任何异常都收敛成一句话，
        绝不让"保存 Key"这个动作因为验证失败而失败——Key 已经存进去了。
        """
        try:
            from llm import LLMError, chat

            # 2027-01-02 审核修复：这里以前直接 chat(...) 用全局预算（45s × 3 次），
            # 对端挂起时 POST /api_key 会卡到 ~140 秒。改成和 _probe_connection 一样
            # 的一次短超时（override 只影响这一次调用，不动全局配置）。
            chat(
                "你是一个连通性检测助手。",
                "回复：ok",
                max_tokens=8,
                temperature=0,
                override={
                    "api_key": config.SILICONFLOW_API_KEY,
                    "base_url": config.SILICONFLOW_BASE_URL,
                    "model": config.MODEL_NAME,
                    "provider": config.PROVIDER,
                    "timeout": _PROBE_TIMEOUT_SECONDS,
                    "retries": 1,
                },
            )
            return True, "", ""
        except LLMError as exc:
            return False, str(exc)[:120], str(getattr(exc, "kind", "") or "")
        except Exception:  # noqa: BLE001 —— 验证只是锦上添花，不能影响保存结果
            return None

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
        provider = (request.form.get("provider") or "").strip().lower()
        guessed = not provider   # 首页只给一个输入框时会走到"按 Key 形状猜"这一步
        base_url = (request.form.get("base_url") or "").strip()
        model = (request.form.get("model") or "").strip()
        if not key:
            return _flash_redirect("API Key 不能为空。", "index")
        # 保存前的整份配置快照：验证失败时原样写回去（2027-01-02 评审 P2-1：
        # 以前 401 会 clear_api_key()，把上一份能用的配置和环境变量回落一起毁掉，
        # 提示却写“没有保存”）。
        old_cfg = config._load_local_config()
        # 把「Key 是哪家申请的」和 Key 一起存：只存 Key 的话 resolve_provider
        # 会默认按硅基流动发请求，DeepSeek 官网的 Key 必然 401。
        # 旧的单参数调用保持不变（不传 provider 时不动已有服务商）。
        if not provider:
            # 没有显式选择（新界面只给一个输入框）：按 Key 的形状自动认。
            provider = config.guess_provider_by_key(key)
        if provider == "custom":
            # custom 只有地址/模型齐了才能发出请求；少了任何一个都不该写盘，
            # 否则首页会显示「已配置」，用户点开始后才发现根本连不上。
            if not (base_url and model):
                return _flash_redirect(
                    "填了接口地址和模型名才能用。", "index", setup=1
                )
            saved = config.save_api_key(key, provider, base_url=base_url, model=model)
            if not saved:
                # save_api_key 在写盘前做校验，失败时原配置保持不变。
                return _flash_redirect(
                    "接口地址要以 http:// 或 https:// 开头，模型名也不能为空。",
                    "index",
                    setup=1,
                )
        else:
            saved = config.save_api_key(key, provider) if provider else config.save_api_key(key)
            if not saved:
                # 写盘失败（磁盘满/权限/被占用）：不能说「已保存」——用户会以为
                # 下次还能用（2027-01-02 干净评审 P2-5）。
                return _flash_redirect(
                    "保存失败：本机 config.json 写不进去（检查磁盘空间 / 权限，或文件是否被别的程序占用）。",
                    "index",
                    category="error",
                    setup=1,
                )
        config.reload_api_key()
        # llm._get_client() 会按创建时的 Key 缓存客户端；不重置的话，填错 Key 触发 401
        # 后再改成正确的 Key 仍然是 401，直到重启进程。这里必须无条件重置。
        from llm import reset_client

        reset_client()

        # 保存后立刻用这条 Key 发一次极小请求：填错服务商/余额不足在这里就能看到，
        # 不用等用户点了「开始解析」才报 401。超时上限很短，不拖住页面。
        verdict = _verify_saved_key()
        if verdict is None:
            if provider == "custom":
                return _flash_redirect(
                    f"已保存并启用：{_endpoint_label(base_url)}（{model}）。",
                    "index",
                    category="ok",
                )
            return _flash_redirect("已保存并启用，开始使用。", "index", category="ok")
        ok, message, kind = verdict
        if ok:
            if provider == "custom":
                # 成功提示带上主机名（Kimi 是 api.moonshot.cn）：用户刚选的预设
                # 到底连没连对，一眼能认出来，不用去翻 config.json。
                return _flash_redirect(
                    f"已保存，连接正常：{_endpoint_label(base_url)}（{model}）可以开始使用。",
                    "index",
                    category="ok",
                )
            return _flash_redirect("已保存，连接正常，可以开始使用。", "index", category="ok")
        if kind in ("auth", "no_key"):
            # 服务商明确说这个 Key 无效：不要留在配置里。
            # 留着的话用户会看到"开始"按钮，然后每一步都失败——比当场拒绝更难懂。
            # 但也不能把上一份能用的配置删掉：写回保存前的整份快照。
            restored = config._write_config(old_cfg)
            config.reload_api_key()
            reset_client()
            restore_note = "" if restored else "（本机配置回滚失败，请检查 config.json 是否可写）"
            if provider == "custom":
                return _flash_redirect(
                    f"这个 Key 没通过 {_endpoint_label(base_url)} 的验证，没有保存："
                    f"{_sentence(message)}是不是地址或模型名填错了？{restore_note}",
                    "index",
                    category="error",
                )
            # 没显式选过平台（首页只给一个输入框）：猜错平台是 401 的常见原因，
            # 告诉用户去哪改——否则他们只会以为 Key 坏了。
            pick_hint = (
                ""
                if not guessed
                else "如果是智谱 GLM / Kimi / 通义千问 等其它平台的 Key，"
                "回到首页点「换平台」选对平台再试。"
            )
            return _flash_redirect(
                "这个 Key 没通过验证，没有保存：" + message + pick_hint + restore_note,
                "index",
                category="error",
            )
        # 网络/超时这类不确定的失败：Key 留着，但说清"能不能用还不确定"。
        if provider == "custom":
            # 地址不存在/模型名写错经常表现为 404 或连接异常，和"网络不好"很像；
            # 明确提示先怀疑这两项，用户才知道该改哪里。
            return _flash_redirect(
                "Key 已保存，但这次没能连上："
                + _sentence(message)
                + f"（接口 {_endpoint_label(base_url)}，模型 {model}；"
                "是不是地址或模型名填错了？）",
                "index",
                category="error",
            )
        return _flash_redirect(
            "Key 已保存，但这次没能连上：" + message, "index", category="error"
        )

    @app.route("/api_key/test", methods=["POST"])
    def api_key_test():
        """先测一下：不保存，直接用表单里的 Key/服务商（没填则用当前生效配置）试连。

        治的是「填完不知道对不对」：Key 与服务商选错时，只有真正发一次请求才会
        暴露 401；让用户在保存前就能看到可读原因，而不是保存后点进功能页才失败。
        """
        # 表单值优先，允许「粘贴 Key → 先测 → 再保存」。
        form_key = request.form.get("api_key", "").strip()
        base_url = (request.form.get("base_url") or "").strip()
        model = (request.form.get("model") or "").strip()
        fallback = config.PROVIDER if config.PROVIDER in config.PROVIDER_DEFAULTS else "siliconflow"
        provider = (request.form.get("provider") or "").strip().lower() or fallback
        if provider not in config.PROVIDER_DEFAULTS:
            provider = fallback
        if not form_key:
            # Key 留空却换了平台/地址：绝不能拿"已保存的那把 Key"去连新地址。
            # 那等于把用户的密钥发给另一家服务商——与界面上「Key 不会被依次发给
            # 多家服务商」的承诺直接冲突。只在"测当前这份配置"时才允许回落。
            same_target = (
                provider == config.PROVIDER
                and (not base_url or base_url.rstrip("/") == (config.SILICONFLOW_BASE_URL or "").rstrip("/"))
                and (not model or model == config.MODEL_NAME)
            )
            if not same_target:
                return _flash_redirect(
                    "换平台或换地址时要把 Key 也填上，否则没法测——"
                    "已保存的 Key 不会被发到新地址去试。",
                    "index",
                    category="error",
                    setup=1,
                )
        tested_key = form_key or config.SILICONFLOW_API_KEY
        ok, message = _probe_connection(tested_key, provider, base_url, model)
        # custom 测失败时要让用户回到能改地址/模型的那一屏，否则提示完
        # 「地址填错了」却把表单收起来，用户无处可改。
        extra = {"setup": 1} if provider == "custom" else {}
        return _flash_redirect(
            message, "index", category="ok" if ok else "error", **extra
        )

    @app.route("/api_key/reset", methods=["POST"])
    def api_key_reset():
        """重置 API Key：删除本机 config.json 中保存的 Key，回到首页重新填写。

        解决误填 Key 后没有修改入口的问题：删除后首页会重新显示输入框。
        """
        cleared = config.clear_api_key()
        config.reload_api_key()
        # 与保存路径同理：环境变量里可能仍有 Key（reload 后非空），但内存里的客户端
        # 还拿着旧的；无条件重置才能保证下一次调用用上当前配置。
        from llm import reset_client

        reset_client()
        if not cleared:
            # 写盘失败时文件里明文 Key 仍在，不能报「已重置」让用户以为删掉了。
            return _flash_redirect(
                "没删掉，请手动删除 %USERPROFILE%\\.zhitu_ai\\config.json 后重试。",
                "index",
                category="error",
            )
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
            # 2027-01-02 干净评审 P2-4：修改必须是 POST。以前 GET 也放行，外部页面
            # 一个链接就能改知识库（会改变后续诊断/出题的判断依据）。
            if request.method != "POST":
                return {"ok": False, "error": "知识库的修改操作必须用 POST。"}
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

        # 先把每个库读一遍：读不出来的（JSON 损坏）要在页面上明确警告，
        # 否则页面显示成一个空库，用户一点保存就把原文件覆盖了。
        for meta in kb_admin.lib_meta():
            try:
                kb_admin.list_items(meta.get("key") or meta.get("lib") or "")
            except Exception:  # noqa: BLE001 —— 单个库坏掉不能整页 500
                pass
        # 用户端既能查也能改：条目本身是 AI 的判断依据，用户有权修正它，
        # 但改坏要有出路——页面上的「恢复默认」就是那个出口。
        meta = kb_admin.lib_meta()
        # 只给页面需要的东西：filenames 是内部文件名，用户不需要看到。
        return render_template(
            "kb_admin.html",
            kb={k: v for k, v in meta.items() if k != "filenames"},
            kb_api_base="/kb/api",
            kb_error=kb_admin.last_error(),
        )

    @app.route("/kb/reset", methods=["POST"])
    def _kb_user_reset():
        """用户端「恢复默认」：把所有知识库退回内置版本。"""
        from services import kb_admin

        restored, already, failed = [], [], []
        for key in kb_admin.lib_meta().get("order") or []:
            ok, message = kb_admin.reset_to_default(key)
            if ok and "无需恢复" in message:
                already.append(key)
            elif ok:
                restored.append(key)
            else:
                failed.append(message)

        if failed:
            # 源码运行没有内置副本可退，这是"这个环境不支持"，不是"操作失败"。
            if all("git" in m for m in failed):
                flash("当前是开发版运行：知识库就是仓库里的文件，"
                      "要回到默认版本请用 git 恢复 knowledge_base 下的文件。", "error")
            else:
                flash("恢复失败：%s" % failed[0], "error")
        elif restored:
            flash("已恢复 %d 个知识库为默认版本。" % len(restored), "ok")
        else:
            flash("当前已经是默认版本，没有需要恢复的内容。", "ok")
        return redirect(url_for("_kb_user_page"))

    @app.route("/kb/api/<lib>/<action>", methods=["GET", "POST"])
    def _kb_user_api(lib, action):
        """普通用户知识库接口（list / get / add / update / delete / move / search）。

        用户端允许编辑：条目是 AI 的判断依据，用户有权修正（比如发现某条硬伤
        判得不对）。风险由「恢复默认」兜底，而不是靠不给改。
        """
        try:
            dry = request.args.get("dry") == "1"
            return jsonify(_kb_handle(lib, action, dry=dry))
        except Exception as e:  # noqa: BLE001 —— 管理接口，把异常转成可读 JSON 而非 500
            return jsonify({"ok": False, "error": f"服务端异常：{type(e).__name__}: {e}"})

