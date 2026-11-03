# -*- coding: utf-8 -*-
"""出题：题库打底 + 模型个性化 + 质量校验。

为什么不再让模型从零自由生成：纯自由生成的质量完全看模型当时的状态——
时而泛成「请介绍一下你自己」，时而与岗位无关，追问也就没有可深挖的落点。
知识库里的 12 道骨架题（题型 / 考察点 / 追问方向）本来就是稳定的，
让它们负责「问什么」，模型只负责「怎么问得更贴人、更贴岗位」，
再用一组合规校验把跑偏的改写拦下来，质量就有了下限。

流程：
    load_bank()           读题库（坏条目逐条丢弃，绝不拖垮主流程）
    select_skeletons()    按 JD/简历命中挑 n 个骨架（题型尽量均衡、结果稳定）
    generate()            一次批量改写 → 逐条校验 → 失败条目补生成一次 → 骨架兜底
"""
import json
import os
import re
import time

import config
from llm import extract_json, chat

BANK_FILE = "seed_interview_questions.json"
CATEGORIES = ("行为面", "专业面", "压力面")

# 题面长度区间（按去掉空白后的字符数计）。8 字以下几乎必然是残缺题；
# 80 字以上在逐题对话页会挤成一大段，也不像面试官会说的话。
MIN_LEN = 8
MAX_LEN = 80

# 简历/JD 截断长度：改写只需要知道「这个人做过什么、这个岗位要什么」，
# 塞进整份材料既慢又容易让模型抓错重点。但 600 字对中文简历太短了——
# 一页简历通常 800-1500 字，后半页的项目和技能根本进不了题面，
# 用户会奇怪"为什么面试官不问我的项目"。
# 折中：取前 1600 字（约一页），超出部分后端另有截断提示。
RESUME_SLICE = 1600
JD_SLICE = 1200

# 这些题在任何岗位下都没有区分度，命中即判不合格。
# 判命中前先做归一化，所以「请简单介绍一下你自己吧」也能拦住。
BLACKLIST = (
    "介绍一下你自己",
    "你最大的优点",
    "你最大的缺点",
    "你的职业规划",
    "你有什么想问的",
)

# 含疑问/动词标记才像一道「问出来」的题。注意这只是软信号：
# 不含标记不算不合格，只在题库不足、需要重复骨架时用来优先挑兜底题。
QUESTION_MARKERS = ("？", "?", "如何", "为什么", "怎么", "请说", "讲讲")

# 模型只改写题面，id/题型/考察点/追问方向全部沿用骨架。
REWRITE_PROMPT = """你是资深面试官。下面给出若干「题库骨架」，每条包含 id、category（题型）、focus（考察点）、q（原始题干）。
请把每条骨架改写成针对这位求职者、这个岗位的具体面试题。

铁律：
1. 必须保留骨架的 id 与考察意图，只改题面；不要新增、删除或合并题目。
2. 题面要结合简历/JD 里的具体信息（经历、技术栈、职责），让候选人一看就知道问的是他的哪段经历或哪项能力。
3. 每题不超过 40 字，口语化，像真人在现场提问。
4. 不要出现「请介绍一下你自己」「你最大的优点/缺点」「你的职业规划」这类通用套话。
5. 不要编造简历里没有的公司、项目、技能或数字。
6. 只输出合法 JSON，不要解释文字或代码块标记：
{"questions": [{"id": "b1", "q": "改写后的题面"}]}
"""


def _bank_path() -> str:
    """题库文件位置：源码读仓库，打包后用户目录优先、内置兜底。"""
    return config.knowledge_base_read_path(BANK_FILE)


def _text(value) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def load_bank() -> list[dict]:
    """读取并清洗题库。文件缺失/JSON 损坏返回空列表；坏条目逐条过滤。"""
    try:
        with open(_bank_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []

    raw_items = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(raw_items, list):
        return []

    bank = []
    for raw in raw_items:
        # 逐条过滤：一道题坏掉只丢这道，不能让整个题库作废。
        if not isinstance(raw, dict):
            continue
        qid = raw.get("id")
        q = raw.get("q")
        category = raw.get("category")
        if not isinstance(qid, str) or not qid.strip():
            continue
        if not isinstance(q, str) or not q.strip():
            continue
        if not isinstance(category, str) or not category.strip():
            continue
        tags_raw = raw.get("tags")
        tags = []
        if isinstance(tags_raw, list):
            tags = [t.strip() for t in tags_raw if isinstance(t, str) and t.strip()]
        bank.append({
            "id": qid.strip(),
            "category": category.strip(),
            "tags": tags,
            "q": q.strip(),
            "focus": _text(raw.get("focus")).strip(),
            "followup": _text(raw.get("followup")).strip(),
        })
    return bank


# ---------- 骨架选取 ----------

def _hit_count(skeleton: dict, text: str) -> int:
    """命中数：tags 里有多少个词出现在 JD+简历 中。"""
    return sum(1 for tag in skeleton.get("tags") or [] if tag and tag.lower() in text)


def _rank_key(skeleton: dict, text: str):
    # 命中数降序；同分用 id 兜底，保证同样的输入永远得到同样的顺序（可测）。
    return (-_hit_count(skeleton, text), str(skeleton.get("id") or ""))


def select_skeletons(resume_text: str, jd_text: str, n: int = 6) -> list[dict]:
    """挑 n 个骨架：先保证题型均衡，再按关键词命中补足。

    三步：
    1. 每个题型先取 n//3 个（n=6 时行为/专业/压力各 2）；
    2. 剩余名额按全局命中数补齐（n 不是 3 的倍数时尽量均衡）；
    3. 题库不足 n 时循环重复骨架——题面重复会在 generate 的校验里被拦下。
    返回前再按命中数全局排序，让最贴合 JD/简历的骨架排在最前面。
    """
    bank = load_bank()
    if not bank or n <= 0:
        return []

    text = ((jd_text or "") + "\n" + (resume_text or "")).lower()
    ranked = sorted(bank, key=lambda s: _rank_key(s, text))

    base, picked, used = n // 3, [], set()
    for category in CATEGORIES:
        count = 0
        for skeleton in ranked:
            if count >= base:
                break
            if id(skeleton) in used:
                continue
            if skeleton.get("category") == category:
                picked.append(skeleton)
                used.add(id(skeleton))
                count += 1

    for skeleton in ranked:
        if len(picked) >= n:
            break
        if id(skeleton) not in used:
            picked.append(skeleton)
            used.add(id(skeleton))

    if len(picked) < n:
        # 题库不够：优先重复带疑问标记的骨架，兜底题至少还得像一道问题。
        repeat_pool = [s for s in ranked if has_question_marker(s.get("q") or "")] or ranked
        i = 0
        while len(picked) < n:
            picked.append(repeat_pool[i % len(repeat_pool)])
            i += 1

    return sorted(picked, key=lambda s: _rank_key(s, text))


# ---------- 质量校验 ----------

_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _normalize(text: str) -> str:
    """去掉标点/空白并转小写，用于「是不是同一句话」的判断。"""
    return _STRIP_RE.sub("", (text or "").lower())


def _jaccard(a: str, b: str) -> float:
    """字符级 Jaccard 相似度（标准库集合即可，不引入额外依赖）。"""
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def has_question_marker(text: str) -> bool:
    """题面是否含疑问词/动词标记。软信号：只用于兜底排序，不判不合格。"""
    return any(marker in (text or "") for marker in QUESTION_MARKERS)


def validate(text: str, skeleton: dict, seen: list[str]) -> tuple[bool, str]:
    """检查一条改写是否合格，返回 (是否通过, 不通过原因)。

    硬规则：长度、与骨架雷同、黑名单空话题、与已出题目重复。
    题型词（has_question_marker）只提示、不拦，避免误杀「你有什么想问的」以外的正常问法。
    """
    text = (text or "").strip()
    if not text:
        return False, "题面为空"

    length = len(re.sub(r"\s+", "", text))
    if length < MIN_LEN:
        return False, f"太短（{length} 字，至少 {MIN_LEN} 字）"
    if length > MAX_LEN:
        return False, f"太长（{length} 字，最多 {MAX_LEN} 字）"

    norm = _normalize(text)
    if norm == _normalize((skeleton or {}).get("q") or ""):
        return False, "与骨架原文相同，没做个性化"

    for phrase in BLACKLIST:
        if _normalize(phrase) in norm:
            return False, "空话题（通用套话），缺少岗位/经历指向"

    for previous in seen or []:
        prev_norm = _normalize(previous)
        if prev_norm and _jaccard(norm, prev_norm) >= 0.8:
            return False, "与已出题目重复"

    return True, ""


# ---------- 生成编排 ----------

def _skeleton_block(skeletons: list[dict]) -> str:
    lines = []
    for skeleton in skeletons:
        lines.append(
            f"- id: {skeleton.get('id')} | 题型：{skeleton.get('category')} | "
            f"考察点：{skeleton.get('focus') or '综合能力'}\n"
            f"  原题：{skeleton.get('q')}"
        )
    return "\n".join(lines)


def _user_prompt(skeletons: list[dict], resume_text: str, jd_text: str) -> str:
    return (
        "=== 求职者简历（节选） ===\n"
        + ((resume_text or "")[:RESUME_SLICE] or "（未提供）")
        + "\n\n=== 目标岗位 JD（节选） ===\n"
        + ((jd_text or "")[:JD_SLICE] or "（未提供）")
        + "\n\n=== 题库骨架 ===\n"
        + _skeleton_block(skeletons)
        + f"\n\n请改写以上 {len(skeletons)} 条骨架，按 JSON 输出。"
    )


def _retry_user_prompt(
    skeletons: list[dict], failed: list[tuple[int, str]], first: dict, resume_text: str,
    jd_text: str,
) -> str:
    lines = []
    for index, reason in failed:
        skeleton = skeletons[index]
        previous = first.get(str(skeleton.get("id"))) or "（模型没有返回这道题）"
        lines.append(
            f"- id: {skeleton.get('id')} | 原题：{skeleton.get('q')}\n"
            f"  上一轮：{previous}\n  不合格原因：{reason}"
        )
    return (
        _user_prompt(skeletons, resume_text, jd_text)
        + "\n\n=== 上一轮不合格的题目（只重写这些 id） ===\n"
        + "\n".join(lines)
        + "\n\n请保留原 id 与考察意图，重新改写并输出完整的 JSON 对象。"
    )


def _parse_questions(raw) -> dict:
    """从模型输出里取出 {id: 题面}。形态不对/条目坏掉都只是少几条，不抛异常。"""
    data = extract_json(raw) if isinstance(raw, str) else raw
    if isinstance(data, dict):
        items = data.get("questions")
    elif isinstance(data, list):
        items = data
    else:
        items = None
    if not isinstance(items, list):
        return {}

    out = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        qid = item.get("id")
        q = item.get("q")
        if not isinstance(q, str) or not q.strip():
            continue
        key = str(qid).strip() if qid is not None else ""
        # 同一 id 重复时保留第一条：后面的多半是模型顺手多写的。
        if key and key not in out:
            out[key] = q.strip()
    return out


_PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z_]+\}")
_KEYWORD_FILE = "seed_jd_keywords.json"
_KEYWORD_CACHE: list[str] | None = None


def invalidate_cache() -> None:
    """清空岗位关键词内存缓存；知识库写盘后由 kb_admin 调用。

    关键词表只在首次使用时读盘并永久缓存，编辑 seed_jd_keywords.json 后
    也必须能立刻生效。
    """
    global _KEYWORD_CACHE
    _KEYWORD_CACHE = None


def _all_jd_keywords() -> list[str]:
    """知识库里那份岗位关键词表（8 组约 90 个词），扁平化后用于填充占位符。"""
    global _KEYWORD_CACHE
    if _KEYWORD_CACHE is not None:
        return _KEYWORD_CACHE
    words: list[str] = []
    try:
        path = os.path.join(os.path.dirname(_bank_path()), _KEYWORD_FILE)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        for cat in (data.get("categories") or []):
            for kw in (cat.get("keywords") or []):
                k = str(kw).strip()
                if len(k) >= 2 and k not in words:
                    words.append(k)
    except Exception:
        words = []
    _KEYWORD_CACHE = words
    return words


def jd_keywords(jd_text: str, limit: int = 4) -> list[str]:
    """从 JD 正文里挑出现过的真实岗位关键词（Python / MySQL / 索引优化…）。

    占位符不能用骨架自己的 tags 填——那里面是「关键词/技能/岗位」这类元词，
    填进去会得到「解释以下岗位关键词：岗位」这种废话。
    """
    low = (jd_text or "").lower()
    if not low:
        return []
    return [w for w in _all_jd_keywords() if w.lower() in low][:limit]


def fill_placeholders(text: str, skeleton: dict, jd_text: str = "") -> str:
    """把题干里的占位符（如 {keywords}）换成真实关键词。

    题库里有些骨架本身带占位符（"解释以下岗位关键词：{keywords}"），走模型改写时
    模型会自己填；但一旦落到兜底分支，用户就会看到字面上的 "{keywords}"。
    这里统一兜住——模型输出和兜底都过一遍。
    """
    if not text or not _PLACEHOLDER_RE.search(text):
        return text
    picked = jd_keywords(jd_text)
    if not picked:
        picked = [str(t).strip() for t in (skeleton.get("tags") or []) if len(str(t).strip()) >= 2]
    fill = "、".join(picked[:4]) or "相关技术"
    return _PLACEHOLDER_RE.sub(fill, text)


def _fallback(skeleton: dict, jd_text: str = "") -> dict:
    """骨架原文兜底：不够个性化，但一定是一道合格题。"""
    return {
        "id": skeleton.get("id") or "",
        "q": fill_placeholders(skeleton.get("q") or "", skeleton, jd_text),
        "category": skeleton.get("category") or "行为面",
        "focus": skeleton.get("focus") or "",
        "followup": skeleton.get("followup") or "",
    }


def generate(
    resume_text: str, jd_text: str, n: int = 6, collect: dict | None = None
) -> list[dict]:
    """出题主流程：挑骨架 → 一次批量改写 → 校验 → 补生成一次 → 骨架兜底。

    返回顺序与骨架顺序一致，条数恒等于骨架条数；
    模型整次失败（异常/解析不出）时全部退回骨架原文，不让流程崩。

    collect 非 None 时（仅开发者模式）把中间过程填进去：选了哪些骨架、哪些
    改写在第一轮被校验打回、补生成覆盖几条、最终几条走骨架原文、整次调用
    是否失败、总耗时。collect=None 时下面的统计代码全部短路，行为与以前一致。
    注意 collect 是本模块的**出参**，回调方应传一个新的空 dict。
    """
    stats = collect if isinstance(collect, dict) else None
    # 只有需要采集时才读时钟；普通用户路径不承担这行开销。
    t0 = time.perf_counter() if stats is not None else 0.0

    skeletons = select_skeletons(resume_text, jd_text, n=n)
    if not skeletons:
        if stats is not None:
            stats.update({
                "skeletons": [],
                "rejected": [],
                "retried": 0,
                "fallback": 0,
                "call_failed": False,
                "elapsed_ms": _elapsed_ms(t0),
            })
        return []

    first, call_failed = {}, False
    try:
        raw = chat(
            REWRITE_PROMPT,
            _user_prompt(skeletons, resume_text, jd_text),
            json_mode=True,
            max_tokens=1200,
            temperature=0.5,
        )
        first = _parse_questions(raw)
        # 解析结果为空视为整次调用失败：直接全量兜底，没必要再补一次。
        call_failed = not first
    except Exception:
        call_failed = True

    chosen: list[str | None] = [None] * len(skeletons)
    seen: list[str] = []
    failed: list[tuple[int, str]] = []
    rejected: list[dict] = []
    for index, skeleton in enumerate(skeletons):
        qid = str(skeleton.get("id") or "")
        candidate = first.get(qid)
        if not candidate:
            chosen[index] = None
            failed.append((index, "模型没有返回这道题"))
            # 整次调用失败时每一题都会走到这里，那是 call_failed 的信号，
            # 不是单条骨架被模型跳过；此时不往 rejected 里灌 6 条噪声。
            if stats is not None and not call_failed:
                rejected.append({"id": qid, "reason": "模型没有返回这道题"})
            continue
        candidate = fill_placeholders(candidate, skeleton, jd_text)
        ok, reason = validate(candidate, skeleton, seen)
        if ok:
            chosen[index] = candidate
            seen.append(candidate)
        else:
            failed.append((index, reason))
            # 只记第一轮的打回原因：这是「骨架好不好改写」的信号。
            # 补生成若再次不合格，retried/fallback 已经能说明结果，重复计数
            # 会让「打回次数」超过「被选中次数」，反而更难解释。
            if stats is not None:
                rejected.append({"id": qid, "reason": reason})

    retried = 0
    if failed and not call_failed:
        # 只针对失败的那几条补一次；补生成也失败就落到骨架原文。
        retried = len(failed)
        try:
            raw2 = chat(
                REWRITE_PROMPT,
                _retry_user_prompt(skeletons, failed, first, resume_text, jd_text),
                json_mode=True,
                max_tokens=1000,
                temperature=0.5,
            )
            second = _parse_questions(raw2)
        except Exception:
            second = {}
        for index, _reason in failed:
            skeleton = skeletons[index]
            candidate = second.get(str(skeleton.get("id")))
            if not candidate:
                continue
            candidate = fill_placeholders(candidate, skeleton, jd_text)
            ok, _ = validate(candidate, skeleton, seen)
            if ok:
                chosen[index] = candidate
                seen.append(candidate)

    results = []
    fallback_count = 0
    for skeleton, candidate in zip(skeletons, chosen):
        if candidate:
            results.append({
                "id": skeleton.get("id") or "",
                "q": candidate,
                "category": skeleton.get("category") or "行为面",
                "focus": skeleton.get("focus") or "",
                "followup": skeleton.get("followup") or "",
            })
        else:
            results.append(_fallback(skeleton, jd_text))
            fallback_count += 1

    if stats is not None:
        stats.update({
            "skeletons": [str(s.get("id") or "") for s in skeletons],
            "rejected": rejected,
            "retried": retried,
            "fallback": fallback_count,
            "call_failed": bool(call_failed),
            "elapsed_ms": _elapsed_ms(t0),
        })
    return results


def _elapsed_ms(start: float) -> int:
    """采集用的毫秒耗时；只在 collect 非 None 时调用。"""
    return max(0, int(round((time.perf_counter() - start) * 1000)))
