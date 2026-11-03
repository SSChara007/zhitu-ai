# -*- coding: utf-8 -*-
"""Web 路由层共用工具：依赖解包 + SSE / 附件响应构造。

为什么单独成模块：这些工具被 report / interview / resume 等多个流程模块共用，
放进任何一个流程模块都会让另一个模块反向依赖它，形成不必要的耦合。
"""

import json
from types import SimpleNamespace

from flask import Response, stream_with_context


_JOB_PREFIXES = ("岗位名称", "岗位", "职位名称", "职位", "应聘岗位", "目标岗位")


def job_title_from_jd(jd, limit: int = 40) -> str:
    """从 JD 取「岗位名」：通常第一行就是，只截前 limit 字。

    分数轨迹只存岗位标识，不存 JD 正文；跳过开头的空行，避免用户粘贴时
    多带一个换行就记成空岗位。JD 首行常写成「岗位：后端开发实习生」，
    那层标签要剥掉——否则复盘页的列表里会出现「岗位·岗位：后端开发实习生」。

    还有两种脏输入要处理：冒号可能是半角（"职位名称: 数据分析师"），
    首行可能是个项目符号（"- " / "• "），这种不算岗位名，跳过继续找。
    """
    for line in str(jd or "").splitlines():
        line = line.strip()
        # 只有符号没有文字的行（"-"、"•"、"*"）不是岗位名
        if not line or not any(ch.isalnum() for ch in line):
            continue
        for prefix in _JOB_PREFIXES:
            if line.startswith(prefix):
                rest = line[len(prefix):].lstrip()
                if rest[:1] in ("：", ":", " -", "-"):
                    rest = rest[1:] if rest[:1] in ("：", ":") else rest[2:]
                line = rest.strip()
                break
        line = line.lstrip("-•*·▪ \t")     # 去掉残留的项目符号
        if line:
            return line[:limit]
    return ""


def kb_empty_html() -> str:
    """题库为空提示的可点击版本（同步 flash 与异步思考流共用）。

    普通用户看到磁盘路径没有意义；这里只把「知识库」四个字变成 /kb 链接，
    其余文案仍取自 services.interview.KB_EMPTY_MESSAGE，避免两处漂移。
    """
    from services.interview import KB_EMPTY_MESSAGE

    return KB_EMPTY_MESSAGE.replace(
        "「知识库」页面", '<a href="/kb">「知识库」页面</a>'
    )


def safe_append_trail(kind: str, score, job_title: str = "", **extra) -> None:
    """成功后追加一个分数点；任何异常都吞掉，绝不影响主流程。

    分数轨迹只是成长曲线的底料。磁盘满/无权限/文件被占用时，用户仍然应该
    正常拿到面试报告或诊断结果——统计失败是次要问题，不能让它变成 500。

    **extra 原样转给 store.trail.append（mode / question_count / cache_hit）。
    旧调用不传这些参数也完全不受影响。
    """
    try:
        from store import trail

        trail.append(kind, score, job_title, **extra)
    except Exception:
        pass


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
