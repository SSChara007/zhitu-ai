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
import ipaddress
import json
import os
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import config
import llm
from services import demo as demo_service
from store import jsonfile, paths as store_paths

# 只取求职/职场类：面试技巧、简历、招聘趋势、求职市场。刻意不接技术社区/竞品博客，
# 否则摘要会变成「某个框架发版了」，对求职工单没有参考价值。
# 这一版（2026-12-31 需求确认）全是**免登录**来源、以中文为主：
#   - Google News 中文查询 RSS：五个主题各一条，覆盖「校招政策 / 简历面试 /
#     行业岗位 / 薪资就业 / 公司招聘」。Glassdoor 两个源已 403、CareerSidekick
#     会间歇性 304；旧的英文源（ResumeWorded / ResumeGenius / Coursera 等）按
#     「先做中文」的要求下掉；
#   - 牛客网搜索页：服务端渲染的 HTML（不是 RSS），解析 /discuss/ 帖子标题；
#   - GitHub：没有官方 Trending API，用 Search API 取「本周新建的高星仓库」和
#     「面试/简历/校招主题仓库」；api.github.com 免登录可用（匿名 60 次/小时），
#     而 github.com 的网页这几天多次连不上；
#   - 要登录的平台（知乎 / 微博 / 小红书 / B站）下一轮再做。
# kind：缺省 "rss"；github_new 按「本周建仓」实时拼查询；其余直接用 url。
# 用户可以用 %USERPROFILE%\.zhitu_ai\intel_sources.json 覆盖这份清单。
DEFAULT_SOURCES = [
    {
        "name": "Google News · 校招政策",
        "url": "https://news.google.com/rss/search?q=%E6%A0%A1%E6%8B%9B%20%E7%A7%8B%E6%8B%9B%20%E6%98%A5%E6%8B%9B%20%E6%97%B6%E9%97%B4%E7%BA%BF%20%E5%BA%94%E5%B1%8A%20%E5%B0%B1%E4%B8%9A%20%E6%94%BF%E7%AD%96&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    },
    {
        "name": "Google News · 简历面试",
        "url": "https://news.google.com/rss/search?q=%E7%AE%80%E5%8E%86%20%E9%9D%A2%E8%AF%95%20%E6%8A%80%E5%B7%A7%20%E6%94%BB%E7%95%A5&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    },
    {
        "name": "Google News · 行业岗位",
        "url": "https://news.google.com/rss/search?q=%E8%A1%8C%E4%B8%9A%20%E5%B2%97%E4%BD%8D%20%E8%B6%8B%E5%8A%BF%20%E5%B0%B1%E4%B8%9A%E5%B8%82%E5%9C%BA%20%E8%81%8C%E4%B8%9A&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    },
    {
        "name": "Google News · 薪资就业",
        "url": "https://news.google.com/rss/search?q=%E8%96%AA%E8%B5%84%20%E8%B5%B7%E8%96%AA%20%E5%B0%B1%E4%B8%9A%20%E6%95%B0%E6%8D%AE%20%E6%8A%A5%E5%91%8A&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    },
    {
        "name": "Google News · 公司招聘",
        "url": "https://news.google.com/rss/search?q=%E6%8B%9B%E8%81%98%20%E6%A0%A1%E6%8B%9B%20%E5%AE%9E%E4%B9%A0%20%E5%B2%97%E4%BD%8D&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    },
    {
        "name": "牛客 · 校招讨论",
        "kind": "nowcoder",
        "url": "https://www.nowcoder.com/search?type=all&query=%E6%A0%A1%E6%8B%9B",
    },
    {
        "name": "GitHub · 本周新热门",
        "kind": "github_new",
        "url": "https://api.github.com/search/repositories",
    },
    {
        "name": "GitHub · 求职主题仓库",
        "kind": "github_search",
        "url": "https://api.github.com/search/repositories?q=interview%20OR%20resume%20OR%20%E6%A0%A1%E6%8B%9B&sort=stars&order=desc&per_page=10",
    },
]

# 非 RSS 来源的类型。save_sources 只放行这几种；别的一律当 rss。
SOURCE_KINDS = ("rss", "github_new", "github_search", "nowcoder")

# 上限不是技术限制，而是产品约束：源越多，单次联网最坏越久，摘要也越难聚焦。
MAX_SOURCES = 20

FETCH_TIMEOUT = 8
# 整个采集阶段的 wall-clock 上限：单源 8 秒 × 最多 20 个源仍可能拖到很久，
# 超过这个时间就不再等没回来的源，由流水线把节点标成「超时」继续往下走。
COLLECT_TIMEOUT = 60
# 最多跟随 3 跳；每一跳都重新做 SSRF 校验，防止公网地址 302 到内网。
MAX_REDIRECTS = 3
PER_SOURCE_LIMIT = 20
TOP_BEFORE_LLM = 15
SUMMARY_COUNT = 6

# 单次响应最多读 2 MB：正常 RSS 只有几十 KB；防止某个源返回超大页面把启动线程卡住。
MAX_BYTES = 2 * 1024 * 1024

# SSRF 判定用固定网段，不依赖系统/云厂商的「私有地址」口径。
# 169.254.0.0/16 单独列出：云元数据 169.254.169.254 就在这一段。
_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "0.0.0.0/32",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "::/128",
    )
)
_BLOCKED_HOST_NAMES = ("localhost", "metadata.google.internal")
# `_ALLOWED_SCHEMES` 同时用于订阅源地址与文章链接白名单：file:// 能读本机
# 文件，必须从两处一起拿掉，而不是只挡用户输入的那一处。
_ALLOWED_SCHEMES = ("http", "https")

USER_AGENT = "ZhituAI-Dev/1.0 (+local developer console; public feeds only)"

# 规则筛选命中的词。中文与英文都收，因为默认源是英文站点，配置也可能指向中文源。
SCORE_KEYWORDS = (
    "简历", "面试", "求职", "招聘", "实习", "校招", "岗位", "offer",
    "薪资", "应届", "职业规划",
    "career", "interview", "resume", "job", "internship", "hiring",
)

# 五个固定主题：周报按它统计「反复出现 / 新出现 / 消失」。模型挑条目时会标注；
# 模型没标注、或规则降级时用下面的关键词兜底（按顺序第一个命中就算）。
THEMES = ("校招政策", "简历面试", "行业岗位", "薪资就业", "公司招聘")
_THEME_RULES = (
    ("薪资就业", ("薪资", "起薪", "工资", "薪酬", "年薪", "月薪", "待遇", "收入", "就业率", "平均工资")),
    ("校招政策", ("校招", "秋招", "春招", "应届", "毕业生", "就业政策", "宣讲", "双选", "招聘会", "考研", "考公", "调剂", "选调", "留学")),
    ("简历面试", ("简历", "面试", "笔试", "面经", "自我介绍", "star", "offer", "求职信", "求职")),
    ("公司招聘", ("招聘", "扩招", "裁员", "内推", "实习", "大厂", "入职")),
    ("行业岗位", ("行业", "职业", "趋势", "岗位", "技能", "就业市场", "转型", "人工智能", "ai")),
)


def theme_by_rules(item: dict) -> str:
    """按关键词给一个条目归主题；归不上就返回空串（周报里算「其他」）。"""
    text = (str(item.get("title") or "") + " " + str(item.get("summary") or "")).lower()
    for theme, words in _THEME_RULES:
        if any(word.lower() in text for word in words):
            return theme
    return ""


# 规则降级时也要保证顺序稳定；并发 refresh（启动线程 + 手动按钮）串行化，
# 避免同一天写两次缓存、或两个请求同时读到半截数据。
# 用 RLock：refresh() 持锁时还会调用 save_cache/cached，同一线程需要可重入；
# 流水线的 filter 阶段也复用这把锁，不能再新建第二把。
_REFRESH_LOCK = threading.RLock()


# ---------- 路径与配置 ----------


def _cache_path() -> str:
    return os.path.join(store_paths.data_dir(), "intel_cache.json")


def _sources_path() -> str:
    return os.path.join(store_paths.data_dir(), "intel_sources.json")


def load_sources() -> list[dict]:
    """读本机覆盖源；文件不存在/损坏时退回默认，绝不因此不抓。

    格式：`[{"name": "...", "url": "..."}]`。读到 file:// 等非 http(s) 地址也
    原样返回，但真正抓取前会由 _validate_url 拒绝——配置文件可以手工改，
    不能只依赖 UI 那一层校验。

    返回值始终是新列表、新 dict：调用方可以随意修改，不会污染 DEFAULT_SOURCES。
    """
    # 演示模式的源清单必须和快照一起走：读本机自定义源会让「4 个源」的
    # 采集节点和页面上列出的源对不上，也会让演示依赖现场机器的配置。
    if getattr(config, "DEMO_MODE", False):
        return demo_service.snapshot_sources()
    try:
        with open(_sources_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return [dict(item) for item in DEFAULT_SOURCES]
        rows = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            url = str(entry.get("url") or "").strip()
            if name and url:
                row = {"name": name, "url": url}
                kind = str(entry.get("kind") or "").strip().lower()
                if kind and kind != "rss" and kind in SOURCE_KINDS:
                    row["kind"] = kind
                rows.append(row)
        # 空列表是用户的明确选择（把源删光了），不要悄悄塞回默认；
        # 只有「一条都解析不出来但文件里确实写了东西」才当作配置坏了。
        if rows or raw == []:
            return rows
        return [dict(item) for item in DEFAULT_SOURCES]
    except Exception:  # noqa: BLE001 —— 配置文件坏掉是常态，不能让采集整段失效
        return [dict(item) for item in DEFAULT_SOURCES]


def _resolve_addresses(host: str, port: int) -> list[str]:
    """解析主机名的全部 A/AAAA 结果。

    单独成函数是为了让测试能替换解析结果，而不必真的联网或访问内网。
    """
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if info[4]]


def _blocked_hostname(host: str) -> bool:
    """主机名本身就能判定为「本机/内网」的情况，连解析都不用做。"""
    name = str(host or "").strip().lower().rstrip(".")
    if not name:
        return True
    if name in _BLOCKED_HOST_NAMES:
        return True
    return name.endswith(".localhost") or name.endswith(".local")


def _blocked_address(value: str) -> bool:
    """单个解析结果是否落在禁止网段。解析不出来也按不安全处理。"""
    text = str(value or "").split("%", 1)[0]  # IPv6 zone id（fe80::1%eth0）
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return True
    # IPv4-mapped IPv6（::ffff:127.0.0.1）在部分 Python 版本里 is_private /
    # is_loopback 都是 False，会被当成公网地址放过去；拆出内嵌 IPv4 再判一次。
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        return _blocked_address(str(mapped))
    if address.is_loopback or address.is_private or address.is_link_local:
        return True
    if address.is_unspecified or address.is_reserved:
        return True
    return any(address in network for network in _BLOCKED_NETWORKS)


def _validate_url(url: str) -> str:
    """只允许 http(s)，且解析结果不得指向本机/内网。返回错误文案，空串表示可用。

    为什么白名单而不是黑名单：`file://` 能读本机文件，`javascript:`/`data:`
    可能被以后的前端误当成可点击链接；只放行两种真正用于订阅的协议最省心。

    为什么要解析 DNS：只查字符串挡不住 `127.0.0.1` 的各种写法（十进制整数、
    IPv6 压缩形式），也挡不住域名解析到内网。这里要求**任何一个**解析结果
    落在禁止网段就整体拒绝；解析失败同样拒绝，绝不「解析不了就放行」。
    """
    text = str(url or "").strip()
    if not text:
        return "地址不能为空"
    try:
        parsed = urlsplit(text)
        host = parsed.hostname
        port = parsed.port
    except Exception:
        return "地址格式不正确"
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return "地址必须以 http:// 或 https:// 开头"
    if not host:
        return "地址缺少域名"
    if _blocked_hostname(host):
        return "这个地址指向本机或内网，不允许添加"

    try:
        addresses = _resolve_addresses(
            host, port or (443 if parsed.scheme.lower() == "https" else 80)
        )
    except Exception:
        # 解析失败也要拒绝：放行等于把「未知」当成「公网」。
        return "这个地址无法解析，已拒绝"
    if not addresses:
        return "这个地址无法解析，已拒绝"
    if any(_blocked_address(address) for address in addresses):
        return "这个地址指向本机或内网，不允许添加"
    return ""


# 兼容旧调用名（tools/测试可能还引用）；实现只有 _validate_url 这一份。
def _url_error(url: str) -> str:
    return _validate_url(url)


def save_sources(items: list[dict]) -> tuple[bool, str]:
    """校验并写盘；任何一条不合格就整份不写，返回具体哪一条错。

    先校验再写是刻意的：页面上的「删除」「添加」是两次独立的用户动作，
    如果写了一半（例如第 2 条名字为空）却留下前几条，用户看到的状态就不可信。
    """
    if not isinstance(items, list):
        return False, "配置格式不正确（应为信息源列表）。"
    rows = list(items)
    if len(rows) > MAX_SOURCES:
        return False, f"最多只能保存 {MAX_SOURCES} 个信息源（当前 {len(rows)} 个）。"

    cleaned: list[dict] = []
    seen: dict[str, int] = {}
    for index, entry in enumerate(rows, 1):
        if not isinstance(entry, dict):
            return False, f"第 {index} 条：格式不正确（应为 name + url）。"
        name = str(entry.get("name") or "").strip()
        url = str(entry.get("url") or "").strip()
        if not name:
            return False, f"第 {index} 条：名称不能为空。"
        if len(name) > 30:
            return False, f"第 {index} 条：名称不能超过 30 个字（当前 {len(name)} 个）。"
        error = _url_error(url)
        if error:
            return False, f"第 {index} 条：{error}。"
        if url in seen:
            return False, f"第 {index} 条：地址与第 {seen[url]} 条重复。"
        seen[url] = index
        kind = str(entry.get("kind") or "").strip().lower()
        if kind and kind not in SOURCE_KINDS:
            return False, f"第 {index} 条：不支持的信息源类型「{kind}」。"
        row = {"name": name, "url": url}
        if kind and kind != "rss":
            row["kind"] = kind
        cleaned.append(row)

    try:
        jsonfile.write_json_atomic(_sources_path(), cleaned)
    except Exception as exc:  # noqa: BLE001 —— 权限/磁盘问题要如实告诉用户
        return False, f"写入失败：{type(exc).__name__}: {exc}"
    return True, f"已保存 {len(cleaned)} 个信息源。"


def test_source(url: str) -> dict:
    """只抓这一个地址并解析，不保存。

    和正式抓取共用 8 秒超时与 2 MB 上限：试抓不能成为「拿超大文件打满内存」
    的后门。非 http(s) 在发请求之前就拒绝，`file://` 连本机文件都不会打开。
    """
    # 演示模式的承诺是「全程不联网」；试抓按钮也不能成为唯一的出站口。
    if getattr(config, "DEMO_MODE", False):
        return {
            "ok": False,
            "count": 0,
            "error": "演示模式不发起网络请求；这里只展示快照里的源状态。",
        }
    text = str(url or "").strip()
    error = _url_error(text)
    if error:
        return {"ok": False, "count": 0, "error": error}
    try:
        raw = _read_url(text)
        rows = parse_feed(raw, base_url=text)
        return {"ok": True, "count": len(rows), "error": ""}
    except Exception as exc:  # noqa: BLE001 —— 404/超时/不是 RSS 都收敛成一句原因
        return {"ok": False, "count": 0, "error": f"{type(exc).__name__}: {exc}"[:300]}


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
    # ElementTree 不展开外部实体，但内部实体可以指数膨胀，2 MB 上限挡不住
    # 展开后的字符串。订阅源不需要 DOCTYPE/ENTITY，直接判为不支持最安全。
    lowered = data.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise ValueError("不是受支持的订阅内容（包含 DOCTYPE/ENTITY 声明）")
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


# ---------- 非 RSS 来源（都免登录） ----------


def _parse_github_search(data: bytes) -> list[dict]:
    """GitHub Search API 的返回 → 和其他源同形状的条目。"""
    try:
        payload = json.loads(data.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise ValueError(f"不是 JSON（{exc}）") from exc
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ValueError("不是 GitHub 搜索接口的返回（缺 items）")
    rows = []
    for repo in items:
        if not isinstance(repo, dict):
            continue
        full = str(repo.get("full_name") or "").strip()
        link = str(repo.get("html_url") or "").strip()
        if not full or not link or not _is_safe_link(link):
            continue
        desc = " ".join(str(repo.get("description") or "").split())
        stars = repo.get("stargazers_count")
        summary = desc
        if isinstance(stars, int):
            summary = (summary + (" · " if summary else "") + f"★{stars}")[:300]
        rows.append(
            {
                "title": full[:300],
                "link": link,
                "published": str(repo.get("updated_at") or ""),
                "summary": summary,
            }
        )
    return rows


# 牛客搜索页是服务端渲染的 HTML：标题链接带 class 里的 "po"（帖子标题），
# 同一个帖子的正文链接 class 是 feed-text，不要重复收。
_NOWCODER_TITLE = re.compile(
    r'<a[^>]+href="(/discuss/\d+[^"]*)"[^>]*class="[^"]*\bpo\b[^"]*"[^>]*>([^<]+)</a>'
)


def _parse_nowcoder(data: bytes) -> list[dict]:
    """牛客搜索页 → 讨论帖标题（url 为 /discuss/… 的锚点）。"""
    text = data.decode("utf-8", errors="replace")
    rows = []
    seen: set[str] = set()
    for match in _NOWCODER_TITLE.finditer(text):
        href = html.unescape(match.group(1))
        title = " ".join(html.unescape(match.group(2)).split())
        if not title or not href:
            continue
        key = href.split("?", 1)[0]
        link = "https://www.nowcoder.com" + href
        if key in seen or not _is_safe_link(link):
            continue
        seen.add(key)
        rows.append({"title": title[:300], "link": link, "published": "", "summary": ""})
    return rows


def _fetch_rows(url: str, kind: str = "rss") -> list[dict]:
    """按来源类型取回条目；返回 [{title, link, published, summary}]。

    非 RSS 的三种（GitHub 本周新仓 / GitHub 主题搜索 / 牛客搜索）解析出 0 条
    直接算失败——免得页面显示「成功 · 0 条」这种最坑的假成功。
    """
    if kind == "github_new":
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
        base = url.split("?", 1)[0]
        full = (
            f"{base}?q={quote(f'created:>{since}')}"
            f"&sort=stars&order=desc&per_page={PER_SOURCE_LIMIT}"
        )
        rows = _parse_github_search(_read_url(full))
    elif kind == "github_search":
        rows = _parse_github_search(_read_url(url))
    elif kind == "nowcoder":
        # 牛客的服务端渲染时有时无（实测 6 次里 3 次拿到只有 5KB 的空壳页）；
        # 空壳页重试一两次通常就有结果，所以给 3 次机会、每次稍等。
        rows = []
        for attempt in range(5):
            rows = _parse_nowcoder(_read_url(url))
            if rows:
                break
            if attempt < 4:
                time.sleep(0.5)
    else:
        return parse_feed(_read_url(url), base_url=url)
    if not rows:
        raise ValueError("源返回了内容，但解析出 0 条")
    return rows


def _off_payload(error: str) -> dict:
    """离线模式也照样给出每个源的状态，页面才能说清「不是源挂了，是没联网」。"""
    return {
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "off",
        "sources": [
            {
                "name": source.get("name", ""),
                "url": source.get("url", ""),
                "ok": False,
                "count": 0,
                "error": error,
            }
            for source in load_sources()
        ],
        "items": [],
        "raw_count": 0,
        "candidate_count": 0,
        "sent_to_model": 0,
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """让 urllib 不自动跟跳转，把 Location 交回给 _read_url 逐跳校验。

    默认的 urlopen 会自动跟随 30x；如果只校验第一跳，一个公网地址 302 到
    `http://127.0.0.1:5000/` 就能绕过全部 SSRF 防护。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_REDIRECT_CODES = (301, 302, 303, 307, 308)


def _open_once(url: str):
    """发一次请求，返回 (response, redirect_location)。

    30x 不自动跟随：返回 Location 字符串；非跳转响应返回 (response, None)。
    单独成函数是为了让测试可以替换网络层，专注验证跳转校验。
    """
    request = urllib.request.Request(
        url,
        headers={
            # 默认 python-urllib UA 会被不少站点直接 403；如实标明是谁在抓。
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        response = opener.open(request, timeout=FETCH_TIMEOUT)
    except urllib.error.HTTPError as exc:
        if exc.code in _REDIRECT_CODES:
            return None, exc.headers.get("Location")
        raise
    return response, None


def _read_url(url: str) -> bytes:
    """GET 并最多读 2 MB；重定向手动逐跳校验，最多 3 跳。

    抓取与试抓共用，保证超时、上限与 SSRF 判定不会两套口径。
    """
    current = str(url or "").strip()
    error = _validate_url(current)
    if error:
        raise ValueError(error)

    for hop in range(MAX_REDIRECTS + 1):
        response, location = _open_once(current)
        if location:
            if hop >= MAX_REDIRECTS:
                raise ValueError(f"跳转超过 {MAX_REDIRECTS} 次，已停止")
            next_url = urljoin(current, str(location).strip())
            redirect_error = _validate_url(next_url)
            if redirect_error:
                # 不把内网地址原样回显给页面，避免变成探测内网的回声通道。
                raise ValueError(f"跳转被拒绝：{redirect_error}")
            current = next_url
            continue
        if response is None:
            raise ValueError("跳转响应缺少目标地址")
        with response:
            return response.read(MAX_BYTES)
    raise ValueError("跳转次数过多，已停止")


def _fetch_one(name: str, url: str, kind: str = "rss") -> tuple[dict, list[dict]]:
    """抓一个源。所有异常都变成该源的 error，绝不影响其他源。"""
    try:
        rows = _fetch_rows(url, kind)[:PER_SOURCE_LIMIT]
        for row in rows:
            row["source"] = name
        return {
            "name": name,
            "url": url,
            "ok": True,
            "count": len(rows),
            "error": "",
        }, rows
    except Exception as exc:  # noqa: BLE001 —— 单源失败只记录，不让其他源跟着失败
        message = f"{type(exc).__name__}: {exc}"
        return {
            "name": name,
            "url": url,
            "ok": False,
            "count": 0,
            "error": message[:300],
        }, []


def fetch_all(with_network: bool = True, timeout: float | None = None) -> dict:
    """抓所有源并解析，整个阶段受 wall-clock 上限约束。

    with_network=False 用于断网演练/离线测试：不发任何请求，但保留源清单，
    让页面能明确显示「这次没有联网」，而不是看起来像所有源都挂了。

    为什么不用 ThreadPoolExecutor：它的 shutdown(wait=True) 会等所有线程，
    一旦某个 DNS/连接卡住，采集阶段就跟着卡到单请求超时之外。这里用守护
    线程 + 队列，到点就返回，没回来的源标「超时」，阶段照常进入筛选。
    守护线程可以继续在后台结束，但它只做读取，不写任何状态。
    """
    # 演示模式：不进入网络层，读快照并模拟 1.2 秒采集耗时。
    # 放在 with_network 判断之前：即使调用方显式要求联网，演示实例也不出站。
    if getattr(config, "DEMO_MODE", False):
        demo_service.pause(demo_service.DEMO_COLLECT_SECONDS)
        return demo_service.fetched_payload()

    if not with_network:
        return _off_payload("这次没有联网")

    sources = load_sources()
    limit = COLLECT_TIMEOUT if timeout is None else max(0.0, float(timeout))
    finished: dict[int, tuple[dict, list[dict]]] = {}
    inbox: queue.Queue = queue.Queue()

    def worker(index: int, source: dict) -> None:
        try:
            inbox.put(
                (
                    index,
                    _fetch_one(
                        source["name"],
                        source["url"],
                        source.get("kind") or "rss",
                    ),
                )
            )
        except BaseException as exc:  # noqa: BLE001 —— 线程里的异常必须变成该源状态
            inbox.put(
                (
                    index,
                    (
                        {
                            "name": source.get("name", ""),
                            "url": source.get("url", ""),
                            "ok": False,
                            "count": 0,
                            "error": f"{type(exc).__name__}: {exc}"[:300],
                        },
                        [],
                    ),
                )
            )

    for index, source in enumerate(sources):
        threading.Thread(
            target=worker,
            args=(index, source),
            name=f"intel-fetch-{index}",
            daemon=True,
        ).start()

    deadline = time.monotonic() + limit
    for _ in range(len(sources)):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            index, payload = inbox.get(timeout=remaining)
        except queue.Empty:
            break
        finished[index] = payload

    stats: list[dict] = []
    items: list[dict] = []
    timed_out = 0
    # 按配置顺序输出，页面上的源顺序不会因为谁先返回而抖动。
    for index, source in enumerate(sources):
        payload = finished.get(index)
        if payload is None:
            timed_out += 1
            stats.append(
                {
                    "name": source.get("name", ""),
                    "url": source.get("url", ""),
                    "ok": False,
                    "count": 0,
                    "error": f"超时：采集阶段超过 {limit:g} 秒未抓完",
                    "timed_out": True,
                }
            )
            continue
        stat, rows = payload
        stats.append(stat)
        items.extend(rows)

    return {
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "live",
        "sources": stats,
        "items": items,
        "timed_out": timed_out,
        "timeout_s": limit,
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
        "最多 6 条，每条用一句中文说明「和求职者有什么关系」（不超过 40 个字），"
        "并从这些固定主题里挑一个：校招政策 / 简历面试 / 行业岗位 / 薪资就业 / 公司招聘。"
        "另外写一条「今日速览」：不超过 200 字（最多 3 句），概括今天最值得关注的"
        "3~5 件事，只说候选里有的，不编造。不要编造链接或标题。只输出 JSON，不要解释。"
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
        '{"brief":"今日速览","items":[{"index":1,"why":"一句话","theme":"校招政策"}]}。'
        "index 必须是上面候选条目的编号，theme 必须是那五个主题之一；"
        '没有合适的条目就输出 {"brief":"","items":[]}。'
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
    theme = " ".join(str(entry.get("theme") or "").split())
    if theme not in THEMES:
        # 模型没给/给了不认识的：用规则兜底，归不上就留空（周报里算「其他」）。
        theme = theme_by_rules(base or {})
    if not title or not link or not _is_safe_link(link):
        return None
    return {"title": title, "link": link, "source": source, "why": why, "theme": theme}


def summarize(candidates: list[dict]) -> tuple[list[dict], str, str]:
    """取前 TOP_BEFORE_LLM 条，一次模型调用压成 ≤ SUMMARY_COUNT 条 + 一段「今日速览」。

    返回 (summaries, brief, error)。模型失败/无 Key/JSON 不合法一律返回空列表 +
    空 brief + 原因，不抛异常——情报是参考项，不能因为它把启动线程或页面带崩。
    """
    # 演示模式：摘要直接取快照里的 6 条，模拟 2.2 秒筛选耗时。
    # 刻意在做「有没有候选」判断之前返回：演示不需要真的把候选送进模型。
    if getattr(config, "DEMO_MODE", False):
        demo_service.pause(demo_service.DEMO_FILTER_SECONDS)
        return demo_service.summaries(), demo_service.brief(), ""

    pool = [
        item
        for item in (candidates or [])[:TOP_BEFORE_LLM]
        if isinstance(item, dict) and item.get("title") and item.get("link")
    ]
    if not pool:
        return [], "", "没有候选条目"

    system, user = _summary_prompt(pool)
    try:
        raw = llm.chat(
            system,
            user,
            json_mode=True,
            max_tokens=1500,
            temperature=0.3,
        )
    except llm.LLMError as exc:
        kind = getattr(exc, "kind", "error")
        return [], "", f"{kind}: {exc}"
    except Exception as exc:  # noqa: BLE001 —— 模型层任何异常都降级，不向上抛
        return [], "", f"{type(exc).__name__}: {exc}"

    parsed = llm.extract_json(raw)
    brief = ""
    if isinstance(parsed, dict):
        entries = parsed.get("items")
        brief = " ".join(str(parsed.get("brief") or "").split())[:300]
        # 模型有时会把「今日速览：」也写进来；页面自己会加这个标题，去掉避免重复
        brief = re.sub(r"^\s*今日速览\s*[:：]\s*", "", brief)
    elif isinstance(parsed, list):
        entries = parsed
    else:
        entries = None
    if not isinstance(entries, list):
        return [], "", "模型返回的不是可解析的 JSON 列表"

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
        return [], "", "模型没有返回可用的条目（JSON 结构不符合预期）"
    return summaries, brief, ""


# ---------- 缓存与每日刷新 ----------


def _read_cache() -> dict | None:
    # 与 refresh/save_cache 共用 _REFRESH_LOCK：流水线 filter 正在写缓存时，
    # 页面读到的必须是整份新旧之一，不能两套判断各读半截。
    with _REFRESH_LOCK:
        data = jsonfile.read_json(_cache_path(), None)
    return data if isinstance(data, dict) else None


def _is_today(data: dict) -> bool:
    return str(data.get("fetched_at") or "").startswith(time.strftime("%Y-%m-%d"))


def cached() -> dict | None:
    """读今天的缓存；没有或不是今天返回 None。

    演示模式不看日期、也不读真实缓存：快照的 fetched_at 是固定历史时间，
    用「今天」判断会让演示在第二天变成空页面。
    """
    if getattr(config, "DEMO_MODE", False):
        return demo_service.cache_payload()
    data = _read_cache()
    if data is None or not _is_today(data):
        return None
    data.setdefault("source_stats", [])
    data.setdefault("items", [])
    data.setdefault("mode", "")
    data.setdefault("error", "")
    data.setdefault("brief", "")
    # 老缓存没有这三个计数；用 None 表示「当时没记」，页面显示 — 而不是 0。
    data.setdefault("raw_count", None)
    data.setdefault("candidate_count", None)
    data.setdefault("sent_to_model", None)
    return data


def stale_cache() -> dict | None:
    """读非今天的旧缓存；页面用它显示「这是旧数据，重抓」。

    演示模式永远有「当前快照」，不存在旧数据提示。
    """
    if getattr(config, "DEMO_MODE", False):
        return None
    data = _read_cache()
    if data is None or _is_today(data):
        return None
    data.setdefault("source_stats", [])
    data.setdefault("items", [])
    data.setdefault("mode", "")
    data.setdefault("error", "")
    data.setdefault("brief", "")
    data.setdefault("raw_count", None)
    data.setdefault("candidate_count", None)
    data.setdefault("sent_to_model", None)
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


def save_cache(payload: dict) -> None:
    """把一次完整的采集/筛选结果写成当天缓存。

    为什么单独暴露：流水线要把「采集」与「筛选」拆成两个状态节点自己编排，
    但最终仍必须落同一份缓存，否则 /__dev/intel 与工单页读到的还是上一次的
    数据，拓扑图和明细页会互相矛盾。写失败不抛——缓存只决定下次是否重抓，
    不能反过来把这次已经成功的筛选变成失败。

    写操作与 intel.refresh() 共用 _REFRESH_LOCK（RLock，refresh 持锁时再调用
    这里也不会死锁）：两个线程同时写同一天缓存时，后写的不能覆盖前写的判断。
    """
    # 演示模式不写真实缓存：否则一场演示会把本机当天的真实情报覆盖成快照，
    # 下次正常模式打开 /__dev/intel 会看到「快照数据」却以为是真实抓取。
    if getattr(config, "DEMO_MODE", False):
        return
    with _REFRESH_LOCK:
        try:
            jsonfile.write_json_atomic(_cache_path(), payload)
        except Exception:  # noqa: BLE001 —— 磁盘/权限问题只影响下次是否重抓
            return
        # 当天的情报也按天留一份（长期留存，周报用）；同一天多条取最后一条。
        try:
            from services import intel_history

            intel_history.record(payload)
        except Exception:  # noqa: BLE001 —— 历史留存失败不影响这次这次结果
            pass


def refresh(force: bool = False) -> dict:
    """当天缓存优先；force=True 才重抓。

    返回值固定为 {ok, fetched_at, source_stats, items, error, mode}：
    - mode=live    模型摘要成功（或无需降级）
    - mode=fallback 模型失败，用规则 top 6 顶上（why 为空）
    - mode=off     没有联网

    DEV_MODE 为假时直接返回，不读缓存也不写缓存——普通用户不该因为开发者端
    功能多出一个文件，更不该有任何出站请求。
    """
    # 演示模式在 config 里隐含开发者端；这里写成“或”是为了不依赖那个隐含关系，
    # 单独打开 DEMO_MODE 时也能走到下面的快照分支（测试会这样单独打开）。
    if not (getattr(config, "DEV_MODE", False) or getattr(config, "DEMO_MODE", False)):
        return {
            "ok": False,
            "fetched_at": "",
            "source_stats": [],
            "items": [],
            "error": "开发者端未开启，不抓取行业信息。",
            "mode": "off",
        }

    # 演示模式：走与正常模式相同的「采集 → 筛选」两段，但两段都只读快照。
    # 这样 /__dev/intel 的「重新抓取」按钮也能演示，而且耗时固定为 3.4 秒；
    # 不写缓存（save_cache 在上面的演示分支里是 no-op）。
    if getattr(config, "DEMO_MODE", False):
        with _REFRESH_LOCK:
            fetch_all()  # 模拟 1.2 秒采集；返回值不用，计数取自快照
            summaries, brief, _model_error = summarize([])  # 模拟 2.2 秒筛选
            payload = demo_service.cache_payload(summaries)
            payload["brief"] = brief
            return payload

    with _REFRESH_LOCK:
        if not force:
            current = cached()
            if current is not None:
                return current

        fetched = fetch_all()
        # 候选数是「去重 + 规则排序后」的条数，和源站返回的原始条数不是一回事。
        # 流水线拓扑要把 采集 → 筛选 的口径分开显示，所以两个数都存下来。
        raw_count = len(fetched.get("items") or [])
        candidates = score(fetched.get("items") or [])
        candidate_count = len(candidates)
        sent_to_model = min(candidate_count, TOP_BEFORE_LLM)

        summaries: list[dict] = []
        model_error = ""
        brief = ""
        mode = fetched.get("mode") or "live"
        if candidates:
            summaries, brief, model_error = summarize(candidates)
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
                        "theme": theme_by_rules(item),
                    }
                    for item in candidates[:SUMMARY_COUNT]
                ]
                mode = "fallback"
                brief = ""

        error = _collect_error(fetched, candidates, model_error)
        payload = {
            "ok": bool(summaries),
            "fetched_at": fetched.get("fetched_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            "source_stats": fetched.get("sources") or [],
            "items": summaries,
            "brief": brief,
            "error": error,
            "mode": mode,
            "raw_count": raw_count,
            "candidate_count": candidate_count,
            "sent_to_model": sent_to_model,
        }
        save_cache(payload)
        return payload
