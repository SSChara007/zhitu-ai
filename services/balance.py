# -*- coding: utf-8 -*-
"""查模型服务商的「还有没有余额 / 额度」——只支持内置的两家：DeepSeek 官网、硅基流动。

为什么不塞进 llm.py：余额接口各家的地址和字段都不一样，不属于 OpenAI 兼容的「聊天」能力。

约束（都是真的会踩的）：
- 地址可以是 custom 填的，所以按 base_url 的主机名认，而不是按 provider id；
- 没网 / 超时 / 接口改版都不能影响首页：查不到就返回 ok=False + 原因，绝不抛；
- 结果在内存里缓存 5 分钟（失败缓存 1 分钟），别每刷一次首页就往外发一次请求；
- 只对同一家的余额接口发请求，Key 不会被发给别家。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from urllib.parse import urlsplit

import config

CACHE_TTL = 300
FAIL_TTL = 60
TIMEOUT = 2.5
LOW_BALANCE = 1.0

_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict]] = {}


def _endpoint(base_url: str) -> tuple[str, str] | None:
    """base_url → (哪家, 余额接口地址)；不是认识的两家就 None。

    主机名必须**恰好相等**（2027-01-01 审核修复）：以前用 `"api.deepseek.com" in low`
    做子串判断，一个自定义地址 `https://api.deepseek.com.evil.example/v1` 也会被认成
    DeepSeek，然后带着用户保存的 Key 去请求它——余额查询成了 Key 外发的口子。
    """
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        return None
    try:
        host = (urlsplit(base).hostname or "").lower()
    except Exception:
        return None
    if host == "api.deepseek.com":
        root = base[:-3] if base.lower().endswith("/v1") else base
        return "deepseek", root + "/user/balance"
    if host == "api.siliconflow.cn":
        return "siliconflow", base + "/user/info"
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """30x 不跟进（2027-01-02 验收修复 P2-3）：urlopen 默认跟随重定向并且会带着
    请求头里的 Authorization —— 一个 302 就能把 Bearer Key 带到别的地址。
    与 services/intel.py 的逐跳校验口径一致：不允许自动跳转。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _get(url: str, key: str, timeout: float) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + str(key),
            "Accept": "application/json",
            "User-Agent": "ZhituAI/3.0 balance-check",
        },
    )
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read(200_000)
    return json.loads(raw.decode("utf-8", "replace"))


def _parse_deepseek(data) -> tuple[float, str] | None:
    if not isinstance(data, dict):
        return None
    infos = data.get("balance_infos")
    if not isinstance(infos, list) or not infos:
        return None
    row = infos[0] if isinstance(infos[0], dict) else {}
    try:
        total = float(row.get("total_balance"))
    except (TypeError, ValueError):
        return None
    currency = str(row.get("currency") or "CNY").upper()
    symbol = "¥" if currency == "CNY" else ("$" if currency == "USD" else currency + " ")
    return total, symbol


def _parse_siliconflow(data) -> tuple[float, str] | None:
    if not isinstance(data, dict):
        return None
    inner = data.get("data")
    if not isinstance(inner, dict):
        return None
    for field in ("totalBalance", "balance"):
        try:
            return float(inner.get(field)), "¥"
        except (TypeError, ValueError):
            continue
    return None


def _line(total: float, symbol: str) -> tuple[str, bool]:
    low = total < LOW_BALANCE
    if total <= 0:
        return f"余额 {symbol}{total:.2f}（已用完，需充值）", True
    if low:
        return f"余额 {symbol}{total:.2f}（偏少）", True
    return f"余额 {symbol}{total:.2f}", False


def check(provider=None, base_url=None, api_key=None, *, force=False, timeout=TIMEOUT) -> dict | None:
    """查一次余额。

    返回 None：没有 Key / 不是认识的两家（自定义地址、其它平台）——界面就别显示余额。
    返回 {"ok": True, "total": 12.3, "symbol": "¥", "line": "余额 ¥12.30", "low": False}
    或 {"ok": False, "line": "余额暂时查不到", "reason": "..."}。
    """
    base_url = base_url if base_url is not None else getattr(config, "SILICONFLOW_BASE_URL", "")
    api_key = api_key if api_key is not None else getattr(config, "SILICONFLOW_API_KEY", "")
    if not api_key:
        return None
    target = _endpoint(base_url)
    if target is None:
        return None
    kind, url = target
    cache_key = "%s|%s|%s" % (kind, base_url, hash(str(api_key)))
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(cache_key)
        if hit and not force:
            ttl = CACHE_TTL if hit[1].get("ok") else FAIL_TTL
            if now - hit[0] < ttl:
                return dict(hit[1])
    try:
        data = _get(url, api_key, timeout)
        parsed = _parse_deepseek(data) if kind == "deepseek" else _parse_siliconflow(data)
        if parsed is None:
            raise ValueError("余额接口返回看不懂")
        total, symbol = parsed
        line, low = _line(total, symbol)
        result = {"ok": True, "total": total, "symbol": symbol, "line": line, "low": low}
    except Exception as exc:  # noqa: BLE001 —— 查余额失败不能影响任何页面
        result = {
            "ok": False,
            "line": "余额暂时查不到",
            "reason": f"{type(exc).__name__}: {exc}"[:120],
        }
    with _LOCK:
        _CACHE[cache_key] = (now, result)
    return dict(result)


def reset_cache() -> None:
    """测试 / 换 Key 后清缓存用。"""
    with _LOCK:
        _CACHE.clear()
