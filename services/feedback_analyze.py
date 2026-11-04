# -*- coding: utf-8 -*-
"""反馈分析：一个按钮，两件事。

为什么要手动触发（而不是挂进每日流水线）：
自查阶段的检查器必须是"只读盘、不调模型、结果确定"的——流水线每次跑都要
3 秒出结果，把一次模型调用塞进去会让它变成 10-20 秒且有波动，演示时很危险。
所以这里是独立动作：人工按一次，结果写回记录，流水线只读结果。

同时产出两样东西：
1. 每条 bug 的严重度判定（阻塞 / 一般），写回该条 JSON —— 这是它能进工单的依据；
2. 一份优化建议的可行性报告（Markdown），落在 opc_reports/suggestions_YYYYMMDD.md。

失败时**保留上一次的判定**，只标注"本次未完成"：清空会让此前确认过的结论丢失，
而规则兜底会让"没分析"看起来像"分析过了"——这个坑踩过（空数据给结论）。
"""
from __future__ import annotations

import json
import os
import time

import config
from store import feedback, paths

# 一次送进模型的条数上限：太多了模型会开始敷衍，也拖长等待。
BATCH = 12


def _llm():
    from llm import chat

    return chat


def _extract_json(text: str):
    from llm import extract_json

    return extract_json(text)


def _system_for_classify() -> str:
    return (
        "你是软件缺陷分诊助手。给你一批用户提交的问题描述，判断每条的严重程度。\n"
        "只输出 JSON，不要解释、不要 Markdown 代码块。格式：\n"
        '{"items":[{"id":"B-20260101-01","severity":"阻塞","reason":"一句话依据"}]}\n'
        "severity 只能是「阻塞」或「一般」。\n"
        "阻塞 = 主流程走不下去（页面报错、按钮无反应、卡死、结果明显错误）；\n"
        "一般 = 能用但体验差（文案不清、样式错位、提示不明显）；\n"
        "看不清就判「一般」并在 reason 里说明依据不足。"
    )


def classify_bugs(items: list[dict]) -> dict:
    """给未分析的 bug 判定严重度；返回 {ok, judged, error}。"""
    if not items:
        return {"ok": True, "judged": 0, "error": ""}
    payload = [
        {"id": row["id"], "page": row.get("page", ""), "title": row.get("title", ""),
         "detail": (row.get("detail") or "")[:400]}
        for row in items[:BATCH]
    ]
    try:
        chat = _llm()
        raw = chat(
            _system_for_classify(),
            "以下是待判定记录：\n" + json.dumps(payload, ensure_ascii=False),
            temperature=0,
            json_mode=True,
            max_tokens=1200,
        )
        data = _extract_json(raw)
    except Exception as exc:  # noqa: BLE001 —— 分析失败不该让页面 500
        return {"ok": False, "judged": 0, "error": str(exc)[:160]}

    # 顶层必须是对象、items 必须是列表：模型偶尔返回数组或半截 JSON。
    # 这里不校验的话，下面 .get() 会抛 AttributeError（页面 500），
    # 或者干脆静默"成功 0 条"——后者更坏，看起来像已经分析过了。
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return {"ok": False, "judged": 0,
                "error": "模型返回的格式不认识（不是 {items:[…]}），本次按失败处理"}

    judged = 0
    batch_ids = {row["id"] for row in payload}
    for entry in data["items"]:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "")
        # 只认本批送进去的 ID：模型有时会编一个不存在的编号。
        if item_id not in batch_ids:
            continue
        saved = feedback.mark_analyzed(
            item_id, str(entry.get("severity") or ""), str(entry.get("reason") or "")
        )
        if saved:            # 非法 severity 会被 mark_analyzed 拒绝，不能算数
            judged += 1

    if not judged:
        return {"ok": False, "judged": 0,
                "error": "模型没有给出任何可用的判定（%d 条送去，0 条落盘）" % len(payload)}
    return {"ok": True, "judged": judged, "error": ""}


def _system_for_ideas() -> str:
    return (
        "你是产品评审助手，帮一位独立开发者决定「这条建议做不做」。\n"
        "他的产品是一个本地运行的 AI 求职助手（简历诊断 / 岗位匹配 / 模拟面试 / 简历优化），"
        "单机使用、无账号体系、数据不出本机。\n"
        "评估维度：场景适配、技术规范、创新性、实施成效、可推广性。\n"
        "对每条建议给出结论，只输出 JSON，不要解释、不要代码块：\n"
        '{"summary":"一句话总览","items":[{"id":"S-20260101-01",'
        '"verdict":"做|观望|不做","why":"一句话理由","effort":"大概几小时",'
        '"score_gain":"对哪几个维度有帮助、大概多大"}]}\n'
        "判断口径：\n"
        "- 做 = 成本可控且对产品价值或使用体验有明确帮助；\n"
        "- 观望 = 方向对但现在不值得做，或依赖前置条件；\n"
        "- 不做 = 与产品定位冲突、成本远大于收益、或用户描述的问题不是这个产品该负责的；\n"
        "拿不准就判「观望」并在 why 里说明拿不准什么。不要为了礼貌把没用的事判成「做」。\n"
        "**用词约束**：理由和总览里不要出现「比赛」「评委」「评分」「赛道」「名次」"
        "这类词，也不要提「为评审准备」；就当它是一个给真实用户用的产品来评价。"
    )


def review_ideas(items: list[dict]) -> dict:
    """给待评估的建议出结论；返回 {ok, items:[{id,verdict,why,effort,score_gain}], summary, error}。"""
    if not items:
        return {"ok": True, "items": [], "summary": "", "error": ""}
    payload = [
        {"id": row["id"], "title": row.get("title", ""), "detail": (row.get("detail") or "")[:500],
         "count": row.get("count", 1)}
        for row in items[:BATCH]
    ]
    try:
        chat = _llm()
        raw = chat(
            _system_for_ideas(),
            "待评估的建议：\n" + json.dumps(payload, ensure_ascii=False),
            temperature=0.3,
            json_mode=True,
            max_tokens=2500,
        )
        data = _extract_json(raw)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "items": [], "summary": "", "error": str(exc)[:160]}

    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return {"ok": False, "items": [], "summary": "",
                "error": "模型返回的格式不认识（不是 {items:[…]}），本次按失败处理"}

    batch_ids = {row["id"] for row in payload}
    judged = []
    for entry in data["items"]:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "")
        if item_id not in batch_ids:
            continue
        verdict = str(entry.get("verdict") or "").strip()
        if verdict not in feedback.VERDICTS:
            continue          # 结论不合法就别写回，宁可留着下次再判
        judged.append({
            "id": item_id,
            "verdict": verdict,
            "why": str(entry.get("why") or ""),
            "effort": str(entry.get("effort") or ""),
            "score_gain": str(entry.get("score_gain") or ""),
        })
        feedback.mark_reviewed(
            item_id, verdict=verdict,
            why=str(entry.get("why") or ""),
            effort=str(entry.get("effort") or ""),
            score_gain=str(entry.get("score_gain") or ""),
        )

    if not judged:
        return {"ok": False, "items": [], "summary": "",
                "error": "模型没有给出任何可用结论（%d 条送去，0 条落盘）" % len(payload)}
    return {"ok": True, "items": judged,
            "summary": str(data.get("summary") or ""), "error": ""}


def _render_report(bugs, ideas, classify, review, when: str) -> str:
    lines = ["# 反馈分析报告（%s）" % when, ""]
    lines.append("## 一、bug 分诊")
    if not bugs:
        lines.append("")
        lines.append("没有待判定的 bug。")
    elif classify.get("ok"):
        lines.append("")
        lines.append("本次判定 %d 条（只列阻塞类，其余在控制台看）。" % classify["judged"])
        lines.append("")
        blocking = [b for b in bugs if b.get("severity") == feedback.SEVERITY_BLOCKING]
        if blocking:
            lines.append("| 编号 | 问题 | 判定依据 |")
            lines.append("| --- | --- | --- |")
            for row in blocking:
                lines.append("| %s | %s | %s |" % (row["id"], row.get("title", ""), row.get("reason", "")))
        else:
            lines.append("本次没有判为阻塞的 bug。")
    else:
        lines.append("")
        lines.append("**本次分析未完成**（%s）。已有的判定保留不动。" % classify.get("error", ""))

    lines.append("")
    lines.append("## 二、优化建议评估")
    lines.append("")
    if not ideas:
        lines.append("没有待评估的建议。")
    elif not review.get("ok"):
        lines.append("**本次分析未完成**（%s）。" % review.get("error", ""))
    else:
        verdict_rows = review.get("items") or []
        by_id = {row["id"]: row for row in ideas}
        if review.get("summary"):
            lines.append("**总览**：%s" % review["summary"])
            lines.append("")
        order = {"做": 0, "观望": 1, "不做": 2}
        verdict_rows.sort(key=lambda x: order.get(x["verdict"], 9))
        lines.append("| 结论 | 建议 | 理由 | 成本 | 对产品的帮助 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in verdict_rows:
            src = by_id.get(row["id"]) or {}
            lines.append("| %s | %s | %s | %s | %s |" % (
                row["verdict"], src.get("title", row["id"]), row["why"],
                row["effort"] or "—", row["score_gain"] or "—"))
        lines.append("")
        todo = [r for r in verdict_rows if r["verdict"] == "做"]
        if todo:
            lines.append("**建议先做**：" + "；".join(
                "%s（%s）" % ((by_id.get(r["id"]) or {}).get("title", r["id"]), r["effort"] or "成本见上")
                for r in todo[:3]))
        else:
            lines.append("**建议先做**：本轮没有判为「做」的建议。")

    return "\n".join(lines) + "\n"


def run() -> dict:
    """执行一次完整分析：分诊 bug + 评估建议 + 写报告。"""
    when = time.strftime("%Y-%m-%d %H:%M:%S")
    bugs = feedback.pending_bugs()[:BATCH]
    ideas = feedback.pending_ideas()[:BATCH]

    if not bugs and not ideas:
        return {"ok": True, "skipped": True, "judged": 0, "report": "", "error": ""}

    classify = classify_bugs(bugs)
    review = review_ideas(ideas)
    # 关键：判定结果已写回文件，但 bugs/ideas 还是分析前的快照。
    # 报告必须重新读一遍，否则「阻塞类」永远是空的（实测踩过）。
    bugs = [feedback.get(row["id"]) or row for row in bugs]
    ideas = [feedback.get(row["id"]) or row for row in ideas]

    report_path = ""
    try:
        os.makedirs(paths.reports_dir(), exist_ok=True)
        name = "suggestions_%s.md" % time.strftime("%Y%m%d")
        report_path = os.path.join(paths.reports_dir(), name)
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(_render_report(bugs, ideas, classify, review, when))
    except OSError as exc:
        return {"ok": False, "judged": classify.get("judged", 0), "report": "",
                "error": "报告写不进去：%s" % exc}

    # 「这次分析成功」= 每个真的被送去分析的环节都成功。
    # 注意没送东西的环节一定返回 ok=True（空列表不算失败），
    # 所以不能写 or —— 那会让"分类失败但没建议"被当成成功。
    ok = (classify.get("ok") if bugs else True) and (review.get("ok") if ideas else True)
    return {
        "ok": bool(ok),
        # 报告是给人决策用的，不是数据源：分类结果已经写回每条记录了。
        "judged": classify.get("judged", 0),
        "report": report_path,
        "error": classify.get("error") or review.get("error") or "",
    }
