# -*- coding: utf-8 -*-
"""全局配置：API Key 支持环境变量 或 首次运行弹窗填写后保存在本机。

优先级：
  1. 环境变量 SILICONFLOW_API_KEY（演示/服务器场景）
  2. 本机配置文件（~/.zhitu_ai/config.json，首次运行弹窗填写时写入）
  两种都没有时视为未配置，启动会弹窗让用户填写。
"""
import json
import os

APP_DIR_NAME = "zhitu_ai"

# 应用版本号：发布/打包/页脚统一从这里取，改版本只改这一处。
APP_VERSION = "3.0.0"


def _config_file() -> str:
    r"""用户配置目录：%USERPROFILE%\.zhitu_ai\config.json（仅本机，可手动删除）。"""
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    d = os.path.join(home, ".zhitu_ai")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "config.json")


def _load_local_key() -> str:
    try:
        with open(_config_file(), "r", encoding="utf-8") as f:
            return (json.load(f) or {}).get("api_key", "").strip()
    except Exception:
        return ""


def save_api_key(key: str) -> None:
    """保存 API Key 到本机配置文件（仅存本机，不写入源码/云端）。"""
    key = (key or "").strip()
    if not key:
        return
    cfg = {}
    try:
        with open(_config_file(), "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    cfg["api_key"] = key
    with open(_config_file(), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def clear_api_key() -> bool:
    """删除本机保存的 API Key（用于「重置 API Key」入口）。返回是否确实删除过。"""
    path = _config_file()
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    if not cfg.get("api_key"):
        return False
    cfg.pop("api_key", None)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return True


# ---------- 硅基流动 SiliconFlow 配置 ----------
# 读取优先级：环境变量 > 本机配置文件（首次弹窗保存的 Key）
SILICONFLOW_API_KEY = os.environ.get("SILICONFLOW_API_KEY", "").strip() or _load_local_key()

# base_url 可被环境变量覆盖（便于演示时切换 provider）
SILICONFLOW_BASE_URL = os.environ.get("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1")

# 默认模型：DeepSeek-V3（比 V3.2 快 10 倍以上，紧凑输出下单步 3-8s，保证全流程 30s 内）
# ⚠️ 不要换成 DeepSeek-V3.2/R1 等推理模型——带思考链，单步 40-100s，验收会超时。
MODEL_NAME = os.environ.get("SILICONFLOW_MODEL", "deepseek-ai/DeepSeek-V3")

# ---------- 会话配置 ----------
# 内存会话过期时间（秒）
SESSION_TTL_SECONDS = 30 * 60

# ---------- LLM 调用参数 ----------
LLM_TIMEOUT_SECONDS = 60
LLM_MAX_RETRIES = 4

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


def reload_api_key() -> str:
    """重新读取 API Key（网页端配置保存后调用），使新 Key 立即生效。"""
    global SILICONFLOW_API_KEY
    SILICONFLOW_API_KEY = os.environ.get("SILICONFLOW_API_KEY", "").strip() or _load_local_key()
    return SILICONFLOW_API_KEY


def check_api_key() -> tuple[bool, str]:
    """检查 API Key 是否已配置。返回 (是否可用, 提示信息)。"""
    if not SILICONFLOW_API_KEY:
        return (
            False,
            "尚未配置 AI 服务 API Key。\n"
            "请先在硅基流动控制台 https://cloud.siliconflow.cn/ 获取，"
            "然后点击『设置 API Key』填写。",
        )
    return True, ""
