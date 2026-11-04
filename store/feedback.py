# -*- coding: utf-8 -*-
"""反馈池：bug 与优化建议分开存，每条一个 JSON 文件。

为什么每条一个文件（而不是一个 JSON 数组）：
反馈要带状态（待处理 / 已确认 / 已修复 / 不修 / 重复），数组方案改一条要重写整份，
并发或中断时更容易把别人的记录一起写坏；单文件还能单独打开、单独备份、单独引用。

为什么 bug 和建议用同一个目录、靠 kind 区分：
它们共用同一套状态机和同一套隐私规则，分两个目录只会让"分析反馈"这个动作
要写两遍。列表接口按 kind 过滤即可。
"""
from __future__ import annotations

import hashlib
import os
import re
import time

from store import jsonfile, paths

KIND_BUG = "bug"
KIND_IDEA = "idea"
KINDS = (KIND_BUG, KIND_IDEA)

# 五态（用户定的 C 方案）。「不修」和「重复」必须分开：
# 前者是"不值得做"，后者是"已经有人提过"，对产品判断的意义完全不同。
STATUS_TODO = "待处理"
STATUS_CONFIRMED = "已确认"
STATUS_FIXED = "已修复"
STATUS_WONTFIX = "不修"
STATUS_DUPLICATE = "重复"
STATUSES = (STATUS_TODO, STATUS_CONFIRMED, STATUS_FIXED, STATUS_WONTFIX, STATUS_DUPLICATE)

# 建议的结论三档：做 / 观望 / 不做。
VERDICTS = ("做", "观望", "不做")

# 分析后写回的严重度（提交时不定性，见共同理解清单第 7 条）。
SEVERITY_BLOCKING = "阻塞"
SEVERITY_NORMAL = "一般"
SEVERITIES = (SEVERITY_BLOCKING, SEVERITY_NORMAL)

MAX_ITEMS = 300          # 超过就按时间淘汰最老的（只删已结案的）
TITLE_MAX = 80
DETAIL_MAX = 2000


def feedback_dir() -> str:
    d = os.path.join(paths.data_dir(), "feedback")
    os.makedirs(d, exist_ok=True)
    return d


def _path(item_id: str) -> str:
    return os.path.join(feedback_dir(), "%s.json" % item_id)


def _safe_id(item_id: str) -> bool:
    return bool(re.fullmatch(r"[BS]-\d{8}-\d{2,4}", item_id or ""))


def _next_id(kind: str, existing: set[str]) -> str:
    day = time.strftime("%Y%m%d")
    prefix = "B" if kind == KIND_BUG else "S"
    n = 1
    while True:
        candidate = "%s-%s-%02d" % (prefix, day, n)
        if candidate not in existing:
            return candidate
        n += 1


def fingerprint(title: str, page: str) -> str:
    """同一件事的指纹：标题规范化 + 页面。重复提交合并计数，而不是各存一条。"""
    norm = re.sub(r"\s+", "", (title or "")).lower()
    return hashlib.sha1(("%s|%s" % (norm, page or "")).encode("utf-8")).hexdigest()[:16]


def list_items(kind: str | None = None) -> list[dict]:
    """按时间倒序列出；文件坏了就跳过（读时宽容，页面不能因此 500）。"""
    rows: list[dict] = []
    try:
        names = os.listdir(feedback_dir())
    except OSError:
        return []
    for name in names:
        if not name.endswith(".json"):
            continue
        data = jsonfile.read_json(_path(name[:-5]), None)
        if not isinstance(data, dict) or not data.get("id"):
            continue
        if kind and data.get("kind") != kind:
            continue
        rows.append(data)
    rows.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("id"))), reverse=True)
    return rows


def get(item_id: str) -> dict | None:
    if not _safe_id(item_id):
        return None
    data = jsonfile.read_json(_path(item_id), None)
    return data if isinstance(data, dict) else None


def create(
    kind: str,
    title: str,
    detail: str,
    page: str = "",
    source: str = "user",
    count: int = 1,
) -> dict | None:
    """新建一条；kind 非法或标题为空返回 None（由路由给出可读提示）。

    指纹相同且未结案 → 不新增，计数 +1（用户重复点说明这事真的很恼人，
    计数本身就是优先级信号）。
    """
    kind = KIND_BUG if kind == KIND_BUG else KIND_IDEA if kind == KIND_IDEA else ""
    title = (title or "").strip()[:TITLE_MAX]
    detail = (detail or "").strip()[:DETAIL_MAX]
    if not kind or not title:
        return None

    fp = fingerprint(title, page)
    for row in list_items(kind):
        if row.get("fingerprint") == fp and row.get("status") in (STATUS_TODO, STATUS_CONFIRMED):
            row["count"] = int(row.get("count") or 1) + count
            row["last_seen_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            jsonfile.write_json_atomic(_path(row["id"]), row)
            return row

    existing = {row["id"] for row in list_items()}
    item = {
        "id": _next_id(kind, existing),
        "kind": kind,
        "title": title,
        "detail": detail,
        "page": (page or "")[:120],
        "source": (source or "user")[:20],
        "status": STATUS_TODO,
        "count": count,
        "fingerprint": fp,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "last_seen_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        # 提交时定性被明确否决：分析动作之后才可能出现这两个字段。
        "severity": "",
        "reason": "",
        "analyzed_at": "",
        # 建议用 reviewed_at，不复用 analyzed_at（见 pending_ideas 的注释）。
        "reviewed_at": "",
        # 建议的结论：做 / 观望 / 不做。只写"已评估"等于没结论，
        # 收件箱里每条建议长得一样，没法排序。理由和成本一起存，方便当场决策。
        # 手动「写进工单」：bug 与建议都可以被排进去（建议没有自动出口）。
        "queued_at": "",
        "verdict": "",
        "verdict_why": "",
        "effort": "",
        "score_gain": "",
    }
    jsonfile.write_json_atomic(_path(item["id"]), item)
    _enforce_cap()
    return item


def update(item_id: str, **fields) -> dict | None:
    item = get(item_id)
    if not item:
        return None
    allowed = {"status", "severity", "reason", "analyzed_at", "reviewed_at",
               "queued_at", "verdict", "verdict_why", "effort", "score_gain",
               "source", "detail", "title"}
    for key, value in fields.items():
        if key in allowed and value is not None:
            item[key] = value
    jsonfile.write_json_atomic(_path(item_id), item)
    return item


def set_status(item_id: str, status: str) -> dict | None:
    if status not in STATUSES:
        return None
    return update(item_id, status=status)


def mark_analyzed(item_id: str, severity: str, reason: str) -> dict | None:
    """写回一次判定。severity 非法就**拒绝**（返回 None），不降级成「一般」。

    降级等于把"模型说了句看不懂的话"记成"判定为一般"，这条再也不会被重新分析，
    而页面上看起来像已经处理过了——和"空数据给结论"是同一类错误。
    """
    if severity not in SEVERITIES:
        return None
    return update(
        item_id,
        severity=severity,
        reason=(reason or "")[:200],
        analyzed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
    )


def pending_bugs() -> list[dict]:
    """还没判过严重度的 bug。"""
    return [
        row for row in list_items(KIND_BUG)
        if not row.get("analyzed_at") and row.get("status") in (STATUS_TODO, STATUS_CONFIRMED)
    ]


def pending_ideas() -> list[dict]:
    """还没评估过的建议。

    建议不复用 bug 的 severity/analyzed_at——它没有"严重度"这个概念，
    复用会让界面出现"建议：已判定为阻塞"这种荒谬文案。
    """
    return [
        row for row in list_items(KIND_IDEA)
        if not row.get("reviewed_at") and row.get("status") in (STATUS_TODO, STATUS_CONFIRMED)
    ]


def pending_analysis(kind: str | None = None) -> list[dict]:
    """待分析总量（bug + 建议各自口径）。"""
    if kind == KIND_BUG:
        return pending_bugs()
    if kind == KIND_IDEA:
        return pending_ideas()
    return pending_bugs() + pending_ideas()


def mark_reviewed(
    item_id: str,
    verdict: str = "",
    why: str = "",
    effort: str = "",
    score_gain: str = "",
) -> dict | None:
    """给建议打「已评估」标记并记下结论。

    只有真的产出了判断才调用——没有这个标记，建议会永远留在待分析里；
    但标记了却空着结论，等于骗自己"已经看过了"。
    """
    verdict = verdict if verdict in VERDICTS else ""
    return update(
        item_id,
        reviewed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        verdict=verdict,
        verdict_why=(why or "")[:160],
        effort=(effort or "")[:40],
        score_gain=(score_gain or "")[:40],
    )


def set_source(item_id: str, source: str) -> dict | None:
    """标记这条是谁提的：user（产品里的用户）/ dev（开发者自己）。

    为什么重要：开发者自己试出来的问题不是"用户反馈"，混在一起会让
    "有多少真实用户提过意见"这件事失真——而那是这个产品最缺的证据。
    """
    source = "dev" if str(source) == "dev" else "user"
    updated = update(item_id, source=source)
    # 白名单漏字段时 update() 会静默什么都不改——这里立刻暴露，别让它装成功。
    assert updated is None or updated.get("source") == source, "source 没写进记录"
    return updated


def queue_for_workplan(item_id: str) -> dict | None:
    """手动把一条反馈排进当日工单。

    为什么需要它：工单原本只收「已判阻塞的 bug」，建议没有任何自动出口。
    但"要不要做这条建议"是人的判断，不该由检查器替你做——所以给一个明确动作。
    """
    return update(item_id, queued_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def unqueue(item_id: str) -> dict | None:
    """移出工单：排错了要能反悔，否则工单会被自己搞乱。"""
    return update(item_id, queued_at="")


def queued_items() -> list[dict]:
    """已排进工单、且还没结案的条目（bug 与建议都算）。"""
    return [
        row for row in list_items()
        if row.get("queued_at")
        and row.get("status") in (STATUS_TODO, STATUS_CONFIRMED)
    ]


def blocking_bugs() -> list[dict]:
    """进工单的那批：已判为阻塞、且还没结束。"""
    return [
        row for row in list_items(KIND_BUG)
        if row.get("severity") == SEVERITY_BLOCKING
        and row.get("status") in (STATUS_TODO, STATUS_CONFIRMED)
    ]


def _enforce_cap() -> None:
    """超过上限时淘汰最老的**已结案**记录；没结案的一条都不删。"""
    rows = list_items()
    if len(rows) <= MAX_ITEMS:
        return
    # rows 按时间倒序，已结案里"最老"的在尾部：取 done[-excess:] 才是淘汰旧的。
    done = [r for r in rows if r.get("status") in (STATUS_FIXED, STATUS_WONTFIX, STATUS_DUPLICATE)]
    excess = max(0, len(rows) - MAX_ITEMS)
    for row in done[-excess:] if excess else []:
        try:
            os.remove(_path(row["id"]))
        except OSError:
            pass
