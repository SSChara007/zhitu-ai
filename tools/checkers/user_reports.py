# -*- coding: utf-8 -*-
"""用户反馈进工单：两种来源，一个出口。

口径：
- 自动：已判「阻塞」且未结案的 **bug**（P0，用户走不下去）；
- 手动：控制台「写进工单」排进去的条目（bug 也是 P0，建议是 P1）。

两者可能重叠（一条阻塞 bug 又被手动排入），所以按 id 去重，不能让同一件事
在工单里出现两次。
"""
from pathlib import Path

from .common import verify_command

NAME = "user_reports"
TITLE = "用户反馈的阻塞问题"
PRIORITY = "P0"   # 用户走不下去的问题，优先于任何文档/数据类问题


def _detail_for(row: dict) -> str:
    """一条反馈在工单里的描述：原文 + 判定依据；手动排入且没判定时说明来源。"""
    detail = (row.get("detail") or "")[:400]
    reason = row.get("reason") or ""
    if reason:
        detail += "\n\n判定依据：%s" % reason
    elif row.get("queued_at"):
        detail += "\n\n（这条是手动排进工单的）"
    return detail


def _item(row: dict, priority: str, prefix: str) -> dict:
    count = int(row.get("count") or 1)
    times = "（用户报了 %d 次）" % count if count > 1 else ""
    return {
        "title": "%s：%s%s" % (prefix, row.get("title", ""), times),
        "detail": _detail_for(row),
        "files": ["（用户反馈 %s，来自页面 %s）" % (row.get("id", ""), row.get("page") or "未记录")],
        "verify": "改完在控制台 /__dev/feedback 把 %s 标为「已修复」，"
                  "重跑一次流水线确认它从工单里消失。" % row.get("id", ""),
        "priority": priority,
    }


def run(root: Path) -> list[dict]:
    # 读不出来必须**抛**，不能返回 []：返回空列表会被 _execute 记成"检查通过"，
    # 工单上就变成"没有用户阻塞问题"——这是 P0 检查器的静默漏报。
    from store import feedback

    items = []
    seen = set()

    for row in feedback.blocking_bugs()[:10]:
        items.append(_item(row, "P0", "用户报的阻塞问题"))
        seen.add(row.get("id"))

    for row in feedback.queued_items()[:10]:
        if row.get("id") in seen:
            continue          # 阻塞 bug 已被上面收过，别重复列
        if row.get("kind") == feedback.KIND_IDEA:
            items.append(_item(row, "P1", "用户建议"))
        else:
            items.append(_item(row, "P0", "用户报的问题"))
    return items


# verify_command 在本检查器里用不到（不是测试覆盖类问题），但保留导入便于统一接口。
assert verify_command
