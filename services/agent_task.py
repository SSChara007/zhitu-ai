# -*- coding: utf-8 -*-
"""把当日工单变成一份「交给 AI 的任务单」。

闭环的最后一段：工单告诉你今天改什么，但你还是得把它抄给我。
这一步就是把工单原样转成一份可粘贴的任务书，落到 opc_reports/ 下，
点一下就能拿到。

刻意不做的事：
- 不自动改代码。写文件是一回事，动仓库是另一回事，后者必须我（或你）看着来；
- 不隐藏条目的来源。任务书里保留反馈编号，改完能对着收件箱标「已修复」。
"""
from __future__ import annotations

import os
import time

from store import paths

TEMPLATE = """# 交给 AI 的任务单（{when}）

> 由职途 AI 每日工单生成。一次只做下面这些事，别顺手重构别的地方。
> 每条都写了改哪里、怎么验证；改完请把对应的反馈编号标为「已修复」。

## 背景

- 仓库：{root}
- 工单生成于：{generated_at}
- 本次共 {count} 条，按优先级排序

## 任务

{body}

## 做完之后

1. 逐条跑「怎么验证」里的命令，结果写在这份清单下面；
2. 来自用户反馈的条目：在开发者端「用户反馈」把对应编号标为「已修复」；
3. 重跑一次每日自检，确认这些条目从工单里消失；
4. 如果有条目做不了，写清楚原因，不要静默跳过。
"""

ITEM = """### {n}. [{priority}] {title}

- 来源：{source}
- 改哪个文件：{files}
- 怎么验证：`{verify}`

{detail}
"""


def build(run: dict, root: str = "") -> str:
    """把一次工单渲染成任务书文本。没有条目时返回空串（不生成空文件）。"""
    items = list((run or {}).get("merged") or [])
    if not items:
        return ""

    body_parts = []
    for idx, item in enumerate(items, 1):
        files = item.get("files")
        if isinstance(files, list):
            files_text = "、".join(str(x) for x in files) or "（未指定，先定位）"
        else:
            files_text = str(files or "（未指定，先定位）")
        body_parts.append(
            ITEM.format(
                n=idx,
                priority=item.get("priority") or "P2",
                title=item.get("title") or "未命名问题",
                source=item.get("checker_title") or "—",
                files=files_text,
                verify=(item.get("verify") or "").strip().replace("`", "'") or "（无）",
                detail=(item.get("detail") or "").strip(),
            )
        )

    return TEMPLATE.format(
        when=time.strftime("%Y-%m-%d %H:%M"),
        root=root or "（未提供）",
        generated_at=(run or {}).get("generated_at") or "—",
        count=len(items),
        body="\n".join(body_parts),
    )


def write(run: dict, root: str = "") -> str:
    """写一份任务书，返回路径；没有条目时返回空串。"""
    text = build(run, root=root)
    if not text:
        return ""
    directory = paths.reports_dir(create=True)
    name = "agent_task_%s.md" % time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path
