# -*- coding: utf-8 -*-
"""岗位方向推荐 + 岗位「典型要求」（2027-01-01，作者确认的 B+C 方案）。

边界（作者确认过）：
- 不内置岗位/方向库：模型读简历 → 3 个方向（理由必须引用简历里的词/句）+ 每方向 2~3 个岗位；
- 选中岗位后，模型写「这个岗位的通用职责 / 任职要求 / 加分项」——**不是实时招聘信息**；
  严禁编造具体公司、薪资、招聘人数、时间、"正在招聘/急招"等可证伪断言；
- 实时招聘信息永远来自用户自己粘贴的 JD 或「去平台搜」（链接只带岗位名，不带简历）；
- 模型失败 / 没 Key / JSON 不合法 → 返回 (None, 原因)，不抛异常。

这里不直接发请求：`chat` / `extract_json` / `LLMError` 走 llm 层，测试可以 patch
`services.job_reco.chat`。
"""
from __future__ import annotations

import urllib.parse

from llm import LLMError, chat, extract_json

MAX_DIRECTIONS = 3
MAX_POSITIONS = 3
MAX_RESUME_CHARS = 4000

RECO_SYSTEM = """你是职业规划顾问。请根据求职者的简历，给出最适合他的 3 个「求职方向」，每个方向再给 2~3 个他现在就能投的具体岗位。

硬约束（违反就是错）：
1. 方向/岗位只能基于简历里出现过的信息推断；理由（why）必须引用简历里的原词或原句（例如「简历里有 Python/Flask」「做过公众号运营」「有数据统计」）。
2. 不要编造简历里没有的经历、技能、学历。
3. 岗位名用常见、通用的叫法（如「数据分析实习生」「新媒体运营」「后端开发实习生」）；不要编公司名，不要写薪资、招聘时间、人数。
4. 只输出合法 JSON，不要解释文字或代码块标记：
{"directions":[{"name":"方向名","why":"一句理由（引用简历里的词）","positions":["岗位1","岗位2"]}]}
"""

TYPICAL_SYSTEM = """你是招聘信息助手。请写出这个岗位「通用的典型岗位要求」，供求职者对照简历做准备。

硬约束（违反就是错）：
1. 只写通用的岗位职责 / 任职要求 / 加分项，不针对任何具体公司。
2. 严禁编造：具体公司名称、具体薪资数字、招聘人数、招聘起止时间、「正在招聘 / 急招 / 本月截止」等时效性断言。
3. 如果对这个岗位了解有限，就在 jd 里直说「这个岗位我了解有限，请以实际招聘 JD 为准」，不要硬编。
4. 这份要求是「AI 归纳的典型要求，不是实时招聘信息」——页面会标注，你不用重复。
5. 只输出合法 JSON，不要解释文字或代码块标记：
{"jd":"岗位职责：…\\n任职要求：…\\n加分项：…（200~400 字，纯文本）","confidence":"high|medium|low","caveat":"一句提醒（可空）"}
"""

# 模型偶尔还是会写出这些时效/薪资类断言：不删用户内容，但给一句「请以实际招聘页为准」。
_CLAIM_WORDS = ("正在招聘", "急招", "急聘", "本月截止", "招聘人数", "月薪", "年薪", "薪资", "元/月")

# 高校/校招常用平台 —— 浏览器里打开（链接只带岗位名，不带简历）。
_PLATFORMS = (
    ("实习僧", "https://www.shixiseng.com/interns?keyword={q}"),
    ("牛客", "https://www.nowcoder.com/search?type=all&query={q}"),
    ("BOSS直聘", "https://www.zhipin.com/web/geek/job?query={q}"),
    ("猎聘", "https://www.liepin.com/zhaopin/?key={q}"),
    ("智联招聘", "https://sou.zhaopin.com/?kw={q}"),
    ("前程无忧", "https://we.51job.com/pc/search?keyword={q}"),
    ("应届生求职网", "https://s.yingjiesheng.com/search.php?word={q}"),
)

DISCLAIMER = "AI 归纳的典型要求，不是实时招聘信息；投递前请以真实招聘 JD 为准。"
SEARCH_HINT = "建议去真实招聘平台搜索对应岗位的真实招聘信息，获取JD"


def platform_links(keyword: str) -> list[dict]:
    """以岗位名为关键词，返回各平台的搜索链接（只带岗位名，不带简历内容）。"""
    kw = " ".join(str(keyword or "").split())[:40]
    if not kw:
        return []
    quoted = urllib.parse.quote(kw)
    return [{"name": name, "url": tpl.format(q=quoted)} for name, tpl in _PLATFORMS]


def _clean(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _parse_recommend(parsed) -> dict | None:
    if not isinstance(parsed, dict):
        return None
    raw = parsed.get("directions")
    if not isinstance(raw, list):
        return None
    out = []
    seen = set()
    for row in raw:
        if not isinstance(row, dict):
            continue
        name = _clean(row.get("name"), 30)
        why = _clean(row.get("why"), 140)
        positions = []
        for pos in row.get("positions") or []:
            pos = _clean(pos, 40)
            if pos and pos not in positions:
                positions.append(pos)
        positions = positions[:MAX_POSITIONS]
        if not name or not why or not positions or name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "why": why, "positions": positions})
        if len(out) >= MAX_DIRECTIONS:
            break
    if not out:
        return None
    return {"directions": out}


def recommend(resume_text: str) -> tuple[dict | None, str]:
    """模型读简历 → 方向/岗位推荐。返回 ({"directions": [...]}, "") 或 (None, 原因)。"""
    text = str(resume_text or "").strip()
    if not text:
        return None, "还没有简历内容"
    user = (
        "求职者简历：\n"
        + text[:MAX_RESUME_CHARS]
        + "\n\n请按 JSON 输出 3 个求职方向，每个方向 2~3 个具体岗位；理由必须引用上面简历里的词/句。"
    )
    try:
        raw = chat(RECO_SYSTEM, user, json_mode=True, max_tokens=900, temperature=0.3)
    except LLMError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 —— 模型层任何异常都降级成原因
        return None, f"{type(exc).__name__}: {exc}"
    result = _parse_recommend(extract_json(raw))
    if result is None:
        return None, "模型返回的不是可解析的推荐结果"
    return result, ""


def _claim_warning(jd: str) -> str:
    hits = [word for word in _CLAIM_WORDS if word in jd]
    if not hits:
        return ""
    return "（文本里提到「%s」这类时效/薪资信息，请以实际招聘页为准）" % "、".join(hits[:3])


def typical(position: str, direction: str = "") -> tuple[dict | None, str]:
    """给定岗位名 → 模型写「典型要求」。返回 ({"position","jd","confidence","caveat"}, "") 或 (None, 原因)。"""
    pos = _clean(position, 60)
    if not pos:
        return None, "没有选岗位"
    direction = _clean(direction, 30)
    user = (
        "岗位名称：%s\n方向：%s\n\n请写出这个岗位的通用典型要求（岗位职责 / 任职要求 / 加分项），"
        "严禁具体公司名、薪资数字、招聘人数、时间与「正在招聘」这类时效断言。只输出 JSON。" % (pos, direction or "不限")
    )
    try:
        raw = chat(TYPICAL_SYSTEM, user, json_mode=True, max_tokens=900, temperature=0.3)
    except LLMError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    parsed = extract_json(raw)
    if not isinstance(parsed, dict):
        return None, "模型返回的不是可解析的岗位要求"
    jd = str(parsed.get("jd") or "").strip()[:1600]
    if not jd:
        return None, "模型没有给出可用的岗位要求"
    confidence = str(parsed.get("confidence") or "").strip().lower()
    if confidence not in ("high", "medium", "low"):
        confidence = ""
    caveat = _clean(parsed.get("caveat"), 160)
    warning = _claim_warning(jd)
    if warning:
        caveat = (caveat + " " + warning).strip()
    return {"position": pos, "direction": direction, "jd": jd, "confidence": confidence, "caveat": caveat}, ""
