# -*- coding: utf-8 -*-
"""情报的历史留存与「最近 7 天」周报。

为什么要有它：以前 intel_cache.json 只留当天，隔天就被覆盖——「连续 7 天看
情报有没有变化」就没有原料了。现在每写一次当天缓存，就顺手往
opc_reports/intel_history.jsonl 追加一行（一天可能多行，读的时候取当天最后一条）。

周报是**确定性统计**，不再调模型：数每天抓/选多少、主题出现几次、和上一周
比什么新了/消失了、工单和情报有没有词面重合。五类主题的名字由调用方传入
（避免这里 import intel 造成循环）。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time

import config
from store import jsonfile, paths

HISTORY_NAME = "intel_history.jsonl"
WEEK_DAYS = 7
REPORT_PREFIX = "intel_week_"
MAX_NOTEABLE = 8
MAX_RELATIONS = 10


def history_path() -> str:
    return os.path.join(paths.reports_dir(), HISTORY_NAME)


def record(payload: dict) -> None:
    """把一次筛选结果追加进历史；演示模式不记。"""
    if getattr(config, "DEMO_MODE", False):
        return
    if not isinstance(payload, dict):
        return
    fetched = str(payload.get("fetched_at") or "")
    date = fetched[:10] if len(fetched) >= 10 else time.strftime("%Y-%m-%d")
    items = []
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        items.append(
            {
                "title": str(item.get("title") or ""),
                "link": str(item.get("link") or ""),
                "source": str(item.get("source") or ""),
                "why": str(item.get("why") or ""),
                "theme": str(item.get("theme") or ""),
            }
        )
    stats = []
    for stat in payload.get("source_stats") or []:
        if not isinstance(stat, dict):
            continue
        stats.append(
            {
                "name": str(stat.get("name") or ""),
                "url": str(stat.get("url") or ""),
                "ok": bool(stat.get("ok")),
                "count": int(stat.get("count") or 0),
                "error": str(stat.get("error") or "")[:200],
            }
        )
    entry = {
        "date": date,
        "fetched_at": fetched,
        "brief": str(payload.get("brief") or ""),
        "items": items,
        "source_stats": stats,
        "raw_count": payload.get("raw_count"),
        "candidate_count": payload.get("candidate_count"),
        "mode": str(payload.get("mode") or ""),
    }
    path = history_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with jsonfile.file_lock(path):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _read_entries() -> list[dict]:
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


def by_day(days: int = WEEK_DAYS, now: float | None = None) -> list[dict]:
    """最近 N 天（含今天）每天最后一条记录，按日期升序。"""
    days = max(1, int(days or WEEK_DAYS))
    current = time.time() if now is None else now
    today = time.strftime("%Y-%m-%d", time.localtime(current))
    start = time.strftime(
        "%Y-%m-%d", time.localtime(current - (days - 1) * 86400)
    )
    per_day: dict[str, list] = {}
    for entry in _read_entries():
        date = str(entry.get("date") or "")
        if start <= date <= today:
            per_day.setdefault(date, []).append(entry)
    out = []
    for date in sorted(per_day):
        records = sorted(per_day[date], key=lambda r: str(r.get("fetched_at") or ""))
        out.append(records[-1])
    return out


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _theme_of(item: dict, themes: list[str] | tuple[str, ...]) -> str:
    theme = str(item.get("theme") or "").strip()
    if themes and theme not in themes:
        return "其他"
    return theme or "其他"


def _tokens(text: str) -> set[str]:
    """给「工单 ↔ 情报」重合用：英文单词 + 中文二元组。"""
    english = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", text)}
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", text))
    bigrams = {chinese[i : i + 2] for i in range(len(chinese) - 1)}
    return english | bigrams


def weekly(
    now: float | None = None,
    themes: list[str] | tuple[str, ...] = (),
) -> dict:
    """最近 7 天（含今天）的情报周报数据（5 个字段）。

    ① days：每天抓/选多少
    ② repeated_themes：反复出现的主题（出现在 ≥2 天）
    ③ new_themes / gone_themes：和上一个 7 天窗口比，新出现 / 消失的主题
    ④ notable：值得关注的具体条目（最近 7 天选中的，带链接，最多 8 条）
    ⑤ relations：本周工单条目与情报条目的词面重合（最多 10 对）
    """
    current = time.time() if now is None else now
    days = by_day(WEEK_DAYS, now=current)
    prev_days = by_day(WEEK_DAYS, now=current - WEEK_DAYS * 86400)

    theme_days: dict[str, int] = {}
    theme_items: dict[str, int] = {}
    rows = []
    all_items: list[dict] = []
    for entry in days:
        items = [it for it in entry.get("items") or [] if isinstance(it, dict)]
        stats = entry.get("source_stats") or []
        rows.append(
            {
                "date": str(entry.get("date") or ""),
                "fetched_at": str(entry.get("fetched_at") or ""),
                "raw_count": _int_or_none(entry.get("raw_count")),
                "selected": len(items),
                "sources_ok": sum(1 for s in stats if isinstance(s, dict) and s.get("ok")),
                "sources_total": len(stats),
            }
        )
        day_themes: set[str] = set()
        for item in items:
            theme = _theme_of(item, list(themes))
            day_themes.add(theme)
            theme_items[theme] = theme_items.get(theme, 0) + 1
            row = dict(item)
            row["theme"] = theme
            row["date"] = str(entry.get("date") or "")
            all_items.append(row)
        for theme in day_themes:
            theme_days[theme] = theme_days.get(theme, 0) + 1

    repeated = [
        {"theme": theme, "days": theme_days[theme], "items": theme_items[theme]}
        for theme in sorted(
            theme_items,
            key=lambda t: (-theme_days.get(t, 0), -theme_items.get(t, 0), t),
        )
        if theme_days.get(theme, 0) >= 2
    ]

    if prev_days:
        prev_themes: set[str] = set()
        for entry in prev_days:
            for item in entry.get("items") or []:
                if isinstance(item, dict):
                    prev_themes.add(_theme_of(item, list(themes)))
        new_themes = sorted(set(theme_days) - prev_themes)
        gone_themes = sorted(prev_themes - set(theme_days))
        has_previous = True
    else:
        new_themes, gone_themes, has_previous = [], [], False

    notable = []
    for entry in reversed(days):
        for item in entry.get("items") or []:
            if not isinstance(item, dict):
                continue
            notable.append(
                {
                    "date": str(entry.get("date") or ""),
                    "title": str(item.get("title") or ""),
                    "link": str(item.get("link") or ""),
                    "source": str(item.get("source") or ""),
                    "why": str(item.get("why") or ""),
                    "theme": _theme_of(item, list(themes)),
                }
            )
            if len(notable) >= MAX_NOTEABLE:
                break
        if len(notable) >= MAX_NOTEABLE:
            break

    # ⑤ 和工单的关系：和最近 7 天的工单标题比词面重合
    relations = []
    workorder_total = 0
    try:
        from services import iteration_log

        wo_days = iteration_log.recent_titles(WEEK_DAYS, now=current)
    except Exception:  # noqa: BLE001 —— 工单记录读不到不能把周报带崩
        wo_days = []
    for wo_day in wo_days:
        titles = wo_day.get("titles") or []
        workorder_total += len(titles)
        for title in titles:
            wo_tokens = _tokens(title)
            if not wo_tokens:
                continue
            for item in all_items:
                hit = wo_tokens & _tokens(
                    str(item.get("title") or "") + " " + str(item.get("why") or "")
                )
                if len(hit) >= 2:
                    relations.append(
                        {
                            "workorder_date": wo_day.get("date") or "",
                            "workorder_title": title,
                            "intel_date": item.get("date") or "",
                            "intel_title": str(item.get("title") or ""),
                            "intel_link": str(item.get("link") or ""),
                            "overlap": sorted(hit)[:4],
                        }
                    )
                    if len(relations) >= MAX_RELATIONS:
                        break
            if len(relations) >= MAX_RELATIONS:
                break
        if len(relations) >= MAX_RELATIONS:
            break

    return {
        "window": WEEK_DAYS,
        "has_data": bool(days),
        "days": rows,
        "repeated_themes": repeated,
        "new_themes": new_themes,
        "gone_themes": gone_themes,
        "has_previous": has_previous,
        "notable": notable,
        "relations": relations,
        "workorder_total": workorder_total,
        "workorder_days": len(wo_days),
        "intel_total": len(all_items),
    }


def _num(value) -> str:
    return "—" if value is None else str(value)


def render_markdown(report: dict) -> str:
    """周报的 Markdown 版本（写进 opc_reports/intel_week_YYYYMMDD.md）。"""
    lines = [f"# 职途 AI 情报周报（最近 {report.get('window') or WEEK_DAYS} 天）", ""]
    lines += ["## 每天抓了多少 / 选了多少", "", "| 日期 | 抓到 | 选中 | 源成功/总数 |", "|---|---|---|---|"]
    for row in report.get("days") or []:
        lines.append(
            f"| {row['date']} | {_num(row.get('raw_count'))} | {row['selected']} | "
            f"{row['sources_ok']}/{row['sources_total']} |"
        )
    lines += ["", "## 反复出现的主题", ""]
    repeated = report.get("repeated_themes") or []
    if repeated:
        for t in repeated:
            lines.append(f"- {t['theme']}：{t['days']} 天 · {t['items']} 条")
    else:
        lines.append("- 这一周没有出现在两天以上的主题（或记录还不到两天）。")
    lines += ["", "## 新出现 / 消失的主题", ""]
    if report.get("has_previous"):
        lines.append("- 新出现：" + ("、".join(report.get("new_themes")) or "无"))
        lines.append("- 消失：" + ("、".join(report.get("gone_themes")) or "无"))
    else:
        lines.append("- 还没有上一个 7 天的记录，暂时比不出来。")
    lines += ["", "## 值得关注的条目", ""]
    notable = report.get("notable") or []
    if notable:
        for item in notable:
            lines.append(
                f"- [{item['title']}]({item['link']}) —— {item['date']} · "
                f"{item['source']} · {item['theme']}"
                + (f" · {item['why']}" if item.get("why") else "")
            )
    else:
        lines.append("- 这一周没有可用的情报条目。")
    lines += ["", "## 和工单的关系", ""]
    relations = report.get("relations") or []
    workorder_total = report.get("workorder_total") or 0
    workorder_days = report.get("workorder_days") or 0
    if workorder_total == 0:
        # 有记录但 0 条待办 ≠ 没有工单记录：前者说明检查器没发现问题；
        # 一律写「没有工单记录」会让人以为记录丢了。
        if workorder_days:
            lines.append(
                f"- 最近 7 天有 {workorder_days} 天工单记录，但都是 0 条待办（检查器没有发现问题）。"
            )
        else:
            lines.append("- 最近 7 天没有工单记录。")
    elif relations:
        for rel in relations:
            lines.append(
                f"- 工单「{rel['workorder_title']}」↔ 情报「{rel['intel_title']}」（{rel['intel_date']}，"
                f"重合：{'、'.join(rel['overlap'])}）"
            )
    else:
        lines.append(
            f"- 最近 7 天有 {report.get('workorder_total')} 条工单；与情报没有明显的词面重合。"
        )
    lines.append("")
    return "\n".join(lines)


def write_report(report: dict, now: float | None = None) -> str | None:
    """把周报写到 opc_reports/intel_week_YYYYMMDD.md；没有数据返回 None。"""
    if not report or not report.get("has_data"):
        return None
    import time as _time

    directory = paths.reports_dir()
    os.makedirs(directory, exist_ok=True)
    name = f"{REPORT_PREFIX}{_time.strftime('%Y%m%d', _time.localtime(time.time() if now is None else now))}.md"
    path = os.path.join(directory, name)
    text = render_markdown(report)
    fd, temp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise
    return path
