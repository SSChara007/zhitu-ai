# -*- coding: utf-8 -*-
"""行业情报：抓取求职/职场类公开信息源 → 规则筛选 → 一次模型摘要。

为什么单独成模块：
- 每日工单的前三段（采集 / 筛选 / 自查）以前都只读本机；第四段要接公开信息源，
  网络与解析的容错必须收在一处，不能让 web/opc.py 里散落 urllib 调用。
- 情报只作参考（P3），不产生代码改动。因此这里只负责「拿到可读的几条」，
  绝不把条目翻译成行动项；行动表仍由 tools/checkers 决定。

硬约束：
- 只在开发者端（config.DEV_MODE）调用 refresh 时联网/写缓存；关闭时连请求都不发。
- 只用标准库 urllib + ElementTree，不引入 feedparser。
- 单个源失败只记 sources[].error，其他源照常；模型失败返回空列表 + 原因，绝不抛异常。
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit, urlunsplit

import config
import llm
from store import jsonfile, paths as store_paths

# 只取求职/职场类：面试技巧、简历、招聘趋势、求职市场。刻意不接技术社区/竞品博客，
# 否则摘要会变成「某个框架发版了」，对求职工单没有参考价值。
# 只取求职/职场类。下面这几个地址是**实测能返回 RSS 且有条目**的：
#   - The Muse 与 Vault 原来是占位地址，实测分别返回 HTML 页面与 404，已移除
#   - 新加的三个都验证过能解析出条目；查不到条目的源留在配置里只会天天报错
# 用户可以用 %USERPROFILE%\.zhitu_ai\intel_sources.json 覆盖这份清单。
DEFAULT_SOURCES = [
    ("Glassdoor Blog", "https://www.glassdoor.com/blog/feed/"),
    ("Glassdoor UK", "https://www.glassdoor.co.uk/blog/feed/"),
    ("CareerSidekick", "https://careersidekick.com/feed/"),
    ("Coursera Blog", "https://blog.coursera.org/feed/"),
]

FETCH_TIMEOUT = 8
PER_SOURCE_LIMIT = 20
TOP_BEFORE_LLM = 15
SUMMARY_COUNT = 6

# 单次响应最多读 2 MB：正常 RSS 只有几十 KB；防止某个源返回超大页面把启动线程卡住。
MAX_BYTES = 2 * 1024 * 1024

USER_AGENT = "ZhituAI-Dev/1.0 (+local developer console; public feeds only)"

# 规则筛选命中的词。中文与英文都收，因为默认源是英文站点，配置也可能指向中文源。
SCORE_KEYWORDS = (
    "简历", "面试", "求职", "招聘", "实习", "校招", "岗位", "offer",
    "薪资", "应届", "职业规划",
    "career", "interview", "resume", "job", "internship", "hiring",
)

# 规则降级时也要保证顺序稳定；并发 refresh（启动线程 + 手动按钮）串行化，
# 避免同一天写两次缓存、或两个请求同时读到半截数据。
_REFRESH_LOCK = threading.Lock()

_ALLOWED_SCHEMES = ("http", "https", "file")


# ---------- 路径与配置 ----------


def _cache_path() -> str:
    return os.path.join(store_paths.data_dir(), "intel_cache.json")


def _sources_path() -> str:
    return os.path.join(store_paths.data_dir(), "intel_sources.json")


def load_sources() -> list[tuple[str, str]]:
    """读本机覆盖源；文件不存在/损坏/全不合法时退回默认，绝不因此不抓。

    格式：`[{"name": "...", "url": "..."}]`。允许 file:// 是为了单测完全不联网。
    """
    try:
        with open(_sources_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        rows = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            url = str(entry.get("url") or "").strip()
            if name and url:
                rows.append((name, url))
        return rows or list(DEFAULT_SOURCES)
    except Exception:  # noqa: BLE001 —— 配置文件坏掉是常态，不能让采集整段失效
        return list(DEFAULT_SOURCES)


# ---------- 抓取与解析 ----------


def _local_name(tag) -> str:
    """`{namespace}entry` → `entry`；同时兼容 RSS 2.0（无命名空间）与 Atom。"""
    return str(tag).rsplit("}", 1)[-1].lower()


def _text(element) -> str:
    """取元素全部文本并压成单行；标题/摘要里常有换行与多余空格。"""
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def _clean_summary(value: str) -> str:
    """摘要可能带转义 HTML；去掉标签后只留可读文本，并限长给规则/提示词用。"""
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())[:300]


def _pick_link(element) -> str:
    """RSS 用 `<link>文本</link>`，Atom 用 `<link href="..."/>`。

    Atom 的 self/alternate 可能并列，优先 alternate（没有 rel 也当 alternate）；
    只有 self 时才退而求其次，避免把 feed 自身地址当成文章链接。
    """
    fallback = ""
    for child in element:
        if _local_name(child.tag) != "link":
            continue
        rel = str(child.get("rel") or "").strip().lower()
        href = str(child.get("href") or "").strip()
        link = href or _text(child)
        if not link:
            continue
        if rel in ("", "alternate"):
            return link
        fallback = fallback or link
    return fallback


def _pick_published(element) -> str:
    """Atom 有 published/updated 两种时间；RSS 是 pubDate。优先真正发布时间。"""
    by_name = {}
    for child in element:
        by_name.setdefault(_local_name(child.tag), _text(child))
    for key in ("pubdate", "published", "updated", "date"):
        value = by_name.get(key)
        if value:
            return value
    return ""


def _pick_summary(element) -> str:
    for child in element:
        if _local_name(child.tag) in ("description", "summary", "content"):
            text = _clean_summary(_text(child))
            if text:
                return text
    return ""


def _is_safe_link(link: str) -> bool:
    """只接受可点击的常规协议；防止恶意 feed 塞 `javascript:` 进页面。"""
    try:
        return urlsplit(link).scheme.lower() in _ALLOWED_SCHEMES
    except Exception:
        return False


def parse_feed(data: bytes | str, base_url: str = "") -> list[dict]:
    """解析 RSS 2.0 或 Atom，返回 [{title, link, published, summary}]。

    - 缺 title 或 link 的条目直接跳过（页面需要可点击标题，缺了没有展示价值）；
    - published/summary 缺失允许为空，不能因为源站字段不全就丢掉整条；
    - XML 本身坏了才抛异常，由 _fetch_one 收敛成该源失败。
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    root = ET.fromstring(data)

    # 有些站点（例如改版后的 The Muse /feed）会把 HTML 页面当 200 返回。
    # HTML 恰好是良构 XML 时 ET 不会报错，只会解析出 0 条；这里显式判根元素，
    # 让它在 sources[].error 里显示「不是 RSS/Atom」，而不是假装成功抓到 0 条。
    root_name = _local_name(root.tag)
    if root_name not in ("rss", "feed", "rdf"):
        raise ValueError(f"不是 RSS/Atom 内容（根元素：{root_name or '未知'}）")

    # RSS: rss > channel > item；Atom: feed > entry。
    # 有些源在中间包一层，所以先找 channel，再从它（或根）直接取 item/entry。
    container = root
    for child in root:
        if _local_name(child.tag) == "channel":
            container = child
            break

    entries = [
        child
        for child in container
        if _local_name(child.tag) in ("item", "entry")
    ]

    items = []
    for entry in entries:
        title = _text(next((c for c in entry if _local_name(c.tag) == "title"), None))
        link = _pick_link(entry)
        # 少数源用相对链接；按源地址补全后再做协议白名单。
        if link and base_url:
            link = urljoin(base_url, link)
        if not title or not link or not _is_safe_link(link):
            continue
        items.append(
            {
                "title": title[:300],
                "link": link,
                "published": _pick_published(entry),
                "summary": _pick_summary(entry),
            }
        )
    return items


def _off_payload(error: str) -> dict:
    """离线模式也照样给出每个源的状态，页面才能说清「不是源挂了，是没联网」。"""
    return {
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "off",
        "sources": [
            {"name": name, "ok": False, "count": 0, "error": error}
            for name, _url in load_sources()
        ],
        "items": [],
    }


def _fetch_one(name: str, url: str) -> tuple[dict, list[dict]]:
    """抓一个源。所有异常都变成该源的 error，绝不影响其他源。"""
    try:
        request = urllib.request.Request(
            url,
            headers={
                # 默认 python-urllib UA 会被不少站点直接 403；如实标明是谁在抓。
                "User-Agent": USER_AGENT,
                "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            },
        )
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
            raw = response.read(MAX_BYTES)
        rows = parse_feed(raw, base_url=url)[:PER_SOURCE_LIMIT]
        for row in rows:
            row["source"] = name
        return {"name": name, "ok": True, "count": len(rows), "error": ""}, rows
    except Exception as exc:  # noqa: BLE001 —— 单源失败只记录，不让其他源跟着失败
        message = f"{type(exc).__name__}: {exc}"
        return {"name": name, "ok": False, "count": 0, "error": message[:300]}, []


def fetch_all(with_network: bool = True) -> dict:
    """抓所有源并解析。

    with_network=False 用于断网演练/离线测试：不发任何请求，但保留源清单，
    让页面能明确显示「这次没有联网」，而不是看起来像所有源都挂了。
    """
    if not with_network:
        return _off_payload("这次没有联网")

    sources = load_sources()
    stats: list[dict] = []
    items: list[dict] = []
    # 三个源串行最坏要 24 秒；并行后启动线程最多等一个超时。
    workers = max(1, min(len(sources), 6))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_fetch_one, name, url) for name, url in sources]
        for future in futures:
            stat, rows = future.result()
            stats.append(stat)
            items.extend(rows)

    return {
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "live",
        "sources": stats,
        "items": items,
    }


# ---------- 规则筛选 ----------


def _normalized_link(link: str) -> str:
    """去掉查询串与锚点：同文不同 utm 参数在去重时视为同一条。"""
    try:
        parsed = urlsplit(str(link or "").strip())
        return urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", "")
        )
    except Exception:
        return str(link or "").strip()


def _normalized_title(title: str) -> str:
    """标题去空格、转小写再比：`Resume  Tips` 与 `resume tips` 是同一条。"""
    return re.sub(r"\s+", "", str(title or "")).lower()


def _rule_score(item: dict) -> int:
    """命中一个关键词加一分；多个关键词可叠加。标题和摘要都算。"""
    haystack = (
        str(item.get("title") or "") + " " + str(item.get("summary") or "")
    ).lower()
    return sum(1 for keyword in SCORE_KEYWORDS if keyword.lower() in haystack)


def score(items: list[dict]) -> list[dict]:
    """规则打分 + 去重，返回按分数降序的候选（不丢零分条目）。

    去重发生在排序之后，所以同一链接/标题保留的是得分更高的那条；
    分数相同则保留先出现的，结果稳定、可测试。
    """
    candidates = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        row["score"] = _rule_score(row)
        candidates.append(row)

    candidates.sort(key=lambda row: row["score"], reverse=True)

    seen_links: set[str] = set()
    seen_titles: set[str] = set()
    result = []
    for row in candidates:
        link_key = _normalized_link(row.get("link"))
        title_key = _normalized_title(row.get("title"))
        if (link_key and link_key in seen_links) or (
            title_key and title_key in seen_titles
        ):
            continue
        if link_key:
            seen_links.add(link_key)
        if title_key:
            seen_titles.add(title_key)
        result.append(row)
    return result


# ---------- 一次模型摘要 ----------


def _summary_prompt(candidates: list[dict]) -> tuple[str, str]:
    system = (
        "你是求职类资讯编辑。只从用户给出的候选条目里挑选与大学生求职最相关的，"
        "每条用一句中文说明「和求职者有什么关系」，不超过 40 个字。"
        "不要编造链接或标题。只输出 JSON，不要解释。"
    )
    lines = []
    for index, item in enumerate(candidates, 1):
        lines.append(
            f"{index}. 标题：{item.get('title', '')}\n"
            f"   来源：{item.get('source', '')}\n"
            f"   摘要：{str(item.get('summary') or '')[:160]}\n"
            f"   链接：{item.get('link', '')}"
        )
    user = (
        "候选条目：\n"
        + "\n".join(lines)
        + f"\n\n请挑最多 {SUMMARY_COUNT} 条，按相关性从高到低输出："
        '{"items":[{"index":1,"why":"一句话"}]}。'
        "index 必须是上面候选条目的编号；没有合适的条目就输出 {\"items\":[]}。"
    )
    return system, user


def _coerce_entry(entry: dict, candidates: list[dict]) -> dict | None:
    """把模型返回的一条映射回真实候选，避免使用模型编的标题/链接。

    支持两种输出：
    - 只给 index + why（首选，链接/标题/来源都从候选里取）；
    - 直接给 title/link/source（兼容模型不按格式来），能按链接/标题对上候选时仍以候选为准。
    """
    base = None
    raw_index = entry.get("index")
    try:
        index = int(raw_index)
    except (TypeError, ValueError):
        index = 0
    if 1 <= index <= len(candidates):
        base = candidates[index - 1]
    else:
        link_key = _normalized_link(entry.get("link"))
        title_key = _normalized_title(entry.get("title"))
        for candidate in candidates:
            if link_key and _normalized_link(candidate.get("link")) == link_key:
                base = candidate
                break
            if title_key and _normalized_title(candidate.get("title")) == title_key:
                base = candidate
                break

    title = str((base or {}).get("title") or entry.get("title") or "").strip()
    link = str((base or {}).get("link") or entry.get("link") or "").strip()
    source = str((base or {}).get("source") or entry.get("source") or "").strip()
    why = " ".join(str(entry.get("why") or "").split())[:40]
    if not title or not link or not _is_safe_link(link):
        return None
    return {"title": title, "link": link, "source": source, "why": why}


def summarize(candidates: list[dict]) -> tuple[list[dict], str]:
    """取前 TOP_BEFORE_LLM 条，一次模型调用压成 ≤ SUMMARY_COUNT 条。

    返回 (summaries, error)。模型失败/无 Key/JSON 不合法一律返回空列表 + 原因，
    不抛异常——情报是参考项，不能因为它把启动线程或页面带崩。
    """
    pool = [
        item
        for item in (candidates or [])[:TOP_BEFORE_LLM]
        if isinstance(item, dict) and item.get("title") and item.get("link")
    ]
    if not pool:
        return [], "没有候选条目"

    system, user = _summary_prompt(pool)
    try:
        raw = llm.chat(
            system,
            user,
            json_mode=True,
            max_tokens=1200,
            temperature=0.3,
        )
    except llm.LLMError as exc:
        kind = getattr(exc, "kind", "error")
        return [], f"{kind}: {exc}"
    except Exception as exc:  # noqa: BLE001 —— 模型层任何异常都降级，不向上抛
        return [], f"{type(exc).__name__}: {exc}"

    parsed = llm.extract_json(raw)
    if isinstance(parsed, dict):
        entries = parsed.get("items")
    elif isinstance(parsed, list):
        entries = parsed
    else:
        entries = None
    if not isinstance(entries, list):
        return [], "模型返回的不是可解析的 JSON 列表"

    summaries = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        row = _coerce_entry(entry, pool)
        if row is None:
            continue
        key = _normalized_link(row["link"])
        if key in seen:
            continue
        seen.add(key)
        summaries.append(row)
        if len(summaries) >= SUMMARY_COUNT:
            break

    if not summaries:
        return [], "模型没有返回可用的条目（JSON 结构不符合预期）"
    return summaries, ""


# ---------- 缓存与每日刷新 ----------


def _read_cache() -> dict | None:
    data = jsonfile.read_json(_cache_path(), None)
    return data if isinstance(data, dict) else None


def _is_today(data: dict) -> bool:
    return str(data.get("fetched_at") or "").startswith(time.strftime("%Y-%m-%d"))


def cached() -> dict | None:
    """读今天的缓存；没有或不是今天返回 None。"""
    data = _read_cache()
    if data is None or not _is_today(data):
        return None
    data.setdefault("source_stats", [])
    data.setdefault("items", [])
    data.setdefault("mode", "")
    data.setdefault("error", "")
    return data


def stale_cache() -> dict | None:
    """读非今天的旧缓存；页面用它显示「这是旧数据，重抓」。"""
    data = _read_cache()
    if data is None or _is_today(data):
        return None
    data.setdefault("source_stats", [])
    data.setdefault("items", [])
    data.setdefault("mode", "")
    data.setdefault("error", "")
    return data


def _collect_error(fetched: dict, candidates: list[dict], model_error: str) -> str:
    if fetched.get("mode") == "off":
        return "这次没有联网，没有向信息源发请求。"
    if not candidates:
        failed = [s for s in fetched.get("sources") or [] if not s.get("ok")]
        if failed and len(failed) == len(fetched.get("sources") or []):
            reasons = "；".join(
                f"{s.get('name')}（{s.get('error') or '失败'}）" for s in failed
            )
            return "所有信息源都失败了：" + reasons
        return "信息源没有返回可用的行业动态。"
    return model_error


def refresh(force: bool = False) -> dict:
    """当天缓存优先；force=True 才重抓。

    返回值固定为 {ok, fetched_at, source_stats, items, error, mode}：
    - mode=live    模型摘要成功（或无需降级）
    - mode=fallback 模型失败，用规则 top 6 顶上（why 为空）
    - mode=off     没有联网

    DEV_MODE 为假时直接返回，不读缓存也不写缓存——普通用户不该因为开发者端
    功能多出一个文件，更不该有任何出站请求。
    """
    if not getattr(config, "DEV_MODE", False):
        return {
            "ok": False,
            "fetched_at": "",
            "source_stats": [],
            "items": [],
            "error": "开发者端未开启，不抓取行业信息。",
            "mode": "off",
        }

    with _REFRESH_LOCK:
        if not force:
            current = cached()
            if current is not None:
                return current

        fetched = fetch_all()
        candidates = score(fetched.get("items") or [])

        summaries: list[dict] = []
        model_error = ""
        mode = fetched.get("mode") or "live"
        if candidates:
            summaries, model_error = summarize(candidates)
            if summaries:
                mode = "live"
            else:
                # 模型失败时不能让「今天没有动态」变成事实：用规则挑出的前 6 条顶上，
                # why 留空，页面/工单里明确标注这是降级结果。
                summaries = [
                    {
                        "title": str(item.get("title") or ""),
                        "link": str(item.get("link") or ""),
                        "source": str(item.get("source") or ""),
                        "why": "",
                    }
                    for item in candidates[:SUMMARY_COUNT]
                ]
                mode = "fallback"

        error = _collect_error(fetched, candidates, model_error)
        payload = {
            "ok": bool(summaries),
            "fetched_at": fetched.get("fetched_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            "source_stats": fetched.get("sources") or [],
            "items": summaries,
            "error": error,
            "mode": mode,
        }
        try:
            jsonfile.write_json_atomic(_cache_path(), payload)
        except Exception:  # noqa: BLE001 —— 缓存写失败只影响下次是否重抓，页面照常显示
            pass
        return payload
