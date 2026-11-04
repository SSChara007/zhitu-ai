# -*- coding: utf-8 -*-
"""反馈未读红点：像消息应用那样，有新反馈就在页签上标数字。

"未读"的口径要定死，否则每天都会显示红的：
- 已读状态存在本机（`feedback_seen.json`），记的是上次打开收件箱的时间；
- 未读 = 在那之后到达、且还没结案的条目；
- 打开收件箱就把时间戳推到当前——不需要逐条"标记已读"，那是手机应用的做法，
  这里是给自己用的工具，看过了就算看过。
"""
import json
import os
import time

from store import jsonfile, paths

MAX_AGE_DAYS = 30   # 太老的没处理完也不再顶红点，否则数字永远不归零


def _state_path() -> str:
    return os.path.join(paths.data_dir(), "feedback_seen.json")


def _load_seen() -> str:
    data = jsonfile.read_json(_state_path(), {})
    if isinstance(data, dict) and isinstance(data.get("seen_at"), str):
        return data["seen_at"]
    return ""


def mark_seen() -> str:
    """打开收件箱时调用：把"读到哪一刻"推进到现在。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    jsonfile.write_json_atomic(_state_path(), {"seen_at": stamp})
    return stamp


def unread_count() -> int:
    """未读数：到达时间晚于上次查看、且还没结案的条目。"""
    from store import feedback

    seen = _load_seen()
    if not seen:
        # 从没打开过：所有未结案都算未读（第一次用就该看到红点）。
        seen = ""

    cutoff = ""
    if MAX_AGE_DAYS:
        cutoff = time.strftime(
            "%Y-%m-%d %H:%M:%S",
            time.localtime(time.time() - MAX_AGE_DAYS * 86400),
        )

    rows = [
        row for row in feedback.list_items()
        if row.get("status") in (feedback.STATUS_TODO, feedback.STATUS_CONFIRMED)
    ]
    fresh = [row for row in rows if str(row.get("created_at") or "") >= cutoff]
    return len([row for row in fresh if str(row.get("created_at") or "") > seen])
