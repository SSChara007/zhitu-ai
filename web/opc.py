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
import threading
import time

from flask import Response, flash, redirect, render_template, request, url_for

import config
from services import kb_admin, pilot, preflight, qaudit, runlog
from services import workplan as workplan_service
from web.common import download_bytes, unpack_deps

# 每日工单缓存：dev 启动时跑一次，之后 /__dev/daily 直接读；点「立即重跑」才刷新。
# 检查器都是只读小文件，跑一次几十毫秒，但没必要每刷新一次页面就重扫仓库。
_DAILY_LOCK = threading.Lock()
_DAILY_RUN: dict | None = None


def warm_daily() -> dict:
    """跑一遍全部检查器并缓存。异常兜底成一张空工单，控制台不能因为工单挂掉。"""
    global _DAILY_RUN
    try:
        run = workplan_service.run_all()
    except Exception as exc:  # noqa: BLE001 —— 工单是控制台的一屏，不是启动前提
        run = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": {},
            "merged": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
    with _DAILY_LOCK:
        _DAILY_RUN = run
    return run


def _current_daily(force: bool = False) -> dict:
    if force:
        return warm_daily()
    with _DAILY_LOCK:
        current = _DAILY_RUN
    return current if current is not None else warm_daily()


def _kb_overview() -> list[dict]:
    """三个库的条目数 + 当前整库校验 + 最近 5 份备份。

    每次现算而不是缓存：知识库刚被 /kb 或恢复操作改过，页面必须立刻反映真实状态。
    单个库读失败只让它自己显示错误，不能把整页打成 500。
    """
    meta = kb_admin.lib_meta()
    rows = []
    for key in meta["order"]:
        spec = kb_admin.LIBS[key]
        try:
            count = len(kb_admin.list_items(key))
        except Exception:  # noqa: BLE001
            count = 0
        try:
            ok, errors = kb_admin.validate_library(key)
        except Exception as exc:  # noqa: BLE001 —— 校验器自身出错也要显示原因
            ok, errors = False, [f"校验失败：{type(exc).__name__}: {exc}"]
        try:
            backups = kb_admin.list_backups(key)[:5]
        except Exception:  # noqa: BLE001
            backups = []
        rows.append(
            {
                "key": key,
                "name": meta["names"].get(key, key),
                "filename": meta["filenames"].get(key, spec["filename"]),
                "count": count,
                "ok": ok,
                "errors": errors,
                "backups": backups,
            }
        )
    return rows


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
        # 动作名（diagnose/match…）是给程序看的，页面要给人看：这里补中文标签。
        for _row in ledger:
            _row["label"] = runlog.action_label(_row.get("action"))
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
            title="出题质量与分数核对",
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

    # ---------- 知识库维护（第 4 块 A） ----------
    @app.route("/__dev/kb")
    def dev_kb_home():
        return render_template(
            "opc_kb.html",
            title="知识库维护",
            libs=_kb_overview(),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/kb/validate", methods=["POST"])
    def dev_kb_validate():
        """三个库全量校验一遍，结果用 flash 带到页面上（GET 也会再显示一次）。"""
        meta = kb_admin.lib_meta()
        lines = []
        all_ok = True
        for key in meta["order"]:
            try:
                ok, errors = kb_admin.validate_library(key)
            except Exception as exc:  # noqa: BLE001
                ok, errors = False, [f"{type(exc).__name__}: {exc}"]
            name = meta["names"].get(key, key)
            if ok:
                lines.append(f"{name}：通过")
            else:
                all_ok = False
                lines.append(
                    f"{name}：{len(errors)} 处问题 — " + "；".join(errors)
                )
        flash(
            ("整库校验通过。\n" if all_ok else "整库校验发现问题（未改动任何文件）。\n")
            + "\n".join(lines),
            "ok" if all_ok else "error",
        )
        return redirect(url_for("dev_kb_home"))

    @app.route("/__dev/kb/restore", methods=["POST"])
    def dev_kb_restore():
        lib = (request.form.get("lib") or "").strip()
        name = (request.form.get("name") or "").strip()
        ok, message = kb_admin.restore(lib, name)
        flash(message, "ok" if ok else "error")
        return redirect(url_for("dev_kb_home"))

    # ---------- 每日工单（第 4 块 B） ----------
    @app.route("/__dev/daily")
    def dev_daily_home():
        return render_template(
            "opc_daily.html",
            title="每日工单",
            run=_current_daily(),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/daily/run", methods=["POST"])
    def dev_daily_run():
        _current_daily(force=True)
        flash("已重新跑完四个检查器，工单已更新。", "ok")
        return redirect(url_for("dev_daily_home"))

    @app.route("/__dev/daily.md")
    def dev_daily_markdown():
        text = workplan_service.render_markdown(_current_daily())
        response = Response(text, mimetype="text/markdown")
        response.headers["Content-Disposition"] = (
            f"attachment; filename=workplan_{time.strftime('%Y%m%d')}.md"
        )
        return response
