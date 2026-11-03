# -*- coding: utf-8 -*-
"""报告首屏的「下一步做什么」：纯规则推导，不调模型。

为什么用规则而不是让模型再想一次：
- 评估本身已经要 10-12 秒，报告页再插一次模型调用，现场等待会明显变长；
- 「下一步」本来就能从已有结果里确定性地推出来（最低分题、共性短板、
  提升方向、逻辑漏洞），不需要再引入一次猜测。

对外只暴露 derive()：任何输入都返回恰好 3 条 {title, detail, anchor}，
顺序固定（最低分题 → 共性短板 → 提升方向/逻辑漏洞/兜底），便于测试与复现。
标题/正文按字符数截断，不抛异常。
"""

import re

from services.schema import as_int, as_list_of_str

TITLE_MAX = 20
DETAIL_MAX = 60
WEAKNESS_MAX = 24     # 短板原文先按 24 字收敛，再受 TITLE_MAX 总长约束
PLAN_MAX = 40         # 提升方向先按 40 字收敛，再受 TITLE_MAX 总长约束

# 兜底动作：A 用于「有报告但没有明显问题」，B 用于「报告几乎为空」。
# 「没有明显短板」时的兜底：三张卡要互不相同。
# 以前是同一张卡复制三遍，页面上并排三个"再练一遍"，看着像坏了。
_FALLBACK_A_VARIANTS = (
    {
        "title": "再练一遍",
        "detail": "这场面试没有明显短板题，换个岗位或换套题再跑一遍，保持手感。",
        "anchor": "#qa-0",
    },
    {
        "title": "换一套题再练",
        "detail": "同样的简历、同样的岗位，换一批题目再答一次，看看发挥稳不稳。",
        "anchor": "#qa-0",
    },
    {
        "title": "把这场的回答逐题复盘",
        "detail": "展开下面的逐题点评，把每题的高分示范对照自己的回答看一遍。",
        "anchor": "#qa-0",
    },
)
_FALLBACK_A = _FALLBACK_A_VARIANTS[0]
_FALLBACK_B_VARIANTS = (
    {
        "title": "先做一次简历诊断",
        "detail": "还没有可对比的面试结果，先把简历诊断做完。",
        "anchor": "/resume",
    },
    {
        "title": "把简历补完整再来面试",
        "detail": "面试题是从简历生成的，简历越具体，题目越像真实面试。",
        "anchor": "/resume",
    },
    {
        "title": "做完诊断再回来练",
        "detail": "诊断会指出简历里最该补的地方，补完再面试得分通常更高。",
        "anchor": "/resume",
    },
)
_FALLBACK_B = _FALLBACK_B_VARIANTS[0]


_QID_RE = re.compile(r"\b[bpsqQ]\d{1,2}\b", re.IGNORECASE)


def _strip_qids(text: str) -> str:
    """去掉模型文本里的内部题号（b1 / p2 / s1 这种）。

    提升方向是模型写的，它经常直接写「补齐 b1 的订单量」——b1 是我们内部的
    骨架 id，用户没见过，露在卡片标题里就是黑话。
    """
    cleaned = _QID_RE.sub("这道题", text or "")
    return re.sub(r"(这道题)(\s*这道题)+", "这道题", cleaned)


def _norm(value) -> str:
    """压成单行文本：去首尾空白、把连续空白（含换行）收成一个空格。"""
    return " ".join(str(value or "").split())


def _clip(value, limit: int) -> str:
    """按字符数截断，超长时补「…」且总长不超过 limit。"""
    text = _norm(value)
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _action(title, detail, anchor) -> dict:
    """构造一条动作，统一执行长度上限与字段收敛。"""
    return {
        "title": _clip(title, TITLE_MAX),
        "detail": _clip(detail, DETAIL_MAX),
        "anchor": _norm(anchor),
    }


def _lowest_failed(per_question: list[dict]):
    """找分数最低且低于 60 的题，返回 (score, index)；没有则 None。

    同分保留先出现的那道题，保证多次调用结果一致。缺分数的题不算「低分题」。
    """
    lowest = None
    for index, item in enumerate(per_question):
        if not isinstance(item, dict):
            continue
        raw = item.get("score")
        if raw is None or isinstance(raw, bool):
            continue
        score = as_int(raw, 0, 0, 100)
        if score >= 60:
            continue
        if lowest is None or score < lowest[0]:
            lowest = (score, index)
    return lowest


def _common_weakness(per_question: list[dict]):
    """找出现次数 ≥2 的共性短板，返回 (原文, 次数, 首次出现的题下标)。

    同一题里重复写同一句只算一次；跨题才累计。并列时取先出现的那条。
    """
    counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    for index, item in enumerate(per_question):
        if not isinstance(item, dict):
            continue
        seen_in_question = set()
        for raw in as_list_of_str(item.get("weaknesses")):
            key = _norm(raw)
            if not key or key in seen_in_question:
                continue
            seen_in_question.add(key)
            counts[key] = counts.get(key, 0) + 1
            first_seen.setdefault(key, index)

    best_text = ""
    best_count = 1
    for text, count in counts.items():
        if count >= 2 and count > best_count:
            best_text, best_count = text, count
    if not best_text:
        return None
    return best_text, best_count, first_seen[best_text]


def _almost_empty(report: dict, per_question: list[dict]) -> bool:
    """报告是否几乎为空：没有逐题数据，也没有任何文字结论可用。"""
    if per_question:
        return False
    return not (
        as_list_of_str(report.get("improvement_plan"))
        or as_list_of_str(report.get("logic_issues"))
        or as_list_of_str(report.get("professional_advice"))
        or _norm(report.get("expression"))
    )


def derive(report: dict, questions: list[dict]) -> list[dict]:
    """从已有报告推出恰好 3 条可执行动作。

    三张卡的位置固定，避免同一份报告今天排第一、明天排第二：
        第 1 张 = 最低分题；第 2 张 = 共性短板；第 3 张 = 提升方向 / 逻辑漏洞。
    某一类没有数据时，该位置用兜底条目补齐（报告几乎为空时先引导做简历诊断）。

    参数:
        report: evaluate_answers 产出的报告（允许缺字段/类型不对）。
        questions: 面试题目列表（保留在签名里，与报告页上下文一致；
                   动作位置以 report.per_question 的下标为准）。

    返回:
        [{title, detail, anchor}, ...]，固定 3 条，永不返回空列表。
    """
    report = report if isinstance(report, dict) else {}
    raw_per = report.get("per_question")
    per_question = [item for item in raw_per if isinstance(item, dict)] if isinstance(raw_per, list) else []

    # 候选按优先级排队：最低分题 → 共性短板 → 提升方向 → 逻辑漏洞。
    # 之前是「三个位置各管一类，缺了就塞兜底」，结果第 2 位常常显示「再练一遍」，
    # 而真正有用的「提升方向」被挤到第 3 位——顺序要让内容决定，不要让位置决定。
    candidates: list[dict] = []

    lowest = _lowest_failed(per_question)
    if lowest:
        score, index = lowest
        candidates.append(_action(
            f"把第 {index + 1} 题练透",
            (f'这题这次没有作答。先补上一次完整回答，再看示范对照。'
             if score == 0 else
             f'这题 {score} 分，是整场最低。点开"看示范"，再用"深度训练"问透这类题。'),
            f"#qa-{index}",
        ))

    weakness = _common_weakness(per_question)
    if weakness:
        text, count, index = weakness
        candidates.append(_action(
            "补强：" + _clip(text, WEAKNESS_MAX),
            f"这道短板在 {count} 道题里都出现过，是共性而不是偶然。",
            f"#qa-{index}",
        ))

    plans = as_list_of_str(report.get("improvement_plan"))
    if plans:
        candidates.append(_action(
            _clip(_strip_qids(plans[0]), PLAN_MAX),
            "报告里给出的第一条提升方向，先做这一件。",
            "#advice",
        ))
    else:
        issues = as_list_of_str(report.get("logic_issues"))
        if issues:
            candidates.append(_action(
                "核对逻辑漏洞",
                f"有 {len(issues)} 处回答被指出逻辑漏洞，逐条看一遍，"
                "确认自己当时是不是真的这么想的。",
                "#analysis",
            ))

    actions = candidates[:3]
    if len(actions) < 3:
        # 报告几乎为空 → 引导先去做简历诊断；否则用「再练一遍」补位。
        # 注意兜底只负责"补满 3 条"，绝不能插在真实动作前面。
        if _almost_empty(report, per_question):
            idx = 0
            while len(actions) < 3:
                actions.append(dict(_FALLBACK_B_VARIANTS[idx % len(_FALLBACK_B_VARIANTS)]))
                idx += 1
        else:
            idx = 0
            while len(actions) < 3:
                actions.append(dict(_FALLBACK_A_VARIANTS[idx % len(_FALLBACK_A_VARIANTS)]))
                idx += 1

    # 去重后再截断：三张卡偶尔会推出两个同名条目（实测出现过两张"再练一遍"），
    # 页面上一模一样的卡挨着放，看起来像页面坏了。
    seen, uniq = set(), []
    for a in actions:
        title = _norm(a.get("title"))
        if title and title in seen:
            continue
        if title:
            seen.add(title)
        uniq.append(a)
    return uniq[:3]


def _dedupe(cards: list) -> list:
    """同一张行动卡不重复出现。

    实测报告页会出现两张一模一样的"再练一遍"——用户看到会以为页面坏了。
    按标题去重，保留第一次出现的那张（顺序本身是有规则的）。
    """
    seen = set()
    out = []
    for c in cards or []:
        title = (c or {}).get("title") if isinstance(c, dict) else None
        if title and title in seen:
            continue
        if title:
            seen.add(title)
        out.append(c)
    return out
