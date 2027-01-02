# -*- coding: utf-8 -*-
"""开发者端控制台（OPC）。

门控在 app.py：只有 config.DEV_MODE 为真时才 import 本模块并 register。
因此这里的路由不存在「关闭时也要判断」的分支——模块没被加载，/__dev 自然 404。

总览页只读：
- services/preflight 的六盏灯（单测 / API Key / 知识库 schema / 缓存 / 磁盘 / 报告目录）
- services/runlog 的今日汇总与最近 50 条
- 后续子页入口

试点数据页（第 2 块）：
- 导入/合并他人导出的成绩（services/pilot，本机白名单校验，不上传）
- 汇总展示与只含聚合值的 pilot_summary.json 导出
"""

import json
import os
import re
import tempfile
import threading
import time

from flask import (
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

import config
import thinking
from services import autorun
from services import intel as intel_service
from services import intel_history
from services import intel_suggest
from services import iteration_log
from services import kb_admin, pilot, preflight, qaudit, runlog
from services import pipeline_run
from services import viz as viz_service
from services import workplan as workplan_service
from store import paths as store_paths
from web.common import download_bytes, unpack_deps

# 每日工单缓存：dev 启动时跑一次，之后 /__dev/daily 直接读；点「只重新自查」才刷新。
# 检查器都是只读小文件，跑一次几十毫秒，但没必要每刷新一次页面就重扫仓库。
_DAILY_LOCK = threading.Lock()
_DAILY_RUN: dict | None = None


def _sync_daily_run(run: dict) -> None:
    """流水线跑完后把刚生成的工单接进日报缓存。

    以前只有启动时 warm_daily() 与「只重新自查」会写 _DAILY_RUN；流水线跑完
    后拓扑图是新的、/__dev/daily 还是旧的。这里通过 pipeline_run 的完成
    回调同步，避免 services 反向 import web。
    """
    global _DAILY_RUN
    with _DAILY_LOCK:
        _DAILY_RUN = run


pipeline_run.add_finished_listener(_sync_daily_run)


def _current_intel() -> dict | None:
    """今天的情报缓存；读失败/没有缓存都返回 None，工单照常生成。"""
    try:
        return intel_service.cached()
    except Exception:  # noqa: BLE001 —— 情报是参考项，不能把工单带崩
        return None


def warm_daily() -> dict:
    """跑一遍全部检查器并缓存。异常兜底成一张空工单，控制台不能因为工单挂掉。"""
    global _DAILY_RUN
    try:
        run = workplan_service.run_all(intel=_current_intel())
    except Exception as exc:  # noqa: BLE001 —— 工单是控制台的一屏，不是启动前提
        run = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": {},
            "merged": [],
            "intel": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    with _DAILY_LOCK:
        _DAILY_RUN = run
    return run


# 完整自检（含单元测试）要跑 8-9 秒，所以只在按钮触发时跑一次并缓存结果；
# 页面平时展示的仍是那四个秒级检查器。缓存不落盘：重启后回到"从未跑过"。
_DEEP_RUN: dict | None = None
_DEEP_LOCK = threading.Lock()


def _current_deep() -> dict | None:
    with _DEEP_LOCK:
        return _DEEP_RUN


def _current_daily(force: bool = False) -> dict:
    """取当前工单；每次顺手换上今天最新的情报。

    检查器结果可以缓存，但情报是启动后由后台线程抓的：如果只在 warm_daily
    那一刻绑定，先打开的页面会一直显示「没有动态」，直到手动重跑。
    """
    if force:
        run = warm_daily()
    else:
        with _DAILY_LOCK:
            run = _DAILY_RUN
        if run is None:
            run = warm_daily()
    # 复制一份再挂 intel，避免页面请求之间互相改同一个缓存 dict。
    run = dict(run)
    run["intel"] = _current_intel()
    # 行业动态带来的建议（模型提的，今天存下的快照）：单独一栏，不进 merged。
    try:
        snapshot = intel_suggest.current()
    except Exception:  # noqa: BLE001 —— 建议读不到不影响工单页
        snapshot = None
    if snapshot:
        run["intel_suggestions"] = snapshot.get("suggestions") or []
        run["intel_suggestions_error"] = snapshot.get("error") or ""
    return run


def _intel_payload() -> tuple[dict | None, bool]:
    """页面数据：优先今天的缓存，没有就拿旧的并标记 stale。"""
    try:
        today = intel_service.cached()
        if today is not None:
            return today, False
        old = intel_service.stale_cache()
        return old, old is not None
    except Exception:  # noqa: BLE001 —— 缓存文件坏了按「还没有数据」处理
        return None, False


def _source_rows(intel_data: dict | None) -> list[dict]:
    """把「当前配置的源」和「上次抓取的状态」拼成表格行。

    缓存里的 source_stats 可能来自旧版本（没有 url），所以先按 url 对、
    再退回按名称对；两边都对不上时显示「还没抓取过」，不假装成功。
    """
    stats = (intel_data or {}).get("source_stats") or []
    by_url = {
        str(stat.get("url") or ""): stat
        for stat in stats
        if isinstance(stat, dict) and stat.get("url")
    }
    by_name = {
        str(stat.get("name") or ""): stat
        for stat in stats
        if isinstance(stat, dict) and stat.get("name")
    }
    rows = []
    for source in intel_service.load_sources():
        url = str(source.get("url") or "")
        name = str(source.get("name") or "")
        rows.append(
            {
                "name": name,
                "url": url,
                "stat": by_url.get(url) or by_name.get(name),
            }
        )
    return rows


def _intel_flash(result: dict) -> str:
    """把 refresh 结果压成一句能分清「成功 / 降级 / 没网 / 全失败」的提示。"""
    items = result.get("items") or []
    mode = result.get("mode") or ""
    if mode == "demo":
        return (
            f"演示模式：已读取快照，共 {len(items)} 条行业动态"
            "（未联网、未调用模型）。"
        )
    if mode == "off":
        return "这次没有联网：" + (result.get("error") or "没有向信息源发请求。")
    if items and mode == "fallback":
        return (
            f"抓到 {len(items)} 条；模型这次没成功"
            f"（{result.get('error') or '原因未知'}），已用规则挑出这些条目，why 留空。"
        )
    if items:
        return f"抓到 {len(items)} 条行业动态（已用模型摘要）。"
    stats = result.get("source_stats") or []
    failed = [s for s in stats if not s.get("ok")]
    if stats and len(failed) == len(stats):
        reasons = "；".join(
            f"{s.get('name')}（{s.get('error') or '失败'}）" for s in failed
        )
        return "所有信息源都没抓到：" + reasons
    return result.get("error") or "这次没有可用的行业动态。"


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


# ---------- 流水线拓扑（/__dev/flow） ----------
# 产品固定的 7 个环节。上传解析不调模型，但「读文件」本身也是一次真实动作：
# 现在由 web/resume.py 与 routes_analyze.py 在解析成功后记一行 upload，
# 所以这个节点也能显示真实次数，不再是一个永远 0 的装饰。
FLOW_NODES = (
    {"key": "upload", "label": "上传简历", "action": "upload", "note": "只在本机读取文件，不调用模型"},
    {"key": "extract", "label": "解析", "action": "extract"},
    {"key": "diagnose", "label": "诊断", "action": "diagnose"},
    {"key": "match", "label": "岗位匹配", "action": "match"},
    {"key": "questions", "label": "出题", "action": "questions"},
    {"key": "evaluate", "label": "面试评估", "action": "evaluate"},
    {"key": "optimize", "label": "简历优化", "action": "optimize"},
)


def _active_flow_nodes() -> list[str]:
    """当前进行中的异步任务对应的链路节点（用蓝色呼吸点亮）。

    产品链路页展示的是今日聚合，本身没有「运行中」；这里借 thinking 里
    status == "running" 的任务当活信号。任务只有一个 action，所以即使一次
    用户流程会先后经过 extract/diagnose，当前也只会点亮正在跑的那一个节点。
    任务表是旁路数据，读失败不能让整页 500。
    """
    try:
        rows = thinking.snapshot_tasks(limit=50)
    except Exception:  # noqa: BLE001
        return []
    running_actions = {
        str(row.get("action") or "")
        for row in rows
        if row.get("status") == "running"
    }
    return [
        spec["key"] for spec in FLOW_NODES if spec["action"] in running_actions
    ]


def _flow_overview() -> dict:
    """把今日 runlog 按 action 聚合到固定节点上。

    口径：
    - 「调用次数」= 今天账本里该动作的行数（含缓存命中行，因为用户确实走了一次）；
    - 「平均耗时」只算真正调模型的行——缓存命中记 0ms，算进去会把平均拉低，
      看起来像模型变快了，实际只是没调；
    - 有成功就是绿；一次成功都没有且有失败是红；没有记录是灰。
    """
    rows = runlog.load(limit=runlog.MAX_LINES)
    if getattr(config, "DEMO_MODE", False):
        # 演示快照是固定的，里面没有 upload（它不是模型动作）；真实上传是本机
        # 刚发生的事实，不合并的话现场传完简历，这个节点仍然显示 0。
        # 只合并 upload，其它真实模型调用继续被快照隔离，演示画面保持可复现。
        rows = rows + [
            row
            for row in runlog.load_live(limit=runlog.MAX_LINES)
            if isinstance(row, dict) and row.get("action") == "upload"
        ]
    today = time.strftime("%Y-%m-%d")
    today_rows = [
        row
        for row in rows
        if isinstance(row, dict) and str(row.get("ts") or "").startswith(today)
    ]

    by_action: dict[str, dict] = {}
    for row in today_rows:
        action = str(row.get("action") or "")
        if not action:
            continue
        bucket = by_action.setdefault(
            action, {"calls": 0, "success": 0, "failed": 0, "durations": []}
        )
        bucket["calls"] += 1
        if row.get("ok"):
            bucket["success"] += 1
        else:
            bucket["failed"] += 1
        if not row.get("cache_hit"):
            try:
                bucket["durations"].append(max(0, int(row.get("duration_ms") or 0)))
            except (TypeError, ValueError):
                bucket["durations"].append(0)

    nodes = []
    total_calls = 0
    for spec in FLOW_NODES:
        action = spec["action"]
        if not action:
            nodes.append(
                {
                    **spec,
                    "action_label": "",
                    "calls": 0,
                    "avg_ms": None,
                    "failed": 0,
                    "level": "idle",
                    "note": spec["note"],
                }
            )
            continue

        bucket = by_action.get(action) or {"calls": 0, "success": 0, "failed": 0, "durations": []}
        calls = bucket["calls"]
        failed = bucket["failed"]
        durations = bucket["durations"]
        avg_ms = round(sum(durations) / len(durations)) if durations else None
        if calls == 0:
            level, note = "idle", "今天还没用到"
        elif bucket["success"]:
            level, note = "ok", ""
        else:
            level, note = "bad", "今天有失败，还没有成功"
        if action == "upload":
            # 上传次数是真的，但这一步仍然不调模型：解释必须留在数字下面，
            # 否则「1 次」会被读成「调用了一次模型」。
            note = spec["note"]
        total_calls += calls
        nodes.append(
            {
                **spec,
                "action_label": runlog.action_label(action),
                "calls": calls,
                "avg_ms": avg_ms,
                "failed": failed,
                "level": level,
                "note": note,
            }
        )

    # 账本里可能混进产品链之外的动作（例如调用方忘了包 runlog.action，
    # 模型层就回退成 "llm"）。这些行不属于任何一个节点，但也绝不能从
    # 页面消失——用户明明跑了流程却看不到任何变化，比看到“未归类”更糟。
    mapped_actions = {spec["action"] for spec in FLOW_NODES if spec["action"]}
    unmapped_actions = sorted(
        action for action in by_action if action not in mapped_actions
    )
    unmapped_calls = sum(by_action[action]["calls"] for action in unmapped_actions)

    return {
        "nodes": nodes,
        "total_calls": total_calls,
        "unmapped": {"calls": unmapped_calls, "actions": unmapped_actions},
        "has_rows": bool(today_rows),
        # 正在跑的异步任务 → 页面要加 is-active（蓝色呼吸）的节点。
        "active": _active_flow_nodes(),
        "today": today,
        # 页面首屏与轮询接口共用同一个时间戳格式；前端只截取 HH:MM:SS。
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


# ---------- 迭代流水线（/__dev/pipeline） ----------
def _time_part(value) -> str:
    """`2026-11-02 10:12:34` → `10:12:34`；拓扑节点一行放不下完整日期。"""
    text = str(value or "")
    return text[11:19] if len(text) >= 19 else (text or "—")


def _pipeline_daily() -> dict | None:
    """只读已 warm 的工单，不在这里现跑检查器。

    和 /__dev/daily 的区别：工单页点开时必须立刻有结果，所以没有就现跑；
    拓扑图要如实显示「今天还没跑过」，现跑会把灰节点变成假绿。
    """
    with _DAILY_LOCK:
        run = _DAILY_RUN
    if not isinstance(run, dict):
        return None
    run = dict(run)
    # 情报是启动后由后台线程抓的，挂上最新一份，避免显示启动那一刻的旧值。
    run["intel"] = _current_intel()
    return run


def _pipeline_collect(intel_data: dict | None) -> dict:
    """① 采集：今天的源数量、总条数、抓取时间，以及失败源个数。"""
    if not intel_data:
        return {
            "number": "①", "label": "采集", "level": "idle",
            "headline": "今天还没抓取过", "lines": [], "note": "点『重新抓取』",
        }
    if str(intel_data.get("mode") or "") == "off":
        return {
            "number": "①", "label": "采集", "level": "idle",
            "headline": "今天还没抓取过", "lines": [], "note": "这次没有联网",
        }

    stats = [
        stat for stat in (intel_data.get("source_stats") or [])
        if isinstance(stat, dict)
    ]
    raw_count = intel_data.get("raw_count")
    if raw_count is None:
        # 老缓存没存 raw_count：用各源已记录的条数兜底，至少不凭空编一个数。
        raw_count = sum(int(stat.get("count") or 0) for stat in stats)

    # 演示模式：静态首屏（没有运行状态时）也必须写「快照数据」。
    # 这里 lines[0] 就是 SVG 节点正文的第一行（detail 位），不能写「抓取于」。
    if str(intel_data.get("mode") or "") == "demo":
        return {
            "number": "①", "label": "采集", "level": "ok",
            "headline": f"共 {raw_count} 条",
            "lines": [f"快照数据（{len(stats)} 个源 · {raw_count} 条）"],
            "note": "演示模式 · 未联网",
        }

    lines = []
    if intel_data.get("fetched_at"):
        lines.append(f"抓取于 {_time_part(intel_data.get('fetched_at'))}")

    if not stats:
        if intel_data.get("items"):
            return {
                "number": "①", "label": "采集", "level": "ok",
                "headline": f"共 {raw_count} 条", "lines": lines, "note": "",
            }
        return {
            "number": "①", "label": "采集", "level": "idle",
            "headline": "今天还没抓取过", "lines": [], "note": "点『重新抓取』",
        }

    failed = [stat for stat in stats if not stat.get("ok")]
    ok_count = len(stats) - len(failed)
    if len(failed) == len(stats):
        return {
            "number": "①", "label": "采集", "level": "bad",
            "headline": f"0 / {len(stats)} 个源成功",
            "lines": lines,
            "note": "所有信息源都没抓到（见行业动态页的具体错误）",
        }
    if failed:
        return {
            "number": "①", "label": "采集", "level": "warn",
            "headline": f"{ok_count} / {len(stats)} 个源成功 · 共 {raw_count} 条",
            "lines": lines,
            "note": f"{len(failed)} 个源失败",
        }
    return {
        "number": "①", "label": "采集", "level": "ok",
        "headline": f"{len(stats)} 个源 · 共 {raw_count} 条",
        "lines": lines, "note": "",
    }


def _pipeline_filter(intel_data: dict | None) -> dict:
    """② 筛选：候选 → 送模型 → 最终，并明确这次用的是模型还是规则。"""
    if not intel_data:
        return {
            "number": "②", "label": "筛选", "level": "idle",
            "headline": "还没有候选条目", "lines": [], "note": "未抓到",
        }
    if str(intel_data.get("mode") or "") == "off":
        return {
            "number": "②", "label": "筛选", "level": "idle",
            "headline": "还没有候选条目", "lines": [], "note": "这次没有联网",
        }

    items = intel_data.get("items") or []
    candidates = intel_data.get("candidate_count")
    sent = intel_data.get("sent_to_model")
    final = len(items)
    if not candidates and not items:
        return {
            "number": "②", "label": "筛选", "level": "idle",
            "headline": "候选 0 条", "lines": [], "note": "没有候选条目，筛选没有跑",
        }
    if candidates is None:
        # 老缓存没有候选计数；不拿最终条数冒充，显示 — 让用户知道要重抓一次。
        headline = f"候选 — → 送模型 — → 最终 {final}"
    else:
        if sent is None:
            sent = min(int(candidates), intel_service.TOP_BEFORE_LLM)
        headline = f"候选 {candidates} → 送模型 {sent} → 最终 {final}"

    if str(intel_data.get("mode") or "") == "demo":
        return {
            "number": "②", "label": "筛选", "level": "ok",
            "headline": headline, "lines": ["模式：快照摘要"],
            "note": "演示模式 · 未调用模型",
        }
    if str(intel_data.get("mode") or "") == "fallback":
        return {
            "number": "②", "label": "筛选", "level": "warn",
            "headline": headline, "lines": ["模式：规则降级"],
            # 条数直接取常量，避免以后调整 SUMMARY_COUNT 后图上的说明说谎。
            "note": f"模型这次没成功，用的是规则挑的前 {intel_service.SUMMARY_COUNT} 条",
        }
    return {
        "number": "②", "label": "筛选", "level": "ok",
        "headline": headline, "lines": ["模式：模型摘要"], "note": "",
    }


def _pipeline_selfcheck(run: dict | None, deep: dict | None) -> dict:
    """③ 自查：5 个检查器的问题总数；跑过完整自检时补上单元测试结果。"""
    today = time.strftime("%Y-%m-%d")
    if not run or not str(run.get("generated_at") or "").startswith(today):
        return {
            "number": "③", "label": "自查", "level": "idle",
            "headline": "今天还没跑过", "lines": [], "note": "检查器都还没跑",
        }
    results = {
        name: result
        for name, result in (run.get("results") or {}).items()
        if isinstance(result, dict)
    }
    if not results:
        return {
            "number": "③", "label": "自查", "level": "idle",
            "headline": "今天还没跑过", "lines": [], "note": "检查器都还没跑",
        }

    # 和流水线节点共用同一个判定函数：页面不能自己再写一套「failed/skipped
    # 都当绿灯」的逻辑，否则拓扑图和工单会给出相反的结论。
    summary = workplan_service.summarize_results(results)
    level = summary["level"]
    # 基础结论只在不绿时单独写；全绿时的「检查器正常」与下面的
    # 「未含单元测试」叠在一起会变成一句话里两个结论。
    base = "" if level == "ok" else summary["detail"]
    note = f"{base} · 未含单元测试" if base else "未含单元测试"

    # 完整自检是按钮触发的内存结果，重启就没了；没跑过时不能把绿勾
    # 说成「测试也过了」。
    if isinstance(deep, dict):
        health = (
            ((deep.get("run") or {}).get("results") or {}).get("repo_health")
            if isinstance(deep.get("run"), dict)
            else None
        )
        if not isinstance(health, dict):
            note = "完整自检没有返回结果"
            level = "bad"
        elif health.get("error"):
            note = "含单元测试 · 出错"
            level = "bad"
        elif str(health.get("skipped") or "").strip():
            # ZT_FAST_HEALTH 等场景下测试没跑：如实写「未跑」，不能因为
            # repo_health 没报错就显示「通过」。
            note = f"{base} · 含单元测试 · 未跑" if base else "含单元测试 · 未跑"
            if level in ("ok", "idle"):
                level = "warn"
        else:
            test_items = [
                item for item in (health.get("items") or [])
                if isinstance(item, dict) and "单元测试" in str(item.get("title") or "")
            ]
            verdict = "没通过" if test_items else "通过"
            note = f"{base} · 含单元测试 · {verdict}" if base else f"含单元测试 · {verdict}"
            if test_items:
                level = "bad"

    return {
        "number": "③", "label": "自查", "level": level,
        "headline": summary["headline"],
        "lines": [], "note": note,
    }


def _pipeline_ticket(run: dict | None) -> dict:
    """④ 工单：行动条数 + 情报条数 + 最后生成时间。"""
    today = time.strftime("%Y-%m-%d")
    if not run or not run.get("generated_at"):
        return {
            "number": "④", "label": "工单", "level": "idle",
            "headline": "还没生成", "lines": [], "note": "",
        }
    if not str(run.get("generated_at") or "").startswith(today):
        return {
            "number": "④", "label": "工单", "level": "idle",
            "headline": "今天还没生成", "lines": [], "note": "",
        }
    if run.get("error"):
        return {
            "number": "④", "label": "工单", "level": "bad",
            "headline": "工单生成失败", "lines": [], "note": str(run.get("error"))[:80],
        }

    intel_data = run.get("intel") if isinstance(run.get("intel"), dict) else {}
    intel_count = len(intel_data.get("items") or [])
    actions = len(run.get("merged") or [])
    return {
        "number": "④", "label": "工单", "level": "ok",
        "headline": f"行动 {actions} 条 + 情报 {intel_count} 条",
        "lines": [f"最后生成 {_time_part(run.get('generated_at'))}"],
        "note": "",
    }


def _level_for_state(state: str) -> str:
    """运行状态 → 旧 level。保留 level 是为了不动 SVG 的旧选择器与测试。"""
    return {
        "done": "ok",
        "running": "warn",
        "failed": "bad",
        "idle": "idle",
    }.get(state, "idle")


def _pipeline_overview_from_run(status: dict) -> dict:
    """运行中/刚跑完时，节点文案直接取状态机的阶段快照。

    这里不重新读缓存：正在采集时读到的会是上一轮的数据，和「运行中」矛盾。
    每个阶段自己带 headline/detail，页面只用替换文本。
    """
    stages = status.get("stages") if isinstance(status.get("stages"), dict) else {}
    nodes = {}
    for key in pipeline_run.STAGES:
        stage = stages.get(key) if isinstance(stages.get(key), dict) else {}
        state = str(stage.get("state") or "idle")
        nodes[key] = {
            "number": pipeline_run.STAGE_NUMBERS[key],
            "label": pipeline_run.STAGE_LABELS[key],
            "level": _level_for_state(state),
            "state": state,
            "headline": str(
                stage.get("headline") or pipeline_run.IDLE_HEADLINES[key]
            ),
            "detail": str(stage.get("detail") or ""),
            "elapsed_s": stage.get("elapsed_s"),
        }
    return {
        "today": time.strftime("%Y-%m-%d"),
        "nodes": nodes,
        "status": status,
    }


def _pipeline_overview(status: dict | None = None) -> dict:
    """拓扑节点。

    - 有 run_id：用状态机的实时快照（运行中/刚完成）；
    - 没有运行记录：沿用旧逻辑，用今天缓存/工单/自查结果显示上次完成的状态。
      这样无 JS 首屏仍然有真实数据，而不是一排空白灰节点。
    """
    if isinstance(status, dict) and status.get("run_id"):
        return _pipeline_overview_from_run(status)

    intel_data = _current_intel()
    run = _pipeline_daily()
    nodes = {
        "collect": _pipeline_collect(intel_data),
        "filter": _pipeline_filter(intel_data),
        "selfcheck": _pipeline_selfcheck(run, _current_deep()),
        "ticket": _pipeline_ticket(run),
    }
    # 这条分支 = 本次进程还没有流水线运行记录（页面据此传 status=None）。
    # 那就必须是"还没跑"：以前这里用缓存数据拼出四个绿灯，页面顶部却写着
    # "今天还没跑过"，自相矛盾；而且演示第一拍是"点一下看它从灰变绿"，
    # 首屏先绿了这一拍就演不成了。
    #
    # 注意不能用"工单的 generated_at 是不是今天"来判断：演示快照会把日期
    # 改写成今天，一判就是"跑过"。
    # 两种场景要的东西不一样，不能一刀切：
    # - 演示模式：首屏必须是灰的。演示第一拍就是"点一下看它从灰变绿"，
    #   一进来就全绿，这一拍就没了。
    # - 日常开发：没有 JS 时也要看得到上次的真实结果（这是原本的设计），
    #   所以保留缓存里的颜色，只加一句"这是缓存"，别让人误当成今天跑过。
    demo = bool(getattr(config, "DEMO_MODE", False))
    for node in nodes.values():
        note = (node.get("note") or "").strip()
        hint = "今天还没跑 · 下面是缓存里的结果" if demo else "今天还没跑 · 以上是缓存结果"
        if demo:
            node["level"] = "idle"
        node["note"] = f"{note} · {hint}" if note else hint
    return {"today": time.strftime("%Y-%m-%d"), "nodes": nodes, "ran_today": False}


# ---------- 任务看板（/__dev/tasks） ----------
def _repo_root():
    """仓库根：供任务单里写清楚"在哪改"。找不到就退回当前目录。"""
    from pathlib import Path

    here = Path(__file__).resolve()
    for parent in [here] + list(here.parents):
        if (parent / "app.py").exists():
            return parent
    return Path.cwd()


def _queued_not_in_run(run: dict) -> list[dict]:
    """已经排进工单、但当前这份工单里还没有的反馈条目。

    判定方式：工单条目在 files 列里写了来源编号（"用户反馈 B-xxx"），
    拿已排队的编号去列表里找，找不到就是"排队了但还没重新生成"。
    """
    try:
        from store import feedback

        # 该进工单的有两类：自动的（已判阻塞的 bug）和手动的（排队）。
        # 只比排队的话，一条刚被判为阻塞的 bug 被重新分类后不会提示——
        # 这类"过期"同样会让人以为工单坏了。
        merged: dict[str, dict] = {}
        for row in feedback.blocking_bugs():
            merged[row["id"]] = row
        for row in feedback.queued_items():
            merged[row["id"]] = row
        queued = list(merged.values())
    except Exception:  # noqa: BLE001 —— 页面不能因为读不到反馈而挂
        return []

    texts = []
    for item in (run or {}).get("merged") or []:
        files = item.get("files")
        if isinstance(files, list):
            texts.append(" ".join(str(x) for x in files))
        elif files:
            texts.append(str(files))
        texts.append(str(item.get("title") or ""))
        texts.append(str(item.get("detail") or ""))
    blob = " ".join(texts)

    return [row for row in queued if row.get("id") and row["id"] not in blob]


def _task_rows(limit: int = 20) -> list[dict]:
    """读 thinking 的任务快照，补上给人看的动作名与状态文案。"""
    rows = thinking.snapshot_tasks(limit=limit)
    for row in rows:
        row["label"] = runlog.action_label(row.get("action")) if row.get("action") else "未知任务"
        message = str(row.get("message") or "")
        status = row.get("status")
        if status == "done":
            row["status_label"], row["status_class"] = "成功", "green"
        elif status == "error":
            # 看门狗超时也记 error；用 message 区分「失败」和「超时」，
            # 不新增状态值，避免破坏现有 /api/analyze 轮询契约。
            if "超时" in message:
                row["status_label"], row["status_class"] = "超时", "amber"
            else:
                row["status_label"], row["status_class"] = "失败", "red"
        else:
            row["status_label"], row["status_class"] = "进行中", "blue"
        row["message"] = message
        created = row.get("created_at") or 0
        row["created_at_text"] = (
            time.strftime("%H:%M:%S", time.localtime(created)) if created else "—"
        )
    return rows


# ---------- 报告与工单（/__dev/reports） ----------
REPORTS_DIR_ENV = store_paths.REPORTS_DIR_ENV

# 旧流水线留下的两种文件名都算历史产物：opc_report（日报）与 opc_workplan（旧工单）。
# 只认这两个前缀，避免把 opc_reports/ 里以后可能出现的无关文件也列出来。
_LEGACY_PREFIXES = ("opc_report_", "opc_workplan_")


def _reports_write_dir() -> str:
    """写目录：一律写可写数据目录（首次自动创建）。

    为什么不写打包目录：onefile 的 resource_path() 指向临时解包目录，
    进程退出即清空；工单写进去重启就没了。打包进 exe 的 opc_reports/ 里
    只有随程序发布的历史报告，永远只读。
    """
    return store_paths.reports_dir()


def _report_dirs() -> list[str]:
    """读目录，按优先级排列：可写目录在前，打包目录在后。

    同名文件以可写目录为准（新工单覆盖打包里的旧版本）；两个目录都不存在
    时由调用方按空处理，不在读路径上创建目录。
    """
    override = os.environ.get(REPORTS_DIR_ENV)
    if override:
        # 显式覆盖（测试/演示）只认这一个目录，避免临时目录里的空列表
        # 混进项目里真实的历史报告，让测试结果变得不可预测。
        return [override]

    dirs = [
        store_paths.reports_dir(create=False),
        config.resource_path("opc_reports"),
    ]
    seen: set[str] = set()
    unique = []
    for directory in dirs:
        key = os.path.normcase(os.path.abspath(directory))
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


def _report_kind(name: str) -> str:
    """daily / legacy / 空串（不展示）。"""
    if not isinstance(name, str) or not name.endswith(".md"):
        return ""
    # demo_workplan_* 也是每日工单：演示模式真的写文件，只是用前缀和真实工单隔离。
    if name.startswith("demo_workplan_") or name.startswith("workplan_"):
        return "daily"
    # 反馈评估报告：和工单同目录、不同前缀，报告页按前缀分区。
    if name.startswith("suggestions_"):
        return "suggestion"
    if name.startswith(_LEGACY_PREFIXES):
        return "legacy"
    return ""


def _report_date(name: str, mtime: float) -> str:
    """优先用文件名里的 YYYYMMDD（可读、与文件名一致），没有就退回文件时间。"""
    match = re.search(r"(\d{8})", name)
    if match:
        raw = match.group(1)
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return time.strftime("%Y-%m-%d", time.localtime(mtime))


def _list_reports() -> dict:
    """列出可写目录 + 打包目录里的工单与旧报告，组内按日期倒序。

    读不到目录按空处理。同名文件只取先出现的那个：_report_dirs() 已经把
    可写目录排在前面，所以新生成的工单永远显示可写目录里的版本。
    """
    dirs = _report_dirs()
    rows = []
    seen_names: set[str] = set()
    for directory in dirs:
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in names:
            if name in seen_names:
                continue
            kind = _report_kind(name)
            if not kind:
                continue
            path = os.path.join(directory, name)
            try:
                if not os.path.isfile(path):
                    continue
                stat = os.stat(path)
            except OSError:
                continue
            seen_names.add(name)
            rows.append(
                {
                    "name": name,
                    "kind": kind,
                    # 演示工单和真实工单会同时出现在列表里，模板用这个标记加「演示」徽标，
                    # 避免观众把 demo_ 文件当成正式产物。
                    "demo": name.startswith("demo_workplan_"),
                    "date": _report_date(name, stat.st_mtime),
                    "size": stat.st_size,
                    "mtime": time.strftime(
                        "%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)
                    ),
                }
            )
    rows.sort(key=lambda row: (row["date"], row["name"]), reverse=True)
    today = time.strftime("%Y-%m-%d")
    daily = [row for row in rows if row["kind"] == "daily"]
    return {
        "daily": daily,
        # 仓库自带历史工单，全新机器上这个页面不会是空的。模板要能说清
        # "今天还没有新工单"，否则观众看到一排 10 月的文件会以为今天跑过。
        "today": today,
        "has_today": any(row["date"] == today for row in daily),
        "latest": daily[0]["date"] if daily else "",
        "legacy": [row for row in rows if row["kind"] == "legacy"],
        "suggestion": [row for row in rows if row["kind"] == "suggestion"],
        # dir 保留给旧模板/调用方；dirs 是完整读取顺序（可写在前、打包在后）。
        "dir": dirs[0] if dirs else "",
        "dirs": dirs,
    }


def _safe_report_name(name) -> bool:
    """只接受 opc_reports/ 内的纯文件名，挡住 ../config.json、..\\config.json 等穿越。

    这是第一道闸；路由层还会再用 abspath + dirname 做一次边界检查，
    以后有人放宽字符规则也不至于直接读到目录外。
    """
    if not isinstance(name, str):
        return False
    if not name or name != name.strip():
        return False
    if name in (".", "..") or ".." in name:
        return False
    if "/" in name or "\\" in name:
        return False
    if os.path.isabs(name) or ":" in name:
        return False
    return bool(_report_kind(name))


def _report_path(name: str) -> str | None:
    """按读目录优先级找文件；同名以可写目录为准。找不到返回 None。"""
    for directory in _report_dirs():
        directory = os.path.abspath(directory)
        path = os.path.abspath(os.path.join(directory, name))
        # 即使 _safe_report_name 已经挡过一次，这里仍按解析后的目录边界复核：
        # 未来放宽字符规则时，第二道闸还在。
        if os.path.dirname(path) != directory:
            continue
        if os.path.isfile(path):
            return path
    return None


def _save_daily_report(run: dict) -> str:
    """把当前工单写进 opc_reports/workplan_YYYYMMDD.md，返回文件名。

    先写临时文件再 replace：报告浏览页随时可能读这个文件，
    半截 Markdown 比「今天还没有」更难排查。临时文件名用 tempfile 生成，
    保证和流水线并发写同一天工单时不会互相踩同一个 `.tmp`。
    """
    directory = _reports_write_dir()
    os.makedirs(directory, exist_ok=True)
    # 和流水线工单同一口径：演示模式加 demo_ 前缀，不覆盖真实工单。
    prefix = "demo_" if getattr(config, "DEMO_MODE", False) else ""
    name = f"{prefix}workplan_{time.strftime('%Y%m%d')}.md"
    path = os.path.join(directory, name)
    payload = dict(run)
    # 点击「只重新自查」也是一次独立的生成：没有流水线 run_id 时用时间戳
    # 造一个可追溯的标识，文件头至少能分清是哪一次覆盖的。
    payload.setdefault(
        "run_id", f"daily-{time.strftime('%Y%m%d-%H%M%S')}"
    )
    fd, temp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(workplan_service.render_markdown(payload))
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise
    try:
        # 自迭代记录：每天一条，7 天后看「待办有没有变少」。写失败不能把
        # 已经落盘的工单说成失败，但也不能悄悄吞掉——把实话说给页面。
        iteration_log.record(payload, source="daily")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"工单已保存为 {name}，但自迭代记录没写进去：{type(exc).__name__}: {exc}"
        ) from exc
    return name


# ---------- 知识库预演（/__dev/kb/dryrun） ----------
# 页面上的 tab 名与 kb_admin 内部 key 不一样：UI 说“JD 关键词”，模块里叫 jd。
# 对外 URL 用 pitfalls / keywords / questions，三个都接受内部名，方便手敲。
DRYRUN_TABS = (
    {"value": "pitfalls", "kb": "pitfalls", "name": "简历硬伤"},
    {"value": "keywords", "kb": "jd", "name": "JD 关键词"},
    {"value": "questions", "kb": "questions", "name": "高频面试题"},
)


def _resolve_dryrun_lib(value) -> dict | None:
    text = str(value or "").strip()
    for tab in DRYRUN_TABS:
        if text in (tab["value"], tab["kb"]):
            return tab
    return None


def _kb_diff(kb_key: str, old: dict, new: dict) -> dict:
    """按 id 比对新旧两份库内容，返回新增/修改/删除的 id 与条数。

    为什么按 id 而不是按位置：知识库条目会上下移动，按位置会把「移动」
    误报成「修改了一整段」；id 是条目身份，移动不算改动。
    """
    spec = kb_admin.LIBS[kb_key]
    data_key = spec["data_key"]

    def index(data):
        items = data.get(data_key) if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {}
        return {
            str(item.get("id")): item
            for item in items
            if isinstance(item, dict) and item.get("id") is not None
        }

    old_by_id = index(old)
    new_by_id = index(new)
    added = [key for key in new_by_id if key not in old_by_id]
    deleted = [key for key in old_by_id if key not in new_by_id]
    modified = [
        key
        for key in new_by_id
        if key in old_by_id and new_by_id[key] != old_by_id[key]
    ]
    return {
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "added_count": len(added),
        "modified_count": len(modified),
        "deleted_count": len(deleted),
    }


def _dryrun_check(kb_key: str, text: str, current: dict) -> dict:
    """校验表单里的整份 JSON；返回 {valid, errors, diff}。绝不写盘。"""
    try:
        data = json.loads(text or "")
    except json.JSONDecodeError as exc:
        return {
            "valid": False,
            "errors": [
                f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}"
            ],
            "diff": None,
        }
    except Exception as exc:  # noqa: BLE001 —— 表单输入千奇百怪，不能把页面打成 500
        return {
            "valid": False,
            "errors": [f"JSON 解析失败：{type(exc).__name__}: {exc}"],
            "diff": None,
        }

    ok, errors = kb_admin.validate_content(kb_key, data)
    if not ok:
        return {"valid": False, "errors": errors, "diff": None}
    return {"valid": True, "errors": [], "diff": _kb_diff(kb_key, current, data)}


def _current_kb_items(kb_key: str, current: dict) -> list[dict]:
    """把当前库的条目整理成「id + 标题」，供页面做条目一览。

    原来这里返回的是每条 JSON 的原文，页面上会和上面的 <pre> 完全重复一遍，
    长条目还会把整页撑高；只看 id 和标题就够判断"要改的是哪一条"。
    """
    spec = kb_admin.LIBS[kb_key]
    items = current.get(spec["data_key"]) if isinstance(current, dict) else None
    if not isinstance(items, list):
        return []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append({
            "id": str(item.get("id") or "—"),
            "title": str(item.get("title") or item.get("q") or item.get("keyword") or "—")[:80],
        })
    return rows


def _entry_facts(rows: list[dict], stats: dict) -> dict:
    """入口卡要显示的实时数字。取不到就留空，绝不给假数。"""
    facts: dict[str, str] = {}
    today = time.strftime("%Y-%m-%d")

    # 流水线：本进程跑过没有、上次什么时候
    try:
        st = pipeline_run.status()
        if st.get("running"):
            facts["pipeline"] = "正在跑…"
        elif st.get("finished_at"):
            facts["pipeline"] = f"上次 {str(st['finished_at'])[11:16]}"
        else:
            facts["pipeline"] = "今天还没跑"
    except Exception:  # noqa: BLE001
        pass

    # 行业动态：几条
    try:
        intel = _current_intel()
        items = (intel or {}).get("items") or []
        facts["intel"] = f"{len(items)} 条" if items else "还没有抓取"
    except Exception:  # noqa: BLE001
        pass

    # 任务看板：进行中几个
    try:
        tasks = _task_rows(limit=50)
        running = sum(1 for x in tasks if x.get("running"))
        facts["tasks"] = f"进行中 {running} 个" if running else "现在没有任务"
    except Exception:  # noqa: BLE001
        pass

    # 工单：今天几条
    try:
        run = _pipeline_daily()
        if run and isinstance(run.get("merged"), list):
            n = len(run["merged"])
            facts["daily"] = f"今天 {n} 条" if n else "今天 0 条"
            when = str(run.get("generated_at") or "")[11:16]
            if when:
                facts["daily"] = f"{facts['daily']} · {when}"
    except Exception:  # noqa: BLE001
        pass

    # 报告：今天几份 / 共几份
    try:
        listing = _list_reports()
        daily = listing.get("daily") or []
        today_n = sum(1 for r in daily if r.get("date") == today)
        facts["reports"] = (
            f"今天 {today_n} 份" if today_n else f"共 {len(daily)} 份（今天还没生成）"
        )
    except Exception:  # noqa: BLE001
        pass

    # 产品链路：今天一共走了几步（有调用记录的节点数）
    try:
        overview = _flow_overview()
        steps = overview.get("steps") or overview.get("nodes") or []
        if isinstance(steps, list):
            active = sum(
                1 for s in steps
                if isinstance(s, dict) and int(s.get("calls") or 0) > 0
            )
            facts["flow"] = f"今天走过 {active}/{len(steps)} 步" if active else "今天还没人用"
    except Exception:  # noqa: BLE001
        pass

    # 知识库：三个库一共多少条
    try:
        from services import kb_admin

        total = 0
        for key in kb_admin.LIBS:
            try:
                total += len(kb_admin.list_items(key))
            except Exception:  # noqa: BLE001
                continue
        if total:
            facts["kb"] = f"共 {total} 条"
    except Exception:  # noqa: BLE001
        pass

    # 出题质量：最近出题次数
    try:
        from services import qaudit

        agg = qaudit.aggregate()
        runs = agg.get("recent_runs") or 0
        facts["quality"] = f"最近 {runs} 次出题" if runs else "还没有出题记录"
    except Exception:  # noqa: BLE001
        pass

    # 试点：几个人在用
    try:
        from services import pilot

        summary = pilot.summary()
        sources = (summary.get("sources") or {}).get("total") or 0
        events = (summary.get("events") or {}).get("total") or 0
        facts["pilot"] = f"{sources} 个来源 · {events} 条事件" if events else "还没有数据"
    except Exception:  # noqa: BLE001
        pass

    return facts

def _feedback_unread_safe() -> int:
    """未读数：读不出来就当 0（红点不能把页面打挂）。"""
    try:
        from services import feedback_unread

        return feedback_unread.unread_count()
    except Exception:  # noqa: BLE001
        return 0


def register(app, deps=None):
    """注册 /__dev 总览页与试点数据页。deps 仍经 unpack_deps 校验。"""
    unpack_deps(deps)

    @app.context_processor
    def _inject_feedback_unread():
        """控制台所有页面都能拿到未读数——红点画在公共导航里。"""
        return {"feedback_unread": _feedback_unread_safe()}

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
        # 入口卡的小标签：以前十张都写"已可用"，等于没写。
        # 这里给每个入口一个真实的数字，取不到的留空（模板会隐藏那一行）。
        entries = _entry_facts(rows, stats)
        # 演示模式首屏要回答"今天查出几条"：直接读最近一次工单的问题数。
        # 读不到就给 None，模板显示破折号，不编数字。
        preflight_issues = None
        # 反馈池里没分析过的条目要能被看见：它不进工单（工单只收已判阻塞的），
        # 但"有 3 条反馈等着分析"是每天该做的事。
        feedback_pending = 0
        feedback_blocking = 0
        try:
            from store import feedback as feedback_store

            feedback_pending = len(feedback_store.pending_analysis())
        except Exception:  # noqa: BLE001
            feedback_pending = 0
        try:
            run = _pipeline_daily()
            if run and isinstance(run.get("merged"), list):
                # 工单里现在混了两类东西：系统自查出来的 + 用户报的阻塞问题。
                # 首屏只写一个总数会让观众以为"这些全是它自己查出来的"，
                # 所以分开数，页面上分开说。
                merged = run["merged"]
                from_user = [x for x in merged if "用户报的阻塞问题" in (x.get("title") or "")]
                preflight_issues = len(merged) - len(from_user)
                feedback_blocking = len(from_user)
        except Exception:  # noqa: BLE001 —— 首屏数字取不到不能把总览打挂
            preflight_issues = None
        # 活数据图表（2027-01-03）：今日模型调用耗时桶。只数今天、没走缓存的调用；
        # 读不到就全 0，模板显示空态——图表不编数字。
        latency = {"buckets": [0, 0, 0, 0], "total": 0}
        try:
            today_rows = preflight._today_rows(rows)
            call_rows = [r for r in today_rows if not r.get("cache_hit")]
            for r in call_rows:
                ms = max(0, int(r.get("duration_ms") or 0))
                if ms < 2000:
                    latency["buckets"][0] += 1
                elif ms < 5000:
                    latency["buckets"][1] += 1
                elif ms < 10000:
                    latency["buckets"][2] += 1
                else:
                    latency["buckets"][3] += 1
            latency["total"] = len(call_rows)
        except Exception:  # noqa: BLE001 —— 图表只是锦上添花，统计失败不能把总览打挂
            latency = {"buckets": [0, 0, 0, 0], "total": 0}
        return render_template(
            "opc.html",
            title="开发者端",
            latency=latency,
            preflight=checks,
            stats=stats,
            ledger=ledger,
            ledger_limit=50,
            preflight_issues=preflight_issues,
            feedback_pending=feedback_pending,
            feedback_blocking=feedback_blocking,
            entries=entries,
            autorun=autorun.status(),
            dev_mode=config.DEV_MODE,
        )

    def _demo_facts() -> dict:
        """演示脚本要念的数字：现算，算不出来就给 None 让模板换说法。

        - 测试文件/用例数：读 tests/unit（打包时已随 spec 带上）；
        - 提交数：只有源码运行、且机器上有 git 才算得到，算不到返回 None，
          模板会提示"现场用 git rev-list 取"，而不是编一个数字。
        """
        import subprocess

        from services import preflight

        facts = {"files": None, "cases": None, "commits": None}
        try:
            tests_dir = os.path.join(config.resource_path("."), "tests", "unit")
            files = preflight.list_test_files(tests_dir)
            if files:
                facts["files"] = len(files)
                facts["cases"] = preflight.count_test_cases(files, tests_dir) or None
        except Exception:  # noqa: BLE001 —— 数字是锦上添花，统计失败不能让页面挂
            pass
        try:
            out = subprocess.run(  # noqa: S603 —— 固定命令、无用户输入
                ["git", "rev-list", "--count", "HEAD"],
                cwd=config.resource_path("."),
                capture_output=True, text=True, timeout=3,
            )
            if out.returncode == 0 and out.stdout.strip().isdigit():
                facts["commits"] = int(out.stdout.strip())
        except Exception:  # noqa: BLE001 —— 打包后没有 git，属正常情况
            pass
        return facts

    @app.route("/__dev/precheck")
    def dev_precheck():
        """开演自检：上场前 30 秒过一遍，红了就别上台。

        ?verify=0 跳过真实模型调用（只想看配置时用），默认会发一次 8 token 请求——
        "Key 配了"和"Key 能用"是两件事，现场卡住的是后者。
        """
        from services import demo_check

        verify = request.args.get("verify") != "0"
        result = demo_check.run_all(verify_key=verify)
        return render_template(
            "opc_precheck.html",
            title="开演自检",
            dev_mode=config.DEV_MODE,
            result=result,
            verified=verify,
        )

    @app.route("/__dev/demo")
    def dev_demo_script():
        """演示脚本：四步时间线，内容写死在模板里。

        只在 --demo 下存在。正常 --dev 实例里返回 404，避免把「照着念的台词」
        混进日常开发控制台；/__dev 首页的入口卡也只在演示模式出现。
        """
        if not getattr(config, "DEMO_MODE", False):
            abort(404)
        return render_template(
            "opc_demo.html",
            title="演示脚本",
            dev_mode=config.DEV_MODE,
            # 脚本里要念的数字现算：写死的数字一定会过期（这份台词上就写着
            # "48 个文件 / 585 条"，而当时实际是 60 个 / 663 条）。
            facts=_demo_facts(),
        )

    # 出题质量页：当前不暴露入口（导航与总览卡片都已移除），但功能保留——
    # 直接访问 /__dev/quality 仍然可用，/__dev/quality/clear 也还在。
    # 不删的原因：题目质量是后续方向，现在只是不想在演示里多一个页签。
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

    @app.route("/__dev/kb/reset", methods=["POST"])
    def dev_kb_reset():
        """把知识库恢复成内置版本（删掉本机改动的那份）。

        只在打包环境真的有意义：源码运行时写的就是仓库文件，没有内置副本可退回，
        reset_to_default 会给出诚实的指引而不是假装成功。
        """
        from services import kb_admin

        done, skipped, failed = [], [], []
        for key in kb_admin.lib_meta().get("order") or []:
            ok, message = kb_admin.reset_to_default(key)
            if ok and "无需恢复" in message:
                skipped.append(key)
            elif ok:
                done.append(key)
            else:
                failed.append("%s: %s" % (key, message))

        if failed:
            flash("恢复失败：" + "；".join(failed[:2]), "error")
        elif done:
            flash("已恢复 %d 个库为内置版本%s。" % (
                len(done), "（%d 个本来就是内置版）" % len(skipped) if skipped else ""), "ok")
        else:
            flash("没有需要恢复的：当前都是内置版本。", "ok")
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
        run = _current_daily()
        # 排队不会自动重算工单：那份是上一次跑出来的。这里算出"已排入但这份单子里
        # 还没有"的条目，页面上明说，并给一个重新生成的按钮——否则人会以为点了没生效。
        pending_queue = _queued_not_in_run(run)
        return render_template(
            "opc_daily.html",
            title="每日工单",
            run=run,
            intel=run.get("intel"),
            deep=_current_deep(),
            pending_queue=pending_queue,
            iterations=iteration_log.summary(),
            suggestions=intel_suggest.current(),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/daily/deep", methods=["POST"])
    def dev_daily_deep():
        """完整自检：额外跑单元测试/版本/密钥/产物/TODO/工作区。

        单独一个按钮而不是并进每次刷新，是因为其中"跑测试"要 30 秒左右；
        但如果不提供入口，页面上的四个绿勾会被误读成"测试也过了"。
        """
        global _DEEP_RUN
        started = time.time()
        try:
            run = workplan_service.run_all(include_health=True)
        except Exception as exc:  # noqa: BLE001 —— 自检失败要报出来，不能静默
            flash(f"完整自检失败：{type(exc).__name__}: {exc}", "error")
            return redirect(url_for("dev_daily_home"))
        elapsed = round(time.time() - started, 1)
        with _DEEP_LOCK:
            _DEEP_RUN = {
                "run": run,
                "elapsed_s": elapsed,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        health = (run.get("results") or {}).get("repo_health") or {}
        problems = len(health.get("items") or [])
        skipped = str(health.get("skipped") or "").strip()
        if health.get("error"):
            flash(f"完整自检跑完了，但仓库健康检查出错：{health['error']}", "error")
        elif problems:
            flash(f"完整自检完成（{elapsed} 秒）：仓库健康发现 {problems} 个问题。", "error")
        elif skipped:
            # 有一项没跑就不能说「全部正常」——这正是审计要的「未判定」。
            flash(f"完整自检完成（{elapsed} 秒），但不是全部判定：{skipped}。", "error")
        else:
            flash(f"完整自检完成（{elapsed} 秒）：测试、版本、密钥、产物、TODO、工作区全部正常。", "ok")
        return redirect(url_for("dev_daily_home"))

    @app.route("/__dev/daily/agent", methods=["POST"])
    def dev_daily_agent():
        """把当前工单转成一份交给 AI 的任务书，落在报告目录里。

        不自动改代码：写任务书是"交接"，动仓库是"施工"，两件事不该由一个按钮同时做。
        """
        from services import agent_task

        run = _current_daily()
        path = agent_task.write(run, root=str(_repo_root()))
        if not path:
            flash("这次工单没有条目，先跑一次自检再生成任务单。", "error")
        else:
            flash("任务单已生成：%s（在报告页可以打开原文）" % os.path.basename(path), "ok")
        return redirect(url_for("dev_daily_home"))

    @app.route("/__dev/daily/run", methods=["POST"])
    def dev_daily_run():
        run = _current_daily(force=True)
        # 顺手落一份 Markdown 到 opc_reports/：报告浏览页读的就是这个目录。
        # 以前「立即重跑」只更新内存，空状态却让人来这里点一下——点了也不会
        # 多出文件，属于「看起来有用、实际没用」。写失败不影响页面上的工单。
        try:
            name = _save_daily_report(run)
            flash(f"已重新自查（5 个检查器，不抓情报不调模型），工单已更新并保存为 {name}。", "ok")
        except Exception as exc:  # noqa: BLE001 —— 保存是附加动作，不能把工单页打挂
            flash(
                "已重新自查（5 个检查器），工单已更新；但保存失败："
                f"{type(exc).__name__}: {exc}",
                "error",
            )
        return redirect(url_for("dev_daily_home"))

    @app.route("/__dev/daily/suggest/accept", methods=["POST"])
    def dev_daily_suggest_accept():
        """把一条「行业动态建议」写进反馈池并排队——重跑工单后才会出现在要动手的事。"""
        from store import feedback

        try:
            index = int(request.form.get("index") or "-1")
        except (TypeError, ValueError):
            index = -1
        row = intel_suggest.accept(index)
        if not row:
            flash("这条建议已经不在今天的待确认列表里了，刷新一下再看。", "error")
            return redirect(url_for("dev_daily_home"))
        detail = str(row.get("why") or "")
        if row.get("files"):
            detail += "\n建议改：" + "、".join(str(f) for f in row["files"])
        if row.get("verify"):
            detail += "\n怎么验证：" + str(row.get("verify"))
        detail += "\n（来自「行业动态带来的建议」，模型提出、开发者确认）"
        created = feedback.create(
            kind=feedback.KIND_IDEA,
            title=str(row.get("title") or ""),
            detail=detail,
            page="行业动态建议",
            source="dev",
        )
        if not created:
            flash("写进工单失败：反馈池没有返回记录。", "error")
            return redirect(url_for("dev_daily_home"))
        feedback.queue_for_workplan(created["id"])
        flash(
            "已写进工单：%s。点「只重新自查」后它会出现在「要动手的事」里。" % created["id"],
            "ok",
        )
        return redirect(url_for("dev_daily_home"))

    @app.route("/__dev/daily.md")
    def dev_daily_markdown():
        text = workplan_service.render_markdown(_current_daily())
        response = Response(text, mimetype="text/markdown")
        response.headers["Content-Disposition"] = (
            f"attachment; filename=workplan_{time.strftime('%Y%m%d')}.md"
        )
        return response

    # ---------- 每天自动跑（Windows 任务计划：登录时 + 08:00 兜底） ----------
    @app.route("/__dev/autorun/enable", methods=["POST"])
    def dev_autorun_enable():
        ok, message = autorun.enable()
        flash(message, "ok" if ok else "error")
        return redirect(url_for("dev_opc_home"))

    @app.route("/__dev/autorun/disable", methods=["POST"])
    def dev_autorun_disable():
        ok, message = autorun.disable()
        flash(message, "ok" if ok else "error")
        return redirect(url_for("dev_opc_home"))

    # ---------- 行业动态（第 3 段：采集 + 筛选） ----------
    @app.route("/__dev/intel")
    def dev_intel_home():
        intel_data, stale = _intel_payload()
        weekly = intel_history.weekly(themes=intel_service.THEMES)
        weekly_file = ""
        try:
            path = intel_history.write_report(weekly)
            weekly_file = os.path.basename(path) if path else ""
        except Exception as exc:  # noqa: BLE001 —— 写周报失败不能把页面打挂
            weekly_file = ""
            flash(f"周报文件没写进去：{type(exc).__name__}: {exc}", "error")
        return render_template(
            "opc_intel.html",
            title="行业动态",
            intel=intel_data,
            stale=stale,
            sources=_source_rows(intel_data),
            max_sources=intel_service.MAX_SOURCES,
            weekly=weekly,
            weekly_file=weekly_file,
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/intel/refresh", methods=["POST"])
    def dev_intel_refresh():
        try:
            result = intel_service.refresh(force=True)
        except Exception as exc:  # noqa: BLE001 —— 抓取失败要报出来，不能让按钮 500
            flash(f"抓取失败：{type(exc).__name__}: {exc}", "error")
            return redirect(url_for("dev_intel_home"))
        flash(_intel_flash(result), "ok" if result.get("ok") else "error")
        return redirect(url_for("dev_intel_home"))

    # ---------- 自定义信息源 ----------
    # 四个动作都走「读当前配置 → 改内存 → 整份校验后写盘」：
    # save_sources 只要有一条不合格就一个字都不写，页面不会出现半套配置。
    @app.route("/__dev/intel/source/add", methods=["POST"])
    def dev_intel_source_add():
        items = intel_service.load_sources()
        items.append(
            {
                "name": request.form.get("name", ""),
                "url": request.form.get("url", ""),
            }
        )
        ok, message = intel_service.save_sources(items)
        flash(
            "已添加信息源；下次抓取会带上它。"
            if ok
            else f"没有保存：{message}",
            "ok" if ok else "error",
        )
        return redirect(url_for("dev_intel_home"))

    @app.route("/__dev/intel/source/delete", methods=["POST"])
    def dev_intel_source_delete():
        url = (request.form.get("url") or "").strip()
        items = intel_service.load_sources()
        kept = [item for item in items if str(item.get("url") or "") != url]
        if len(kept) == len(items):
            flash("没有找到这个信息源，配置未改动。", "error")
            return redirect(url_for("dev_intel_home"))
        ok, message = intel_service.save_sources(kept)
        flash(
            "已删除信息源。"
            if ok
            else f"没有删除：{message}",
            "ok" if ok else "error",
        )
        return redirect(url_for("dev_intel_home"))

    @app.route("/__dev/intel/source/test", methods=["POST"])
    def dev_intel_source_test():
        url = (request.form.get("url") or "").strip()
        result = intel_service.test_source(url)
        if result.get("ok"):
            flash(f"试抓成功：解析出 {result.get('count', 0)} 条（未保存）。", "ok")
        else:
            flash(f"试抓失败：{result.get('error') or '未知原因'}", "error")
        return redirect(url_for("dev_intel_home"))

    @app.route("/__dev/intel/source/reset", methods=["POST"])
    def dev_intel_source_reset():
        ok, message = intel_service.save_sources(
            [dict(item) for item in intel_service.DEFAULT_SOURCES]
        )
        flash(
            f"已恢复默认信息源（{len(intel_service.DEFAULT_SOURCES)} 个）。"
            if ok
            else f"没有恢复：{message}",
            "ok" if ok else "error",
        )
        return redirect(url_for("dev_intel_home"))

    # ---------- 产品链路（/__dev/flow） ----------
    # 改名是为了和「迭代流水线」区分：这里画的是用户走的七步，
    # /__dev/pipeline 画的是开发者每天采集→筛选/自查→工单的迭代流程。
    @app.route("/__dev/flow")
    def dev_flow_home():
        return render_template(
            "opc_flow.html",
            tasks=_task_rows(limit=20),
            title="产品链路",
            overview=_flow_overview(),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/flow/data")
    def dev_flow_data():
        """产品链路的轮询数据。

        页面每 3 秒取一次；与首屏共用 _flow_overview()，避免页面看到的
        聚合口径和接口不一致。dev 关闭时模块本来就不会注册，这里再守一道，
        防止测试补注册或复用时把账本读进非开发者进程。
        """
        if not config.DEV_MODE:
            abort(404)
        overview = _flow_overview()
        response = jsonify(
            {
                "today": overview["today"],
                "total_calls": overview["total_calls"],
                "nodes": [
                    {
                        "key": node["key"],
                        "calls": node["calls"],
                        "avg_ms": node["avg_ms"],
                        "failed": node["failed"],
                    }
                    for node in overview["nodes"]
                ],
                "unmapped": overview["unmapped"],
                # 进行中的任务动作（如 ["diagnose"]）；前端据此加 is-active。
                "active": overview["active"],
                "generated_at": overview["generated_at"],
            }
        )
        # 账本每秒都可能变；浏览器缓存会让轮询一直拿到第一次的响应。
        response.headers["Cache-Control"] = "no-store"
        return response

    # ---------- 迭代流水线（/__dev/pipeline） ----------
    @app.route("/__dev/pipeline")
    def dev_pipeline_home():
        # 首屏直接按后端当前状态渲染：没有 JS 时也能看到上次完成/正在跑的节点，
        # 而不是静态图 + 一个只在前端生效的按钮。
        run_status = pipeline_run.status()
        live = bool(run_status.get("run_id"))
        overview = _pipeline_overview(run_status if live else None)
        # 自查节点会读用户反馈：把"几条进了工单"带过去，页面据此给一条跳转。
        # 取不到就传 None（页面不渲染那一行），不猜 0——0 和"不知道"不是一回事。
        feedback_in_workplan = None
        try:
            from store import feedback as feedback_store

            feedback_in_workplan = len(feedback_store.blocking_bugs()) + len(
                [r for r in feedback_store.queued_items()
                 if r.get("id") not in {b["id"] for b in feedback_store.blocking_bugs()}]
            )
        except Exception:  # noqa: BLE001
            feedback_in_workplan = None
        return render_template(
            "opc_pipeline.html",
            title="迭代流水线",
            overview=overview,
            status=run_status,
            feedback_in_workplan=feedback_in_workplan,
            graph=viz_service.pipeline_graph(
                overview, run_status if live else None
            ),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/pipeline/run", methods=["POST"])
    def dev_pipeline_run():
        """起后台线程。普通表单提交 302 回页面；前端 fetch 拿 JSON 立即开始轮询。"""
        run_id = pipeline_run.start_run(force=True)
        wants_json = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in (request.headers.get("Accept") or "")
        )
        if wants_json:
            return jsonify({"run_id": run_id, "status": pipeline_run.status()})
        return redirect(url_for("dev_pipeline_home"))

    @app.route("/__dev/pipeline/cancel", methods=["POST"])
    def dev_pipeline_cancel():
        """取消当前 run：运行中的节点立刻标 failed，前端不再转。

        只收状态，不强杀线程——被阻塞的模型/网络调用无法安全打断；但之后
        所有阶段写入都会被 run_id / running 闸门丢弃。
        """
        cancelled = pipeline_run.cancel()
        wants_json = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in (request.headers.get("Accept") or "")
        )
        if wants_json:
            return jsonify(
                {"cancelled": cancelled, "status": pipeline_run.status()}
            )
        flash(
            "已取消这次流水线运行。" if cancelled else "当前没有在跑的流水线。",
            "ok" if cancelled else "error",
        )
        return redirect(url_for("dev_pipeline_home"))

    @app.route("/__dev/pipeline/status")
    def dev_pipeline_status():
        """轮询接口。不缓存，否则浏览器可能一直看到 running=true。"""
        response = jsonify(pipeline_run.status())
        response.headers["Cache-Control"] = "no-store"
        return response

    # ---------- 任务看板（/__dev/tasks） ----------
    @app.route("/__dev/tasks")
    def dev_tasks_home():
        """任务看板已并入「用户流程」页；这个地址保留为重定向，旧链接不失效。"""
        return redirect(url_for("dev_flow_home"))

    # ---------- 反馈收件箱（/__dev/feedback） ----------
    @app.route("/__dev/feedback")
    def dev_feedback_home():
        from store import feedback
        from services import feedback_unread

        # 打开就算看过了：不逐条标已读，那是手机应用的做法。
        feedback_unread.mark_seen()
        from services import feedback_rules  # noqa: F401  确保规则模块可用

        items = feedback.list_items()
        bugs = [x for x in items if x.get("kind") == feedback.KIND_BUG]
        ideas = [x for x in items if x.get("kind") == feedback.KIND_IDEA]
        counts = {
            "bug_open": sum(1 for x in bugs if x.get("status") in (feedback.STATUS_TODO, feedback.STATUS_CONFIRMED)),
            "idea_open": sum(1 for x in ideas if x.get("status") in (feedback.STATUS_TODO, feedback.STATUS_CONFIRMED)),
            "blocking": len(feedback.blocking_bugs()),
            "queued": len(feedback.queued_items()),
        }
        pending = feedback.pending_analysis()
        queued_ids = {row["id"] for row in feedback.queued_items()}
        queueable = [
            row for row in ideas
            if row.get("verdict") == "做"
            and not row.get("queued_at")
            and row.get("status") in (feedback.STATUS_TODO, feedback.STATUS_CONFIRMED)
        ]
        reports = _list_reports().get("suggestion") or []
        return render_template(
            "opc_feedback.html",
            title="反馈收件箱",
            bugs=bugs,
            ideas=ideas,
            counts=counts,
            pending_total=len(pending),
            statuses=feedback.STATUSES,
            queued_ids=queued_ids,
            queueable_count=len(queueable),
            reports=reports,
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/feedback/<item_id>/status", methods=["POST"])
    def dev_feedback_status(item_id):
        from store import feedback

        status = (request.form.get("status") or "").strip()
        item = feedback.set_status(item_id, status)
        if not item:
            flash("没有这条记录，或状态不合法。", "err")
        else:
            flash("%s 已标为「%s」。" % (item_id, item["status"]), "ok")
        return redirect(url_for("dev_feedback_home"))

    @app.route("/__dev/feedback/<item_id>/source", methods=["POST"])
    def dev_feedback_source(item_id):
        """把一条反馈标成「开发者自己试出来的」或「用户提的」。"""
        from store import feedback

        item = feedback.set_source(item_id, request.form.get("source") or "user")
        if not item:
            flash("没有这条记录。", "error")
        else:
            flash("%s 已标为「%s」。" % (item_id, "开发者提交" if item["source"] == "dev" else "用户反馈"), "ok")
        return redirect(url_for("dev_feedback_home"))

    @app.route("/__dev/feedback/<item_id>/queue", methods=["POST"])
    def dev_feedback_queue(item_id):
        """手动把一条反馈排进当日工单（bug 和建议都行）。"""
        from store import feedback

        item = feedback.queue_for_workplan(item_id)
        if not item:
            flash("没有这条记录。", "error")
        else:
            flash("%s 已写进工单：重跑一次流水线就会出现。" % item_id, "ok")
        return redirect(url_for("dev_feedback_home"))

    @app.route("/__dev/feedback/<item_id>/unqueue", methods=["POST"])
    def dev_feedback_unqueue(item_id):
        """移出工单：排错了要能反悔。"""
        from store import feedback

        item = feedback.unqueue(item_id)
        if not item:
            flash("没有这条记录。", "error")
        else:
            flash("%s 已移出工单。" % item_id, "ok")
        return redirect(url_for("dev_feedback_home"))

    @app.route("/__dev/feedback/queue-verdicts", methods=["POST"])
    def dev_feedback_queue_verdicts():
        """一键把「判为『做』」的建议写进工单。

        只收 verdict == 做：观望和不做不该因为按了个按钮就进工单。
        """
        from store import feedback

        targets = [
            row for row in feedback.list_items(feedback.KIND_IDEA)
            if row.get("verdict") == "做"
            and not row.get("queued_at")
            and row.get("status") in (feedback.STATUS_TODO, feedback.STATUS_CONFIRMED)
        ]
        for row in targets:
            feedback.queue_for_workplan(row["id"])
        if targets:
            flash("已把 %d 条判为「做」的建议写进工单。" % len(targets), "ok")
        else:
            flash("没有判为「做」且未排入的建议。", "ok")
        return redirect(url_for("dev_feedback_home"))

    @app.route("/__dev/feedback/analyze", methods=["POST"])
    def dev_feedback_analyze():
        from services import feedback_analyze

        result = feedback_analyze.run()
        if result.get("skipped"):
            flash("没有待分析的反馈。", "ok")
        elif not result.get("ok"):
            flash("分析未完成：%s 已有的判定保留不动。" % (result.get("error") or ""), "err")
        else:
            msg = "已分析 %d 条 bug" % result.get("judged", 0)
            if result.get("report"):
                msg += "，报告已写入 %s" % os.path.basename(result["report"])
            flash(msg + "。", "ok")
        return redirect(url_for("dev_feedback_home"))

    # ---------- 报告与工单（/__dev/reports） ----------
    @app.route("/__dev/reports")
    def dev_reports_home():
        return render_template(
            "opc_reports.html",
            title="报告与工单",
            listing=_list_reports(),
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/reports/<filename>")
    def dev_report_view(filename):
        # 双重校验：纯文件名白名单 + 解析后的目录边界。宁可 404，也不读目录外的文件。
        if not _safe_report_name(filename):
            abort(404)
        path = _report_path(filename)
        if not path or not os.path.isfile(path):
            abort(404)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            abort(404)
        return render_template(
            "opc_report_view.html",
            title=filename,
            filename=filename,
            content=content,
            legacy=_report_kind(filename) == "legacy",
            dev_mode=config.DEV_MODE,
        )

    # ---------- 知识库预演（/__dev/kb/dryrun） ----------
    @app.route("/__dev/kb/dryrun", methods=["GET", "POST"])
    def dev_kb_dryrun():
        requested = request.form.get("lib") if request.method == "POST" else request.args.get("lib")
        tab = _resolve_dryrun_lib(requested) or DRYRUN_TABS[0]
        kb_key = tab["kb"]
        filename = kb_admin.LIBS[kb_key]["filename"]

        current: dict = {}
        current_error = ""
        try:
            current = kb_admin.read_library(kb_key)
        except Exception as exc:  # noqa: BLE001 —— 文件坏了也要能打开页面粘一份新的
            current_error = f"{type(exc).__name__}: {exc}"

        current_json = json.dumps(current, ensure_ascii=False, indent=2)
        if request.method == "POST":
            draft_json = request.form.get("json", "")
            result = _dryrun_check(kb_key, draft_json, current)
        else:
            draft_json = current_json
            result = None

        return render_template(
            "opc_kb_dryrun.html",
            title="知识库预演",
            tabs=DRYRUN_TABS,
            tab=tab,
            filename=filename,
            current_json=current_json,
            current_items=_current_kb_items(kb_key, current),
            current_error=current_error,
            draft_json=draft_json,
            result=result,
            dev_mode=config.DEV_MODE,
        )

    @app.route("/__dev/kb/dryrun/commit", methods=["POST"])
    def dev_kb_dryrun_commit():
        tab = _resolve_dryrun_lib(request.form.get("lib"))
        if tab is None:
            flash("未知的知识库，未写入任何文件。", "error")
            return redirect(url_for("dev_kb_dryrun"))

        text = request.form.get("json", "")
        try:
            data = json.loads(text or "")
        except json.JSONDecodeError as exc:
            flash(
                f"JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}），未写入。",
                "error",
            )
            return redirect(url_for("dev_kb_dryrun", lib=tab["value"]))

        ok, errors = kb_admin.save_library(tab["kb"], data)
        if ok:
            flash(f"已写入 {tab['name']}（{kb_admin.LIBS[tab['kb']]['filename']}），保存前已自动备份。", "ok")
        else:
            flash("未写入：" + "；".join(errors), "error")
        return redirect(url_for("dev_kb_dryrun", lib=tab["value"]))
