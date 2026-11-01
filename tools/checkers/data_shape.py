# -*- coding: utf-8 -*-
"""本机数据形状：trail.json / history.json 的字段完整性与条数。

这两个文件是「读时宽容」的：缺字段不会报错，只会让页面少一段/数字失真。
检查器把「宽容」背后的问题显式说出来：
- 条数超过上限（理论上写入层会裁，但手改/旧版本可能留下超量文件）；
- 必填字段缺失或类型不对；
- trail 里缺 app_version 的占比过高 → 历史数据版本未知，不能跨版本比较。
文件不存在是正常状态（用户还没用过），不算问题。
"""
from pathlib import Path

from .common import data_dir, read_json, verify_command

NAME = "data_shape"
TITLE = "本机数据形状"
PRIORITY = "P2"

# 与 store.trail.MAX_POINTS / store.history.MAX_RECORDS 保持一致。
TRAIL_MAX = 500
HISTORY_MAX = 20

# 占比达到一半就算「过高」：再往上，汇总里「排除版本未知」会变成主要口径。
LEGACY_RATIO = 0.5

# 与 store.trail.KINDS 一致：这两个来源才进成长曲线。
KINDS = ("interview", "diagnosis")


def _score_ok(value) -> bool:
    """分数是 0-100 的数字（bool 不算）。读层会把 "85"/85.7 收敛，不算坏数据。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= 100
    )


def _trail_items(path: Path, root: Path) -> list[dict]:
    data, error = read_json(path)
    if error:
        return [
            {
                "title": "trail.json 无法读取",
                "detail": f"{path}：{error}。成长曲线会按「没有轨迹」处理。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        ]
    if not isinstance(data, list):
        return [
            {
                "title": "trail.json 顶层不是列表",
                "detail": f"{path} 的顶层是 {type(data).__name__}，读取层会丢弃整份文件。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        ]

    items: list[dict] = []
    if len(data) > TRAIL_MAX:
        items.append(
            {
                "title": "trail.json 条数超过上限",
                "detail": f"{len(data)} 条 > {TRAIL_MAX} 条；读取层只用最近 {TRAIL_MAX} 条。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        )

    incomplete = []
    legacy = 0
    for index, point in enumerate(data, 1):
        if not isinstance(point, dict):
            incomplete.append(f"第 {index} 条不是对象")
            continue
        # 只要求成长曲线真正用到的字段。event_id 是跨文件合并用的，
        # v3.0 之前写入的旧点只有 id 没有 event_id——把这种历史形状报成
        # 「字段不完整」会让真实用户的老轨迹整片标红，属于误报。
        missing = []
        if not str(point.get("created_at") or "").strip():
            missing.append("created_at")
        if point.get("kind") not in KINDS:
            missing.append("kind")
        if not _score_ok(point.get("score")):
            missing.append("score")
        if not str(point.get("event_id") or "").strip() and not str(
            point.get("id") or ""
        ).strip():
            missing.append("event_id")
        if missing:
            incomplete.append(f"第 {index} 条缺 " + "、".join(missing))
        if not str(point.get("app_version") or "").strip():
            legacy += 1

    if incomplete:
        shown = "；".join(incomplete[:8])
        more = f"（另有 {len(incomplete) - 8} 条）" if len(incomplete) > 8 else ""
        items.append(
            {
                "title": "trail.json 有字段不完整的记录",
                "detail": f"{len(incomplete)}/{len(data)} 条不完整：{shown}{more}。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        )

    if data and legacy / len(data) >= LEGACY_RATIO:
        items.append(
            {
                "title": "历史数据版本未知",
                "detail": (
                    f"{legacy}/{len(data)} 条 trail 缺少 app_version，"
                    "不能参与跨版本分数比较（页面会单独标为「仅作参考」）。"
                ),
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        )
    return items


def _history_items(path: Path, root: Path) -> list[dict]:
    data, error = read_json(path)
    if error:
        return [
            {
                "title": "history.json 无法读取",
                "detail": f"{path}：{error}。复盘页会按「没有历史」处理。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        ]
    if not isinstance(data, list):
        return [
            {
                "title": "history.json 顶层不是列表",
                "detail": f"{path} 的顶层是 {type(data).__name__}，读取层会丢弃整份文件。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        ]

    items: list[dict] = []
    if len(data) > HISTORY_MAX:
        items.append(
            {
                "title": "history.json 条数超过上限",
                "detail": f"{len(data)} 条 > {HISTORY_MAX} 条；读取层只用最近 {HISTORY_MAX} 条。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        )

    incomplete = []
    for index, record in enumerate(data, 1):
        if not isinstance(record, dict):
            incomplete.append(f"第 {index} 条不是对象")
            continue
        missing = [
            key
            for key in ("id", "created_at", "questions", "answers", "report")
            if key not in record
        ]
        wrong_type = [
            key
            for key, expected in (("questions", list), ("answers", list), ("report", dict))
            if key in record and not isinstance(record.get(key), expected)
        ]
        if missing or wrong_type:
            parts = []
            if missing:
                parts.append("缺 " + "、".join(missing))
            if wrong_type:
                parts.append("类型不对 " + "、".join(wrong_type))
            incomplete.append(f"第 {index} 条" + "，".join(parts))

    if incomplete:
        shown = "；".join(incomplete[:8])
        more = f"（另有 {len(incomplete) - 8} 条）" if len(incomplete) > 8 else ""
        items.append(
            {
                "title": "history.json 有字段不完整的记录",
                "detail": f"{len(incomplete)}/{len(data)} 条不完整：{shown}{more}。",
                "files": [str(path)],
                "verify": "python -c \"import json,os;p=os.path.expanduser('~/.zhitu_ai/trail.json');d=json.load(open(p));print(len(d), sum(1 for x in d if not x.get('app_version')))\"",
            }
        )
    return items


def run(root: Path) -> list[dict]:
    base = data_dir()
    items: list[dict] = []
    trail_path = base / "trail.json"
    history_path = base / "history.json"
    if trail_path.is_file():
        items.extend(_trail_items(trail_path, Path(root)))
    if history_path.is_file():
        items.extend(_history_items(history_path, Path(root)))
    return items
