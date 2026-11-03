# -*- coding: utf-8 -*-
"""用户反馈里的阻塞问题。

口径（共同理解清单第 3、14 条）：
- **只收**已判为「阻塞」且未结案的 bug；
- **未分析的一律不进**工单——工单是"今天最该改的三件事"，放原始反馈会稀释它；
- 检查器本身不调模型、不写盘，判定结果由控制台的「分析反馈」动作写回记录。

所以这个检查器是纯只读的：读 feedback/*.json，挑出符合条件的行。
"""
from pathlib import Path

from .common import verify_command

NAME = "user_reports"
TITLE = "用户反馈的阻塞问题"
PRIORITY = "P0"   # 用户走不下去的问题，优先于任何文档/数据类问题


def run(root: Path) -> list[dict]:
    # 读不出来必须**抛**，不能返回 []：返回空列表会被 _execute 记成"检查通过"，
    # 工单上就变成"没有用户阻塞问题"——这是 P0 检查器的静默漏报。
    from store import feedback

    rows = feedback.blocking_bugs()

    items = []
    for row in rows[:10]:
        count = int(row.get("count") or 1)
        times = "（用户报了 %d 次）" % count if count > 1 else ""
        items.append(
            {
                "title": "用户报的阻塞问题：%s%s" % (row.get("title", ""), times),
                "detail": (row.get("detail") or "")[:400]
                + "\n\n判定依据：%s" % (row.get("reason") or "（无）"),
                "files": ["（用户反馈 %s，来自页面 %s）" % (row.get("id", ""), row.get("page") or "未记录")],
                "verify": "改完在控制台 /__dev/feedback 把 %s 标为「已修复」，"
                          "重跑一次流水线确认它从工单里消失。" % row.get("id", ""),
                "priority": PRIORITY,
            }
        )
    return items


# verify_command 在本检查器里用不到（不是测试覆盖类问题），但保留导入便于统一接口。
assert verify_command
