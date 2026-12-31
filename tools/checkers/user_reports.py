# -*- coding: utf-8 -*-
"""用户反馈进工单：两种来源，一个出口。

口径：
- 自动：已判「阻塞」且未结案的 **bug**（P0，用户走不下去）；
- 手动：控制台「写进工单」排进去的条目（bug 也是 P0，建议是 P1）。

两者可能重叠（一条阻塞 bug 又被手动排入），所以按 id 去重，不能让同一件事
在工单里出现两次。

工单是要「能开工」的：反馈条目没有指定文件时写「待定：先出方案/先复现」，
别把反馈编号塞进「改哪个文件」那列；把「等了多久 / 分析结论 / 工作量估计」
这些一眼能判断的信息也带进 detail——它们本来就在反馈池里，只是以前没上工单。
"""
import time
from pathlib import Path

from .common import verify_command

NAME = "user_reports"
TITLE = "用户反馈"
PRIORITY = "P0"   # 用户走不下去的问题，优先于任何文档/数据类问题


def _age_text(row: dict) -> str:
    """「提出于 2026-11-04（已等 57 天）」——让人一眼知道这条凉了没有。"""
    created = str(row.get("created_at") or "")[:10]
    if not created:
        return ""
    try:
        then = time.mktime(time.strptime(created, "%Y-%m-%d"))
    except (ValueError, OverflowError):
        return f"提出于 {created}"
    days = int((time.time() - then) // 86400)
    if days <= 0:
        return f"提出于 {created}（今天）"
    return f"提出于 {created}（已等 {days} 天）"


def _detail_for(row: dict) -> str:
    """一条反馈在工单里的描述：原文 + 判定/分析结论 + 等了多久 - 来源。"""
    parts = []
    detail = (row.get("detail") or "")[:400].strip()
    if detail:
        parts.append(detail)
    reason = str(row.get("reason") or "").strip()
    if reason:
        parts.append("判定依据：" + reason)
    verdict = str(row.get("verdict") or "").strip()
    if verdict:
        line = "分析结论：" + verdict
        why = str(row.get("verdict_why") or "").strip()
        if why:
            line += " —— " + why[:200]
        parts.append(line)
    if str(row.get("effort") or "").strip():
        parts.append("工作量估计：" + str(row.get("effort"))[:160])
    if str(row.get("score_gain") or "").strip():
        parts.append("预期收益：" + str(row.get("score_gain"))[:160])

    meta = []
    age = _age_text(row)
    if age:
        meta.append(age)
    if row.get("id"):
        meta.append("反馈编号 %s" % row.get("id"))
    if row.get("page"):
        meta.append("来自页面 %s" % str(row.get("page"))[:120])
    if row.get("queued_at"):
        meta.append("手动排入于 %s" % str(row.get("queued_at"))[:16])
    if meta:
        parts.append(" · ".join(meta))
    return "\n".join(parts)


def _item(row: dict, priority: str, prefix: str) -> dict:
    count = int(row.get("count") or 1)
    times = "（用户报了 %d 次）" % count if count > 1 else ""
    is_idea = str(row.get("kind") or "") == "idea"
    feedback_id = str(row.get("id") or "")
    if is_idea:
        # 建议类不是 bug：工单里先给「要出方案」这个动作，而不是假装有文件可改。
        files = ["待定：先出方案（建议类，用户没指定文件）"]
        verify = (
            "先按用户原话出方案（截图/示意）→ 确认后再改；"
            "改完对照原话逐条核对并截图。收尾：去 /__dev/feedback 把 %s 标为「已修复」，"
            "重跑一次流水线确认它从工单里消失。" % feedback_id
        )
        checker_title = "用户反馈 · 建议"
    else:
        files = ["待定：用户反馈没指定文件，先复现/定位"]
        verify = (
            "复现并改完后，按用户原话逐条核对。收尾：去 /__dev/feedback 把 %s 标为「已修复」，"
            "重跑一次流水线确认它从工单里消失。" % feedback_id
        )
        checker_title = "用户反馈 · 阻塞问题" if priority == "P0" else "用户反馈 · 问题"
    return {
        "title": "%s：%s%s" % (prefix, row.get("title", ""), times),
        "detail": _detail_for(row),
        "files": files,
        "verify": verify,
        "priority": priority,
        "checker_title": checker_title,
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
