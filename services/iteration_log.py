# -*- coding: utf-8 -*-
"""自迭代记录：每次生成工单追加一行，用来回答「连续跑几天到底有没有变好」。

为什么不能只看当前的工单文件：workplan_YYYYMMDD.md 同一天重跑会覆盖，只留
最后一次；反馈、情报缓存也各自只留当前状态。要比较「昨天有、今天没有」
（= 多半修掉了），就得每次生成工单时把当时的结论留一份。

存储：%USERPROFILE%\.zhitu_ai\opc_reports\iteration_history.jsonl（只追加，一行一次）。
演示模式不记：--demo 的工单是样例数据，混进来 7 天趋势就不可信了。
"""
from __future__ import annotations

import json
import os
import time

import config
from store import jsonfile, paths

WINDOW_DAYS = 7
HISTORY_NAME = "iteration_history.jsonl"


def history_path() -> str:
    """记录文件的绝对路径（写的时候会建目录）。"""
    return os.path.join(paths.reports_dir(), HISTORY_NAME)


def _read_entries() -> list[dict]:
    """读全部记录；坏行、坏文件一律跳过，不让统计把页面打挂。"""
    path = os.path.join(paths.reports_dir(create=False), HISTORY_NAME)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("date"):
            entries.append(entry)
    return entries


def has_today_record(now: float | None = None) -> bool:
    """今天是否已经记过工单（给 `--run-once` 做「每天只跑一次」判断）。"""
    today = time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))
    return any(str(entry.get("date") or "") == today for entry in _read_entries())


def recent_titles(days: int = WINDOW_DAYS, now: float | None = None) -> list[dict]:
    """最近 N 天每天最后一条记录的待办标题（情报周报的「和工单的关系」用）。"""
    days = max(1, int(days or WINDOW_DAYS))
    current = time.time() if now is None else now
    today = time.strftime("%Y-%m-%d", time.localtime(current))
    start = time.strftime("%Y-%m-%d", time.localtime(current - (days - 1) * 86400))
    per_day: dict[str, list] = {}
    for entry in _read_entries():
        date = str(entry.get("date") or "")
        if date and start <= date <= today:
            per_day.setdefault(date, []).append(entry)
    out = []
    for date in sorted(per_day):
        records = sorted(per_day[date], key=lambda r: str(r.get("at") or ""))
        last = records[-1]
        out.append(
            {
                "date": date,
                "titles": [
                    str(t) for t in (last.get("items") or []) if str(t).strip()
                ],
            }
        )
    return out


def record(run: dict, source: str = "", at: float | None = None) -> dict | None:
    """把一次工单生成的状态追加成一行；演示模式返回 None。"""
    if getattr(config, "DEMO_MODE", False):
        return None
    merged = run.get("merged") if isinstance(run, dict) else None
    titles: list[str] = []
    counts = {"P0": 0, "P1": 0, "P2": 0}
    for item in merged or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        titles.append(title)
        priority = str(item.get("priority") or "")
        if priority in counts:
            counts[priority] += 1
    intel = run.get("intel") if isinstance(run, dict) else None
    intel_items = intel.get("items") if isinstance(intel, dict) else None
    intel_titles = [
        str(it.get("title") or "").strip()
        for it in (intel_items or [])
        if isinstance(it, dict) and str(it.get("title") or "").strip()
    ]
    stamp = time.localtime(time.time() if at is None else at)
    entry = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S", stamp),
        "date": time.strftime("%Y-%m-%d", stamp),
        "source": str(source or ""),
        "run_id": str(run.get("run_id") or "") if isinstance(run, dict) else "",
        "total": len(titles),
        "p0": counts["P0"],
        "p1": counts["P1"],
        "p2": counts["P2"],
        "items": titles,
        "intel": len(intel_titles),
        "intel_titles": intel_titles,
    }
    path = history_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with jsonfile.file_lock(path):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def summary(days: int = WINDOW_DAYS, now: float | None = None) -> dict:
    """最近 N 天的对比。

    - 同一天多条记录只取最后一条（当天最后一次生成的状态）；
    - 「消失」= 上一个有记录的日子里有、这次没有的条目；「新增」反过来；
    - 第一个有记录的日子没有「上一次」，不给增减数字，避免编一个基准。
    """
    days = max(1, int(days or WINDOW_DAYS))
    current = time.time() if now is None else now
    today = time.strftime("%Y-%m-%d", time.localtime(current))
    start = time.strftime("%Y-%m-%d", time.localtime(current - (days - 1) * 86400))

    by_date: dict[str, list] = {}
    for entry in _read_entries():
        date = str(entry.get("date") or "")
        if date and start <= date <= today:
            by_date.setdefault(date, []).append(entry)

    rows: list[dict] = []
    previous: set[str] | None = None
    intel_seen: set[str] = set()
    for date in sorted(by_date):
        records = sorted(by_date[date], key=lambda r: str(r.get("at") or ""))
        last = records[-1]
        titles = [str(t) for t in (last.get("items") or [])]
        cur = set(titles)
        if previous is None:
            gone, added, first = [], [], True
        else:
            gone = sorted(previous - cur)
            added = sorted(cur - previous)
            first = False
        intel_titles = [str(t) for t in (last.get("intel_titles") or [])]
        intel_seen.update(intel_titles)
        rows.append(
            {
                "date": date,
                "runs": len(records),
                "total": int(last.get("total") or len(titles)),
                "p0": int(last.get("p0") or 0),
                "p1": int(last.get("p1") or 0),
                "p2": int(last.get("p2") or 0),
                "intel": int(last.get("intel") or len(intel_titles)),
                "first": first,
                "added": added,
                "gone": gone,
                "added_count": len(added),
                "gone_count": len(gone),
            }
        )
        previous = cur

    intel_total = sum(row["intel"] for row in rows)
    if not rows:
        verdict = ""
    elif len(rows) == 1:
        verdict = (
            f"目前只有 1 天记录（{rows[0]['total']} 条待办），"
            "连续跑几天才看得出趋势。"
        )
    else:
        first_row, last_row = rows[0], rows[-1]
        gone_total = sum(row["gone_count"] for row in rows[1:])
        added_total = sum(row["added_count"] for row in rows[1:])
        verdict = (
            f"这 {len(rows)} 天：待办 {first_row['total']} → {last_row['total']} 条；"
            f"累计消失 {gone_total} 条、新增 {added_total} 条；"
            f"情报 {intel_total} 条（去重 {len(intel_seen)} 条）。"
        )
    return {
        "window": days,
        "rows": rows,
        "has_data": bool(rows),
        "verdict": verdict,
        "intel_total": intel_total,
        "intel_unique": len(intel_seen),
    }
