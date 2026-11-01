# -*- coding: utf-8 -*-
"""开发者端控制台（OPC）总览页。

门控在 app.py：只有 config.DEV_MODE 为真时才 import 本模块并 register。
因此这里的路由不存在「关闭时也要判断」的分支——模块没被加载，/__dev 自然 404。

总览页只读：
- services/preflight 的五盏灯（单测 / API Key / 知识库 schema / 缓存 / 磁盘）
- services/runlog 的今日汇总与最近 50 条
- 三个后续子页入口（占位）
"""

from flask import render_template

import config
from services import preflight, runlog
from web.common import unpack_deps


def register(app, deps=None):
    """注册 /__dev 总览页。deps 仍经 unpack_deps 校验，与其他 web 模块保持一致。"""
    unpack_deps(deps)

    @app.route("/__dev")
    def dev_opc_home():
        # 账本最多留 MAX_LINES 行；汇总按今天过滤，表格只取最近 50 条。
        rows = runlog.load(limit=runlog.MAX_LINES)
        stats = preflight.summary(rows)
        checks = preflight.gather(rows)
        ledger = runlog.load(limit=50)
        return render_template(
            "opc.html",
            title="开发者端",
            preflight=checks,
            stats=stats,
            ledger=ledger,
            ledger_limit=50,
            dev_mode=config.DEV_MODE,
        )
