# -*- coding: utf-8 -*-
"""「每天自动跑」：用 Windows 任务计划登记两条触发（登录时 + 每天 08:00）。

为什么不自己起常驻进程：这个应用平时不一定开着。登录时触发 + 每天 08:00
兜底 + 程序内部「今天跑过没有」的去重，最省事也最可靠：
  - 早上开机登录 → 跑一次；
  - 一天重启多次 → 只跑第一次；
  - 一直不关机 → 08:00 兜底再跑（当天没跑过才跑）；
  - 08:00 关机 → 下次开机登录触发补跑。

状态记在 %USERPROFILE%\\.zhitu_ai\\autorun.json（页面只读这个文件，避免每次
渲染都去跑 schtasks）；真正的开关动作由本模块执行 schtasks。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import config  # noqa: F401 —— 让路径解析跟着 ZT_DATA_DIR 走
from store import jsonfile, paths

TASK_LOGON = "ZhituAI-RunOnLogon"
TASK_DAILY = "ZhituAI-Daily0800"
DAILY_TIME = "08:00"


def state_path() -> str:
    return os.path.join(paths.data_dir(), "autorun.json")


def _write_state(data: dict) -> None:
    try:
        jsonfile.write_json_atomic(state_path(), data)
    except Exception:  # noqa: BLE001 —— 状态写不上不改变「任务是否已注册」的事实
        pass


def _run(*args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["schtasks", *args],
            capture_output=True,
            timeout=20,
        )
    except Exception as exc:  # noqa: BLE001
        return 1, f"{type(exc).__name__}: {exc}"
    raw = (proc.stdout or b"") + (proc.stderr or b"")
    if os.name == "nt":
        text = raw.decode("mbcs", "replace")
    else:
        text = raw.decode("utf-8", "replace")
    return proc.returncode, text.strip()


def command() -> str:
    """任务计划要跑的命令：当前 exe（或 python + app.py）带 --run-once --dev。"""
    if getattr(sys, "frozen", False):
        parts = [sys.executable]
    else:
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        entry = os.path.join(repo, "app.py")
        launcher = sys.executable
        if os.name == "nt":
            # 用 pythonw 免得登录时闪一个黑窗口
            candidate = os.path.join(os.path.dirname(launcher), "pythonw.exe")
            if os.path.isfile(candidate):
                launcher = candidate
        parts = [launcher, entry]
    return " ".join(f'"{part}"' if " " in part else part for part in parts + ["--run-once", "--dev"])


def status() -> dict:
    data = jsonfile.read_json(state_path(), {})
    if not isinstance(data, dict):
        data = {}
    return {
        "enabled": bool(data.get("enabled")),
        "supported": os.name == "nt",
        "command": str(data.get("command") or ""),
        "error": str(data.get("error") or ""),
        "at": str(data.get("at") or ""),
    }


def enable() -> tuple[bool, str]:
    """注册两条任务计划（登录时 + 每天 08:00）。失败时把 schtasks 的原话带回来。"""
    if os.name != "nt":
        return False, "整点自动跑只在 Windows 上支持；其它系统可以手动点「立即重跑」。"
    cmd = command()
    steps = (
        (TASK_LOGON, ["/Create", "/F", "/TN", TASK_LOGON, "/TR", cmd, "/SC", "ONLOGON"]),
        (
            TASK_DAILY,
            [
                "/Create", "/F", "/TN", TASK_DAILY, "/TR", cmd,
                "/SC", "DAILY", "/ST", DAILY_TIME,
            ],
        ),
    )
    for name, args in steps:
        code, output = _run(*args)
        if code != 0:
            _write_state(
                {"enabled": False, "command": cmd, "error": f"{name}: {output[:200]}"}
            )
            return False, f"注册任务计划失败（{name}）：{output[:160]}"
    _write_state(
        {
            "enabled": True,
            "command": cmd,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "error": "",
        }
    )
    return True, (
        "已开启：登录时 + 每天 08:00 各触发一次；程序内部保证一天只跑一次"
        "（今天已经跑过就跳过）。"
    )


def disable() -> tuple[bool, str]:
    if os.name != "nt":
        return False, "整点自动跑只在 Windows 上支持。"
    for name in (TASK_LOGON, TASK_DAILY):
        _run("/Delete", "/TN", name, "/F")
    _write_state({"enabled": False, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    return True, "已关闭每天自动跑（任务计划里的两条已删除）。"
