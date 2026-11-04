# -*- coding: utf-8 -*-
"""「它自己找了什么活」：从落盘记录里数出来的四个数字。

口径（各自都能在磁盘上对得上）：
- 自检次数 = 最近 7 天生成的工单文件数（一次自检写一份）；
- 收到反馈 / 已处理 = feedback/*.json 的状态与数量；
- 待办条数 = 最近一份工单里"要动手的事"表格的行数。

取不到就返回 None，页面据此整块隐藏——首页宁可什么都不说，
也不要报一个假数字。
"""
from __future__ import annotations

import glob
import os
import re
import time

WINDOW_DAYS = 7


def _reports_dir() -> str:
    from store import paths

    return paths.reports_dir(create=False)


def _workplan_files() -> list[str]:
    directory = _reports_dir()
    if not directory:
        return []
    files = glob.glob(os.path.join(directory, "workplan_*.md"))
    files += glob.glob(os.path.join(directory, "demo_workplan_*.md"))
    cutoff = time.time() - WINDOW_DAYS * 86400
    fresh = []
    for path in files:
        try:
            if os.path.getmtime(path) >= cutoff:
                fresh.append(path)
        except OSError:
            continue
    return sorted(fresh)


def _count_rows(path: str) -> int:
    """数「要动手的事」那张表的数据行。

    只数那张表：检查器表格也是 markdown 表格，混在一起会把 5 个检查器算成 5 条待办。
    """
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return 0

    start = text.find("## 要动手的事")
    if start < 0:
        return 0
    body = text[start:]
    end = body.find("\n## ", 1)
    if end > 0:
        body = body[:end]

    rows = 0
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        if set(line) <= set("|-: "):      # 分隔行
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2 or cells[0] == "#":   # 表头
            continue
        if re.fullmatch(r"\d+", cells[0] or ""):
            rows += 1
    return rows


def summary() -> dict | None:
    """返回 {runs, feedback, fixed, todo}；一点记录都没有时返回 None。"""
    files = _workplan_files()

    feedback_total = 0
    feedback_fixed = 0
    try:
        from store import feedback as feedback_store

        rows = feedback_store.list_items()
        feedback_total = len(rows)
        feedback_fixed = len([
            r for r in rows
            if r.get("status") in (feedback_store.STATUS_FIXED, feedback_store.STATUS_WONTFIX)
        ])
    except Exception:  # noqa: BLE001
        pass

    todo = 0
    if files:
        newest = max(files, key=lambda p: os.path.getmtime(p))
        todo = _count_rows(newest)

    if not files and not feedback_total:
        return None

    return {
        "runs": len(files),
        "feedback": feedback_total,
        "fixed": feedback_fixed,
        "todo": todo,
        "window": WINDOW_DAYS,
    }
