# -*- coding: utf-8 -*-
"""硅基流动 SiliconFlow API 统一封装。

所有 LLM 调用都经过这里：统一超时、重试、错误归一化为用户可读中文提示。
兼容 openai SDK 1.x / 2.x / 3.x（用最低公共接口 chat.completions.create）。
"""
import json
import re
import time

import config
from services import runlog

# 统一错误类型：给前端展示可读信息
class LLMError(Exception):
    def __init__(self, message: str, kind: str = "error", *, detail: str = ""):
        super().__init__(message)
        self.kind = kind  # "no_key" | "auth" | "quota" | "network" | "timeout" | "error"
        # detail 只给运行账本用：kind 表达「怎么失败」，detail 进一步区分
        # 空响应 / JSON 截断（两者在 kind 上都是 error，但排查方式完全不同）。
        self.detail = detail


_client = None
_client_version = None


def _openai_client(api_key: str, base_url: str, timeout):
    """按显式参数构造一个客户端（不进全局缓存）。

    探测连接需要「这一次的 Key/地址/模型」，不能借用进程级缓存客户端；单独构造
    也避免探测期间影响其它请求正在使用的全局客户端。
    """
    try:
        from openai import OpenAI, __version__

        global _client_version
        _client_version = __version__
        return OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
    except Exception as e:
        raise LLMError(f"初始化 AI 客户端失败：{e}", kind="error")


def _get_client():
    """惰性创建 OpenAI 客户端，兼容不同 SDK 版本。"""
    global _client
    if _client is not None:
        return _client

    ok, msg = config.check_api_key()
    if not ok:
        raise LLMError(msg, kind="no_key")

    _client = _openai_client(
        config.SILICONFLOW_API_KEY,
        config.SILICONFLOW_BASE_URL,
        config.LLM_TIMEOUT_SECONDS,
    )
    return _client


def _saved_key_exists() -> bool:
    """本机是否已经保存过一把 Key（决定 401 文案要不要提"重置"）。"""
    try:
        return bool(config.SILICONFLOW_API_KEY)
    except Exception:  # noqa: BLE001 —— 只是选文案，不能因此报错
        return False


def _provider_hint(provider: str | None = None, base_url: str | None = None) -> str:
    """报错文案里该说哪家服务商（避免在 DeepSeek 环境里让人去查硅基流动）。

    provider/base_url 显式传入时以它们为准：连接探测可能在「别的服务商」上失败，
    文案必须说对用户刚填的那一家，而不是当前保存的配置。
    custom 没有统一展示名（可能是 Kimi/智谱/自建网关），用接口主机名代替：
    用户看到 "api.moonshot.cn 说这个 Key 无效" 才知道刚才连的是哪一家。
    """
    try:
        provider = (provider or getattr(config, "PROVIDER", "") or "").strip().lower()
        if provider == "custom":
            from urllib.parse import urlsplit

            url = base_url if base_url is not None else getattr(config, "SILICONFLOW_BASE_URL", "")
            host = urlsplit(url or "").netloc
            return host or "自定义平台"
        # 2027-01-02 审核修复：以前只特判 deepseek，其余一律说成「硅基流动」——
        # 智谱 / Kimi / 通义的 Key 401 时文案会把用户指到别家。名称表统一取自
        # config.provider_info()（未知值回退硅基流动，与解析规则一致）。
        return config.provider_info(provider)["name"]
    except Exception:
        return "AI 服务"


def _normalize_error(
    e: Exception,
    *,
    provider: str | None = None,
    base_url: str | None = None,
) -> LLMError:
    """把 SDK 抛出的异常归一化为可读中文提示。

    provider/base_url 只影响文案里的服务商/主机名；不传时沿用全局配置
    （普通调用行为完全不变）。
    """
    msg = str(e)
    m = re.search(r"key", msg, re.I)
    if "401" in msg or ("invalid" in msg and "key" in msg) or (m and ("incorrect" in msg or "invalid" in msg)):
        return LLMError(
            f"{_provider_hint(provider, base_url)} 说这个 Key 无效。"
            "先检查有没有复制完整；如果 Key 是另一家的，换一个再试。"
            # 只有本机已经保存过 Key 时才提"重置"：没有保存过时用户面前就是
            # 输入框，让他去点重置反而指错方向（这个坑踩过一次）。
            + ("（右上角「重置 API Key」可以换成新的）" if _saved_key_exists() else ""),
            kind="auth",
        )
    if "402" in msg or "insufficient" in msg or "quota" in msg or "余额" in msg or "credit" in msg.lower():
        return LLMError(
            f"{_provider_hint(provider, base_url)} 账户余额不足或额度已用完，请充值后重试。",
            kind="quota",
        )
    if "404" in msg and ("model" in msg or "Model" in msg):
        # custom 的模型名是用户手填的，不该让他去翻 config 里的变量名。
        effective_provider = provider or getattr(config, "PROVIDER", "")
        target = "接口地址或模型名" if effective_provider == "custom" else "config 中的 MODEL_NAME"
        return LLMError(f"请求的模型名称不可用，请检查{target}。", kind="error")
    if "timeout" in msg.lower() or "timed out" in msg.lower():
        return LLMError("AI 响应超时，请稍后重试。", kind="timeout")
    if any(k in msg.lower() for k in ["network", "connection", "dns", "ssl", "proxy", "getaddrinfo"]):
        return LLMError("网络连接失败，请检查网络后重试。", kind="network")
    return LLMError(f"AI 服务调用失败：{msg[:200]}", kind="error")


def _parse_content(raw: str):
    """兼容 openai 1.x(str) 与 2.x/3.x(object 含 content/refusal)。"""
    if isinstance(raw, str):
        return raw
    if raw is not None and hasattr(raw, "content"):
        if raw.refusal:
            return raw.refusal
        return raw.content or ""
    return str(raw)


def _elapsed_ms(started: float) -> int:
    """本次调用的墙钟耗时（毫秒）。只给账本用，不参与业务判断。"""
    return max(0, round((time.perf_counter() - started) * 1000))


def _retry_note(retries: int) -> str:
    """账本备注：只在真的发生预算翻倍时写，正常一次过留空。"""
    return f"重试 {retries} 次" if retries else ""


def chat(
    system: str,
    user: str,
    *,
    json_mode: bool = False,
    max_tokens: int = 1024,
    temperature: float = 0.4,
    override: dict | None = None,
) -> str:
    """统一的 LLM 调用入口。

    Args:
        system: 系统提示词（角色 + 输出格式铁律）
        user: 用户内容（简历/JD/问题等）
        json_mode: 是否强制 JSON 输出
        max_tokens: 输出上限
        temperature: 采样温度（诊断/评估类低一些更稳定）
        override: 可选的「只用于这一次调用」的参数（api_key / base_url / model /
            timeout / retries / provider）。连接探测走这条路径，不再改写模块级
            config——否则探测窗口内别的请求会误用探测用的 Key，探测结束时还会
            把用户刚保存的新 Key 恢复成旧值。不传时行为与以前完全一致。

    Returns:
        模型生成的文本。json_mode=True 时可能返回包在 ```json 代码块中的文本，
        由调用方自行解析剥离。

    运行账本：调用方用 `with runlog.action("diagnose"):` 包住，这里就能拿到动作名；
    一次调用只记一行（含预算翻倍重试的次数）。
    """
    started = time.perf_counter()
    action_name = runlog.current_action() or "llm"
    retries = 0
    try:
        if override:
            # 每次探测单独构造客户端；不调用 reset_client()，全局缓存客户端
            # 与其它线程正在进行的调用不受影响。
            api_key = str(override.get("api_key") or "")
            if not api_key:
                ok, msg = config.check_api_key()
                raise LLMError(msg or "尚未配置 AI 服务 API Key。", kind="no_key")
            base_url = str(override.get("base_url") or config.SILICONFLOW_BASE_URL or "")
            model_name = str(override.get("model") or config.MODEL_NAME or "")
            timeout = override.get("timeout")
            if timeout is None:
                timeout = config.LLM_TIMEOUT_SECONDS
            retry_budget = override.get("retries")
            retry_budget = config.LLM_MAX_RETRIES if retry_budget is None else retry_budget
            retry_budget = max(1, int(retry_budget))
            client = _openai_client(api_key, base_url, timeout)
        else:
            client = _get_client()
            model_name = config.MODEL_NAME
            retry_budget = config.LLM_MAX_RETRIES

        override_provider = (override or {}).get("provider")
        override_base_url = (override or {}).get("base_url")

        kwargs = dict(
            model=model_name,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        last_err = None
        attempt = 0
        while True:
            try:
                resp = client.chat.completions.create(**kwargs)
                text = _parse_content(resp.choices[0].message)
                budget = kwargs.get("max_tokens", 0)

                # 两种情况都是"输出预算不够"，翻倍重试，最多到 4000：
                #   1) 空响应：实测 DeepSeek 官网 deepseek-flash 在 max_tokens=700 时
                #      对诊断提示词直接返回空串（同样提示词 1600 才出结果）。
                #   2) JSON 被截断：结尾没有 } 或 ]，解析必然失败（长报告最容易踩）。
                empty = not (text or "").strip()
                # 有些模型在 json_mode 下仍会带 ```json 围栏；extract_json 兼容它，
                # 截断判定也要先剥围栏，否则合法输出会被当成截断白花预算（2027-01-02）。
                body = _strip_code_fence(text)
                truncated = bool(json_mode and text) and not body.endswith(("}", "]"))
                if (empty or truncated) and budget < 4000:
                    last_err = RuntimeError("模型输出被截断或为空（输出预算不足）")
                    kwargs["max_tokens"] = min(budget * 2 or 2000, 4000)
                    retries += 1
                    # 预算翻倍是「输出不够」，不是瞬时失败：不消耗网络重试次数
                    # （2027-01-01：否则把重试次数从 4 调成 3 后，700→1400→2800
                    # 就到顶了，预算永远翻不到 4000）。
                    continue

                if empty:
                    raise LLMError(
                        "AI 没有返回内容，请重试；若反复出现，请把 SILICONFLOW_MODEL 换成更快的模型。",
                        kind="error",
                        detail="empty",
                    )
                if truncated:
                    # 预算已经到顶仍被截断：这段 JSON 调用方一定解析不了，按失败上报，
                    # 不再把半截文本当成成功（账本里也能直接看出是 truncated 而不是 shape）。
                    raise LLMError(
                        "AI 输出被截断（内容超长），请重试或缩短输入。",
                        kind="error",
                        detail="truncated",
                    )
                runlog.record(
                    action_name,
                    duration_ms=_elapsed_ms(started),
                    ok=True,
                    note=_retry_note(retries),
                )
                return text
            except LLMError:
                raise  # 我们自己的错误直接抛出
            except Exception as e:
                last_err = e
                # 对端明确拒绝（鉴权 / 余额 / 参数 / 地址/模型）重试没有意义，直接抛出：
                # 以前只认字符串里的 "401"，其它 4xx 会白白重试到预算用完。
                status = getattr(e, "status_code", None)
                if status in (400, 401, 402, 403, 404) or "401" in str(e):
                    raise _normalize_error(
                        e, provider=override_provider, base_url=override_base_url
                    )
                attempt += 1
                if attempt >= retry_budget:
                    raise _normalize_error(
                        last_err, provider=override_provider, base_url=override_base_url
                    )
                time.sleep(1.5 * attempt)
    except LLMError as e:
        # 失败也记一行：error_kind 从 LLMError 的 kind/detail 与文案收敛，
        # 账本只留分类，不留模型返回的正文。
        runlog.record(
            action_name,
            duration_ms=_elapsed_ms(started),
            ok=False,
            error_kind=runlog.error_kind_for(e),
            note=_retry_note(retries),
        )
        raise
    except Exception:
        runlog.record(
            action_name,
            duration_ms=_elapsed_ms(started),
            ok=False,
            error_kind="other",
            note=_retry_note(retries),
        )
        raise

def reset_client():
    """清空缓存的 OpenAI 客户端（更换/重置 API Key 后调用，使新 Key 立即生效）。"""
    global _client, _client_version
    _client = None
    _client_version = None


def chat_stream(system: str, user: str, *, max_tokens: int = 800, temperature: float = 0.4):
    """流式调用：边生成边 yield 文本块（给 SSE 用）。

    和 chat() 的区别只有「怎么送出去」：chat() 等完整结果再返回，chat_stream()
    每收到一块就抛给调用方，所以首字延迟从「整段生成完」降到「第一块到达」。

    注意：流式不做「空响应翻倍重试」——一旦已经吐字出去就没法重来。所以调用方
    要给足预算（这里默认 800），并且自己处理异常（抛 LLMError）。

    运行账本：在 finally 里记一行。调用方提前停止消费/关闭生成器时也会记，
    此时 ok=True——流已经开始且没有抛错，按「这次调用没失败」处理。
    """
    started = time.perf_counter()
    action_name = runlog.current_action() or "llm"
    ok = True
    error_kind = ""
    try:
        client = _get_client()
        stream = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        for chunk in stream:
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            piece = getattr(delta, "content", None) if delta is not None else None
            if piece:
                yield piece
    except LLMError as e:
        ok = False
        error_kind = runlog.error_kind_for(e)
        raise
    except GeneratorExit:
        # 2027-01-01 审核修复：调用方提前停止消费 / 关闭生成器（用户关页面、跳走），
        # 这次流没有跑完——账本记 aborted，别把它算成一次成功的模型调用。
        ok = False
        error_kind = "aborted"
        raise
    except Exception as exc:  # 网络/鉴权/超时统一归一化
        ok = False
        err = _normalize_error(exc)
        error_kind = runlog.error_kind_for(err)
        raise err
    finally:
        runlog.record(
            action_name,
            duration_ms=_elapsed_ms(started),
            ok=ok,
            error_kind=error_kind,
        )


# ---------- 公共工具：JSON 兜底解析 ----------

def _strip_code_fence(text: str) -> str:
    """去掉 ```json ... ``` / ``` ... ``` 围栏（只用于截断判定，不改返回值）。"""
    value = (text or "").strip()
    if not value.startswith("```"):
        return value
    lines = value.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return value


def extract_json(text: str):
    """从模型输出中解析 JSON。优先直接解析，其次剥离 ```json 代码块，
    最后用正则截取第一个 { ... } 平衡块。失败返回 None。"""
    if not text:
        return None

    def _try_parse(s):
        try:
            return json.loads(s)
        except Exception:
            return None

    # 1) 直接解析
    r = _try_parse(text.strip())
    if r is not None:
        return r

    # 2) 剥离 ```json ``` 代码块
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if m:
        r = _try_parse(m.group(1).strip())
        if r is not None:
            return r

    # 3) 找第一个 { 与匹配的 }（平衡括号，容忍嵌套）
    start = text.find("{")
    if start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    r = _try_parse(text[start : i + 1])
                    if r is not None:
                        return r
    return None
