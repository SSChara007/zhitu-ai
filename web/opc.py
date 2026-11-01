# -*- coding: utf-8 -*-
"""开发者端控制台（OPC）。

门控在 app.py：只有 config.DEV_MODE 为真时才 import 本模块并 register。
因此这里的路由不存在「关闭时也要判断」的分支——模块没被加载，/__dev 自然 404。

总览页只读：
- services/preflight 的五盏灯（单测 / API Key / 知识库 schema / 缓存 / 磁盘）
- services/runlog 的今日汇总与最近 50 条
- 后续子页入口

试点数据页（第 2 块）：
- 导入/合并他人导出的成绩（services/pilot，本机白名单校验，不上传）
- 汇总展示与只含聚合值的 pilot_summary.json 导出
"""

import json

from flask import flash, redirect, render_template, request, url_for

import config
from services import pilot, preflight, qaudit, runlog
from web.common import download_bytes, unpack_deps


def _import_feedback(result: dict) -> tuple[str, str]:
    """把导入结果压成一条 flash 文案，返回 (category, message)。

    页面要能一眼分清「新增 / 跳过 / 拒绝 / 冲突」四类，否则用户会以为
    “导入成功”就代表文件里所有点都进来了。
    """
    if result.get("duplicated_file"):
        return "ok", "同一文件已导入过：新增 0 条（文件级 SHA-256 去重，未写入任何内容）。"
    if not result.get("ok"):
        reasons = "；".join(
            f"{r.get('reason')}（{r.get('count')} 条）" for r in result.get("rejected") or []
        )
        return "error", "导入失败：" + (reasons or "文件不符合要求。")

    rejected_count = sum(int(r.get("count") or 0) for r in result.get("rejected") or [])
    parts = [f"新增 {result.get('added', 0)} 条"]
    if result.get("duplicated_event"):
        parts.append(f"跳过重复事件 {result['duplicated_event']} 条")
    if rejected_count:
        reasons = "、".join(
            f"{r.get('reason')} ×{r.get('count')}" for r in result.get("rejected") or []
        )
        parts.append(f"拒绝 {rejected_count} 条（{reasons}）")
    if result.get("conflicts"):
        parts.append(f"冲突 {len(result['conflicts'])} 条待人工核对")
    category = "error" if rejected_count or result.get("conflicts") else "ok"
    return category, "导入完成：" + "；".join(parts) + "。"


def register(app, deps=None):
    """注册 /__dev 总览页与试点数据页。deps 仍经 unpack_deps 校验。"""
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

    @app.route("/__dev/quality")
    def dev_quality_home():
        # 汇总现算：账本最多 500 行，聚合一次是微秒级，比维护缓存更不容易漂。
        # 明细按最新在前展示，load() 本身保持「最新在最后」与 runlog 一致。
        return render_template(
            "opc_quality.html",
            title="出题与报告质量",
            aggregate=qaudit.aggregate(),
            recent_questions=list(reversed(qaudit.load(kind="questions", limit=10))),
            recent_evaluate=list(reversed(qaudit.load(kind="evaluate", limit=10))),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/quality/clear", methods=["POST"])
    def dev_quality_clear():
        count = qaudit.clear()
        flash(f"已清空出题/评估质量账本（{count} 条记录）。", "ok")
        return redirect(url_for("dev_quality_home"))

    @app.route("/__dev/pilot")
    def dev_pilot_home():
        # 汇总每次现算：数据量是「几十人 × 几百条」，比维护一份缓存更不容易出错。
        return render_template(
            "opc_pilot.html",
            title="试点数据",
            summary=pilot.summary(),
            sources=pilot.sources(),
            recent=pilot.recent_imports(limit=8),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/pilot/import", methods=["POST"])
    def dev_pilot_import():
        upload = request.files.get("file")
        if upload is None or not (upload.filename or "").strip():
            flash("请选择一个 JSON 文件后再导入。", "error")
            return redirect(url_for("dev_pilot_home"))
        # 一次性读完：services/pilot 自己按 2 MB 上限判断，不依赖浏览器端限制。
        result = pilot.import_payload(upload.read(), upload.filename)
        category, message = _import_feedback(result)
        flash(message, category)
        return redirect(url_for("dev_pilot_home"))

    @app.route("/__dev/pilot/export")
    def dev_pilot_export():
        # export_summary() 只含聚合值（按来源/按天/分位数），没有 event_id、
        # 岗位名或具体时刻；这里不再拼任何额外字段。
        body = json.dumps(
            pilot.export_summary(), ensure_ascii=False, indent=2
        ).encode("utf-8")
        return download_bytes(body, "pilot_summary.json", "application/json")

    @app.route("/__dev/pilot/clear", methods=["POST"])
    def dev_pilot_clear():
        count = pilot.clear_imported()
        flash(
            f"已清空外部试点数据（{count} 条事件与文件台账）。本机分数轨迹未动。",
            "ok",
        )
        return redirect(url_for("dev_pilot_home"))
