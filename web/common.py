# -*- coding: utf-8 -*-
"""Web 路由层共用工具：依赖解包 + SSE / 附件响应构造。

为什么单独成模块：这些工具被 report / interview / resume 等多个流程模块共用，
放进任何一个流程模块都会让另一个模块反向依赖它，形成不必要的耦合。
"""

import json
from types import SimpleNamespace

from flask import Response, stream_with_context

# 2027-01-01：这两个小工具挪到 services/trail_util.py（services/flow_actions 也要用，
# services 不能反向 import web）。这里保留同名 re-export，旧导入路径（web.common.*）不变。
from services.trail_util import job_title_from_jd, safe_append_trail  # noqa: F401,E402


def kb_empty_html() -> str:
    """题库为空提示的可点击版本（同步 flash 与异步思考流共用）。

    普通用户看到磁盘路径没有意义；这里只把「知识库」四个字变成 /kb 链接，
    其余文案仍取自 services.interview.KB_EMPTY_MESSAGE，避免两处漂移。
    """
    from services.interview import KB_EMPTY_MESSAGE

    return KB_EMPTY_MESSAGE.replace(
        "「知识库」页面", '<a href="/kb">「知识库」页面</a>'
    )


def unpack_deps(deps, *required):
    """从 app.py 注入的 deps 中取出指定依赖，返回属性访问的小对象。

    为什么不反向导入 app 模块：`python app.py` 时 app.py 是 __main__，
    路由模块再 import app 会二次执行入口、产生第二份 _SESSIONS，导致会话分裂。
    这里只消费装配阶段传入的对象，并在入口处一次校验缺失项：缺了立刻报清楚
    是哪个依赖，而不是等某个路由被访问时才抛出一个难定位的 KeyError。
    """
    values = deps or {}
    missing = [name for name in required if name not in values]
    if missing:
        raise KeyError(
            "路由模块缺少依赖注入："
            + "、".join(missing)
            + "（应由 app.py 的 _APP_DEPS 提供）"
        )
    return SimpleNamespace(**{name: values[name] for name in required})


def sse(payload: dict) -> str:
    """把一条消息编码成 SSE 的 data 帧。"""
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def stream_response(gen):
    """包装 SSE 生成器：关掉缓冲，保证边生成边下发。"""
    return Response(
        stream_with_context(gen()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",   # 关掉代理/浏览器的预缓冲，否则会攒一坨再吐
            "Connection": "keep-alive",
        },
    )


def download_bytes(b: bytes, filename: str, mimetype: str):
    """构造附件下载响应；文件名保持 ASCII（中文名需 RFC 5987 转义，浏览器兼容性差）。"""
    resp = Response(b, mimetype=mimetype)
    resp.headers["Content-Disposition"] = f"attachment; filename={filename}"
    return resp
