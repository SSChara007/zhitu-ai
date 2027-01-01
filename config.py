# -*- coding: utf-8 -*-
"""全局配置：API Key 支持环境变量 或 首次运行弹窗填写后保存在本机。

优先级：
  1. 环境变量 SILICONFLOW_API_KEY（演示/服务器场景）
  2. 本机配置文件（~/.zhitu_ai/config.json，首次运行弹窗填写时写入）
  两种都没有时视为未配置，启动会弹窗让用户填写。
"""
import json
import os
import sys

APP_DIR_NAME = "zhitu_ai"

# 应用版本号：发布/打包/页脚统一从这里取，改版本只改这一处。
APP_VERSION = "3.0.0"


def _env_flag(name: str) -> bool:
    """环境变量开关：只有 1/true/yes（忽略大小写）算开，其它一律算关。"""
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes")


# 演示模式：环境变量 ZT_DEMO 或启动参数 --demo。
# 它隐含开发者端——演示要用控制台，不带 --dev 也应该能打开 /__dev；
# 反过来说，--dev 不会自动变成演示模式（正常开发仍走真实抓取/模型）。
DEMO_MODE = _env_flag("ZT_DEMO") or "--demo" in sys.argv[1:]

# 开发者端总开关：环境变量 ZT_DEV 或启动参数 --dev，二者任一为真即开启；
# --demo 也算（见上）。
# 为什么放在 config 顶层只算一次：门控必须在 import app 之前就确定——app.py 的
# `if config.DEV_MODE: import web.opc` 是「关闭时连模块都不加载」的前提，
# 运行时再改环境变量不应该让一个已经启动的普通实例长出开发者路由。
# --run-once 是给 Windows 任务计划用的无窗口入口：它就跑一次开发者端的
# 整条流水线，所以也算开发者端（但不打开网页、不监听端口）。
DEV_MODE = (
    _env_flag("ZT_DEV")
    or "--dev" in sys.argv[1:]
    or "--run-once" in sys.argv[1:]
    or DEMO_MODE
)


def _config_file() -> str:
    r"""用户配置目录：%USERPROFILE%\.zhitu_ai\config.json（仅本机，可手动删除）。

    ZT_DATA_DIR 一旦设置，配置也跟着走：一个环境变量管住"这台机器上的所有落盘"，
    才不会出现"数据在临时目录、配置却写进了真实用户目录"这种半隔离——
    真实发生过：一次模拟把别人的 API Key 清掉了。
    """
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        os.makedirs(override, exist_ok=True)
        return os.path.join(override, "config.json")
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    d = os.path.join(home, ".zhitu_ai")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "config.json")


def guess_provider_by_key(key: str) -> str:
    """按 Key 的形状猜它属于哪家；猜不出来返回空串。

    DeepSeek 官网的 Key 形如 sk- + 32 位十六进制（实测 35 字符）；
    硅基流动的 Key 更长、字母大小写混合。这不是密码学判断，只是让
    0 基础用户少做一道选择题——猜错时界面上可以一键改。
    """
    value = (key or "").strip()
    if not value.lower().startswith("sk-"):
        return ""
    body = value[3:]
    if len(body) == 32 and all(c in "0123456789abcdefABCDEF" for c in body):
        return "deepseek"
    return ""


def save_api_key(
    key: str,
    provider: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> bool:
    """保存 API Key 到本机配置文件（仅存本机，不写入源码/云端）。

    provider 可选：网页表单会同时提交「Key 是哪家申请的」。为什么必须一起存：
    resolve_provider 在没有显式 provider 时默认走 siliconflow，用户粘贴的
    DeepSeek 官网 Key 会被发到硅基流动，表现为「Key 明明有效却 401」。
    provider 不传（None/空串）时保持原值不动，兼容旧的单参数调用。
    非法 provider 忽略并保留原值——宁可不改，也不要把配置写成无法解析的值。

    base_url/model 只对 provider="custom" 有意义：其它平台的官方端点由
    PROVIDER_DEFAULTS 决定，传进来也不采信（避免调用方把请求串到别家）。
    custom 缺地址/模型或地址不是 http(s) 时返回 False 且不写盘——先校验再动
    config，保证一次失败的保存不会把用户原来能用的配置改坏。

    返回 True 表示已写入（或保持原服务商并写入 Key）；False 表示没有写入。
    """
    key = (key or "").strip()
    if not key:
        return False

    provider = (provider or "").strip().lower()
    custom_base = (base_url or "").strip()
    custom_model = (model or "").strip()
    if provider == "custom":
        # custom 没有可回退的官方端点：缺一个字段，保存了也发不出请求。
        # 在这里直接拒绝而不是"存一半"，否则首页会显示已配置、每次调用才失败。
        if not custom_base or not custom_model:
            return False
        # 只接受带协议的地址：用户常把域名当 URL 填，缺协议时 openai SDK
        # 会给出难以理解的报错，不如保存前就说清楚。
        scheme = custom_base.lower()
        if not (scheme.startswith("http://") or scheme.startswith("https://")):
            return False

    cfg = {}
    try:
        with open(_config_file(), "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    cfg["api_key"] = key
    # 记录"这把 Key 是用户在界面上填的"：只有这种情况才压过环境变量，
    # 否则配置里遗留的旧 Key 会盖掉机器上正确的环境变量（有测试锁着这条）。
    cfg["api_key_source"] = "ui"
    # 用户重新填了 Key：之前那次「重置」的意图作废，环境变量回落恢复。
    cfg.pop("api_key_reset", None)
    if provider:
        if provider == "custom":
            cfg["provider"] = "custom"
            # custom 的地址/模型就是用户这次填的那一份；必须和 Key 一起写，
            # 否则 resolve_provider 无法判断"这把 Key 该发到哪里"。
            cfg["base_url"] = custom_base
            cfg["model"] = custom_model
        elif provider in PROVIDER_DEFAULTS:
            cfg["provider"] = provider
            # 端点必须跟着服务商一起换。只写 provider 的话，配置里会留着上一家的
            # base_url，而 resolve_provider 让 cfg.base_url 优先——结果就是
            # 「选了 DeepSeek，请求却发到硅基流动」，症状是 Key 明明有效却 401。
            cfg["base_url"] = PROVIDER_DEFAULTS[provider]["base_url"]
            cfg["model"] = PROVIDER_DEFAULTS[provider]["model"]
        # else: 非法值忽略，cfg["provider"] 保持原值（可能本来就没有）
    return _write_config(cfg)


def clear_api_key() -> bool:
    """删除本机保存的 API Key（用于「重置 API Key」入口）。返回是否确实删除过。

    写盘失败必须返回 False：以前 except 后仍 return True，用户看到「已重置」，
    但明文 Key 还留在 config.json 里——既误导用户，也留下安全隐患。
    """
    path = _config_file()
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    # 配置里没有 Key 不代表"不用重置"：Key 可能来自环境变量，用户点重置
    # 的意思就是"不要再用了"。这种情况下也要写下 api_key_reset 标记，
    # 否则会走到"没删掉，请手动删除 config.json"——而那个文件里根本没有 Key。
    cfg.pop("api_key", None)
    # 只删文件里的 Key 不够：机器上如果还留着 DEEPSEEK_API_KEY 环境变量，
    # 下一次解析会立刻回落到它，首页继续显示「已配置」，用户看到的现象就是
    # 「点了重置，什么都没发生，也没有输入框」。
    cfg["api_key_reset"] = True
    return _write_config(cfg)


# ---------- 服务商配置 ----------
# 内置服务商（都是 OpenAI 兼容接口，切换只需选平台 / 环境变量 ZHITU_PROVIDER）：
#   siliconflow —— 硅基流动（默认；免费额度好拿）
#   deepseek    —— DeepSeek 官网（api.deepseek.com）
#   zhipu       —— 智谱 GLM（open.bigmodel.cn）
#   moonshot    —— Kimi / 月之暗面（api.moonshot.cn）
#   dashscope   —— 通义千问（阿里云百炼）
#   custom      —— 任意 OpenAI 兼容平台（地址/模型由用户提供，见 CUSTOM_PRESETS）
# 选择顺序：环境变量 / 本机 config.json 里的 provider → 再看有没有 DEEPSEEK_API_KEY
# 没写 provider 但只有 DEEPSEEK_API_KEY 时，按 deepseek 走（用户装了官网 Key 就该用官网）。
PROVIDER_DEFAULTS = {
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        # 比 V3.2 快 10 倍以上，紧凑输出下单步 3-8s；V3.2/R1 带思考链，单步 40-100s。
        "model": "deepseek-ai/DeepSeek-V3",
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        # flash 是非推理模型，实测单步 5-10s；v4-pro 更强但更慢，交互流程不要用。
        "model": "deepseek-flash",
    },
    # 2027-01-01 新增三家内置（此前只是 custom 的一键预设）：学生换一家用不心疼、
    # 不用记 URL/模型名。模型名沿用 CUSTOM_PRESETS 里那组，避免两处说法不一致。
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    # 任意 OpenAI 兼容平台。地址/模型没有默认值，必须由用户在设置页填写：
    # Key 都是 sk- 开头，无法从字符串判断属于哪家；而"把 Key 依次发给多家
    # 探测"等于泄露密钥，所以这里只接受用户明确给出的端点，绝不猜。
    "custom": {
        "base_url": "",  # 必须由用户提供
        "model": "",
        "name": "其它平台（OpenAI 兼容）",
        "console_url": "",
        "signup_hint": "填服务商给的接口地址与模型名",
    },
}

# 界面上的「一键填好」预设：只给前端用，不写进 config。
# 之所以不塞进 PROVIDER_DEFAULTS：这些不是"内置服务商"（不会出现在主页
# 引导文案里，也不需要单独的环境变量），只是帮用户省掉记 URL/模型名。
CUSTOM_PRESETS = [
    {"key": "moonshot", "name": "Kimi（月之暗面）", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    {"key": "zhipu",    "name": "智谱 GLM",         "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    {"key": "dashscope","name": "通义千问",          "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    {"key": "openai",   "name": "OpenAI",           "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    {"key": "ollama",   "name": "本地 Ollama",       "base_url": "http://127.0.0.1:11434/v1", "model": "llama3.1"},
    {"key": "custom",   "name": "其它（自己填地址）", "base_url": "", "model": ""},
]


def _write_config(cfg: dict) -> bool:
    """原子写 config.json：同目录临时文件 + fsync + os.replace，失败返回 False。

    2027-01-02 干净评审 P2-5：这是唯一存明文 API Key 的文件，以前直接
    open(..., "w") 覆盖——崩溃/被占用时可能留下半截 JSON（下次读到空配置 = Key
    丢失）。store/jsonfile.py 有同类实现，但 store.paths 依赖 config（反向会成环），
    所以这里自备一个最小版本：写临时文件 → os.replace，Windows 上被短暂占用时
    重试几次。
    """
    import tempfile
    import time

    path = _config_file()
    folder = os.path.dirname(path) or "."
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    for _ in range(3):
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=folder)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            return True
        except Exception:  # noqa: BLE001 —— 占用/权限：退避重试
            if tmp:
                try:
                    os.remove(tmp)
                except Exception:  # noqa: BLE001
                    pass
            time.sleep(0.15)
    return False


def _load_local_config() -> dict:
    """读本机 config.json（不存在/损坏时返回空 dict）。"""
    try:
        with open(_config_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_local_key() -> str:
    return (_load_local_config().get("api_key") or "").strip()


def resolve_provider(env: dict, cfg: dict) -> dict:
    """决定这次用哪家服务、用哪个模型。

    纯函数，不碰磁盘、不读环境变量——方便单测。
      env: 形如 os.environ 的映射
      cfg: 本机 config.json 的内容（可为空 dict）

    返回 {provider, key, base_url, model}。
    优先级：显式环境变量 > 本机配置 > 按 provider 的默认值。
    """
    cfg = cfg or {}

    def pick(name: str) -> str:
        return (env.get(name) or "").strip()

    # 用户点过「重置」：环境变量里的 Key 一并忽略，否则重置等于没点。
    # 重新保存 Key 时 save_api_key 会清掉这个标记。
    reset_intent = bool(cfg.get("api_key_reset"))
    sf_env = "" if reset_intent else pick("SILICONFLOW_API_KEY")
    ds_key = "" if reset_intent else pick("DEEPSEEK_API_KEY")
    cfg_key = (cfg.get("api_key") or "").strip()

    provider = (pick("ZHITU_PROVIDER") or (cfg.get("provider") or "")).strip().lower()
    if not provider:
        # 完全没配过时：只有官网 Key 就按官网走，否则用硅基流动
        provider = "deepseek" if (ds_key and not sf_env and not cfg_key) else "siliconflow"
    if provider not in PROVIDER_DEFAULTS:
        provider = "siliconflow"

    # 优先级：界面上明确保存过的 Key > 环境变量。
    # 以前是环境变量优先，导致「在网页里换了 Key 却没生效」——用户看不到任何说法。
    cfg_provider = (cfg.get("provider") or "").strip().lower()
    ui_saved = cfg_key and str(cfg.get("api_key_source") or "") == "ui"
    if ui_saved and cfg_provider == provider:
        # 用户在界面上明确填的 Key（且就是存给这一家的）：这是最新意图，压过环境变量。
        key = cfg_key
    elif provider == "custom":
        # 自定义平台没有自己的环境变量，只认配置里和它一起保存的 Key。
        # 绝不能回落到 SILICONFLOW_API_KEY / DEEPSEEK_API_KEY：那两个是内置
        # 服务商的凭据，套到这个端点等于把 A 家的 Key 发给 B 家。
        key = cfg_key
    elif provider == "siliconflow" or provider == "deepseek":
        # 两家历史内置：环境变量优先。配置里那把 Key 只在「配置的 provider 就是这家
        # （或旧配置没写 provider）」时才可用——2027-01-02 评审 P1-1：以前
        # siliconflow 分支会回退 cfg_key 或 ds_key、deepseek 分支回退 cfg_key，
        # 环境变量选了 A 家、配置存的是 B 家 Key 时会把 B 家 Key 发给 A 家。
        if provider == "siliconflow":
            key = sf_env or (cfg_key if cfg_provider in ("", "siliconflow") else "")
        else:
            key = ds_key or (cfg_key if cfg_provider in ("", "deepseek") else "")
    else:
        # 2027-01-01 新增内置（zhipu / moonshot / dashscope）：没有历史环境变量，
        # 只认「明确存给这一家的 Key」（或旧配置没有 provider 字段时那把）。
        # 绝不能把另一家的 Key 发过去——会 401，还可能把用户的密钥泄露给第三方。
        key = cfg_key if cfg_provider in ("", provider) else ""

    defaults = PROVIDER_DEFAULTS[provider]
    cfg_base_raw = (cfg.get("base_url") or "").strip()
    cfg_model_raw = (cfg.get("model") or "").strip()

    if provider == "custom":
        # 只有配置里明确保存过 provider=custom，base_url/model 才是「用户给这个
        # 平台填的」。env 把 provider 拨到 custom、配置却还是内置服务商时，
        # 那一对端点属于别家——按未配置处理，绝不拿它冒充 custom 的地址。
        if cfg_provider != "custom":
            return {"provider": provider, "key": "", "base_url": "", "model": ""}
        # custom 的地址/模型只能来自用户保存的那一份。env 里的 SILICONFLOW_*
        # 属于内置服务商，不能拿来覆盖，否则「选了 Kimi 却发到硅基流动」。
        base_url = cfg_base_raw
        model = cfg_model_raw
        if not (base_url and model):
            # 地址或模型缺失时视为未配置：否则会拿空 base_url 建客户端，
            # 用户看到的是一个 SDK 内部异常，而不是「请填写地址」的提示。
            key = ""
        return {"provider": provider, "key": key, "base_url": base_url, "model": model}

    # 配置里的 base_url/model 只有在「它确实属于当前服务商」时才采信。
    # 否则沿用旧配置会把请求发到另一家（历史上就是靠这条串味的）。
    # 配置里的端点什么时候采信：
    #   · provider 与当前一致 → 采信（正常路径）
    #   · 没有 provider，但地址不是"另一家的官方端点" → 采信（自定义代理/自建网关仍可用）
    #   · 没有 provider，且地址正是另一家的官方端点 → 忽略（否则 Key 会被发到那一家）
    # custom 在上面单独返回，不受这条规则影响：它的地址本来就不属于任何一家
    # 官方端点，正是这条规则想保护、而非想误伤的"别家"。
    points_at_other_vendor = any(
        other != provider and defaults_other["base_url"] == cfg_base_raw
        for other, defaults_other in PROVIDER_DEFAULTS.items()
    )
    # 即使 provider 写对了，端点若指向"另一家的官方地址"也照样丢弃：
    # 这正是事故里的组合（provider=deepseek，base_url 却还是硅基流动）。
    keep_cfg_endpoint = bool(cfg_base_raw) and not points_at_other_vendor and (
        cfg_provider == provider or not cfg_provider
    )
    cfg_base = cfg_base_raw if keep_cfg_endpoint else ""
    cfg_model = cfg_model_raw if keep_cfg_endpoint else ""
    base_url = pick("SILICONFLOW_BASE_URL") or cfg_base or defaults["base_url"]
    model = pick("SILICONFLOW_MODEL") or cfg_model or defaults["model"]

    return {"provider": provider, "key": key, "base_url": base_url, "model": model}


_RESOLVED = resolve_provider(dict(os.environ), _load_local_config())

# 变量名沿用 SILICONFLOW_*（历史原因）：llm.py 等调用方不用改。
SILICONFLOW_API_KEY = _RESOLVED["key"]
SILICONFLOW_BASE_URL = _RESOLVED["base_url"]
MODEL_NAME = _RESOLVED["model"]
PROVIDER = _RESOLVED["provider"]

# 服务商对外展示文案（引导卡片 / check_api_key 共用一份，避免两处说法不一致）。
_PROVIDER_DISPLAY = {
    "deepseek": {
        "key": "deepseek",
        "name": "DeepSeek 官网",
        "console_url": "https://platform.deepseek.com/api_keys",
        "signup_hint": "登录后点「创建 API Key」，复制 sk- 开头的那串",
    },
    "siliconflow": {
        "key": "siliconflow",
        "name": "硅基流动",
        "console_url": "https://cloud.siliconflow.cn/account/ak",
        "signup_hint": "登录后在「API 密钥」里新建一个",
    },
    # 2027-01-01 新增三家内置：控制台地址是申请 Key 的地方，文案必须对得上，
    # 否则用户照着卡片去别处申请（填进去必然 401）。自定义端点仍走 custom。
    "zhipu": {
        "key": "zhipu",
        "name": "智谱 GLM",
        "console_url": "https://open.bigmodel.cn/usercenter/apikeys",
        "signup_hint": "登录后在「API 密钥」里新建一个",
    },
    "moonshot": {
        "key": "moonshot",
        "name": "Kimi（月之暗面）",
        "console_url": "https://platform.moonshot.cn/console/api-keys",
        "signup_hint": "登录后在「API Key 管理」里新建一个",
    },
    "dashscope": {
        "key": "dashscope",
        "name": "通义千问",
        "console_url": "https://bailian.console.aliyun.com/?apiKey=1",
        "signup_hint": "登录阿里云百炼，在「API-KEY」页面创建",
    },
    "custom": {
        "key": "custom",
        "name": "其它平台（OpenAI 兼容）",
        # custom 没有统一控制台：不同平台的申请入口不同，这里留空，
        # 首页引导卡片会跳过它，由用户按所选平台自己去申请。
        "console_url": "",
        "signup_hint": "填服务商给的接口地址与模型名",
    },
}


def provider_info(provider: str | None = None) -> dict:
    """返回当前服务商对用户展示的信息：{key, name, console_url, signup_hint}。

    provider 省略时读模块级 PROVIDER（网页保存 Key 后 reload_api_key 会更新它）。
    未知值按 siliconflow 回退——与 resolve_provider 的回退规则保持一致。
    返回副本，调用方修改不会污染模块状态。
    """
    name = (provider or PROVIDER or "").strip().lower()
    return dict(_PROVIDER_DISPLAY.get(name, _PROVIDER_DISPLAY["siliconflow"]))


# ---------- 会话配置 ----------
# 内存会话过期时间（秒）
SESSION_TTL_SECONDS = 30 * 60

# ---------- LLM 调用参数 ----------
# 2027-01-01 审核修复：统一超时预算。实测同类调用 11~27 秒，45 秒留了余量；
# 重试 3 次（含首次）→ 单次 chat 最坏约 3×45+4.5s≈140 秒；评估外层再重试一次
# → 最坏 ~280 秒，正好落在 thinking.MAX_TASK_SECONDS 的看门狗预算内。
LLM_TIMEOUT_SECONDS = 45
LLM_MAX_RETRIES = 3

# ---------- 打包环境 ----------
def resource_path(relative: str) -> str:
    """在 PyInstaller 打包后也能定位静态资源路径。

    打包运行时资源在 sys._MEIPASS 临时目录；源码运行时直接用项目根目录。
    """
    import sys

    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, relative)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative)


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包环境里。

    onefile 模式下 sys._MEIPASS 是临时解包目录，进程退出即清空；任何用户
    编辑都不能写在那里，必须落到 user_data_dir()。
    """
    return bool(getattr(sys, "frozen", False) or getattr(sys, "_MEIPASS", None))


def user_data_dir() -> str:
    """本机持久数据目录（只算路径，不创建）。

    ZT_DATA_DIR 优先（测试/演示统一隔离点）；否则 ~/.zhitu_ai。
    与 store.paths._base_data_dir 同一口径，但不反向依赖 store 层。
    """
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        return override
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(home, "." + APP_DIR_NAME)


def knowledge_base_read_path(filename: str) -> str:
    """知识库文件的读取路径：用户目录优先，打包内置文件兜底。

    源码运行时仍然只读仓库里的 knowledge_base/（行为不变）；打包后才启用
    「持久目录优先」——用户在应用内编辑过的文件写在 user_data_dir()，下次
    启动还能读到，而没编辑过的仍取 exe 内置版本。
    """
    if is_frozen():
        candidate = os.path.join(user_data_dir(), "knowledge_base", filename)
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(resource_path("knowledge_base"), filename)


def knowledge_base_write_path(filename: str) -> str:
    """知识库文件的写入路径。

    打包环境必须写持久目录：写 sys._MEIPASS 的话，onefile 退出即清理，
    用户编辑（以及备份恢复）下一次启动就消失。源码运行保持写仓库。
    """
    if is_frozen():
        return os.path.join(user_data_dir(), "knowledge_base", filename)
    return os.path.join(resource_path("knowledge_base"), filename)


def reload_api_key() -> str:
    """重新读取服务商配置（网页端保存 Key 后调用），使新 Key 立即生效。

    与启动时用同一套规则（resolve_provider），避免"界面上填了 Key 却还走旧配置"。
    """
    global SILICONFLOW_API_KEY, SILICONFLOW_BASE_URL, MODEL_NAME, PROVIDER
    resolved = resolve_provider(dict(os.environ), _load_local_config())
    SILICONFLOW_API_KEY = resolved["key"]
    SILICONFLOW_BASE_URL = resolved["base_url"]
    MODEL_NAME = resolved["model"]
    PROVIDER = resolved["provider"]
    return SILICONFLOW_API_KEY


def check_api_key() -> tuple[bool, str]:
    """检查 API Key 是否已配置。返回 (是否可用, 提示信息)。"""
    if not SILICONFLOW_API_KEY:
        if PROVIDER == "custom":
            # custom 没有统一控制台地址，不能套用下面的模板（console_url 为空，
            # 会生成「请打开其它平台（）」这种没法照做的提示）。
            return False, (
                "尚未配置 AI 服务 API Key。\n"
                "你选择的是「其它平台（OpenAI 兼容）」：请在设置里填写接口地址和模型名"
                "（也可以先点 Kimi / 智谱 / 通义 等预设自动填好），再粘贴该平台申请的 Key。"
            )
        # 文案统一取自 provider_info()：首页引导卡片和这里说的必须是同一家服务商，
        # 否则用户会照着提示去申请另一家的 Key（填进来必然 401）。
        info = provider_info()
        # 说清"回哪去填"，而不是甩一串控制台说明：用户此刻在功能页里，
        # 第一反应是"我要点哪里"，不是"这家服务商的注册流程是什么"。
        hint = (
            "还没有配置 AI 服务，所以这一步做不了。\n"
            "回到首页粘贴一把 API Key 就能用（DeepSeek 官网、硅基流动会自动识别；"
            "智谱 GLM / Kimi / 通义千问 在首页下方「换平台」里选一下）。\n"
            f"没有 Key 的话，{info['name']} 可以免费申请：{info['console_url']}\n"
            "想先看看效果：打开「示例体验」页（/example），不用 Key。"
        )
        return False, hint
    return True, ""
