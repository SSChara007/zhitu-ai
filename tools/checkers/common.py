# -*- coding: utf-8 -*-
"""检查器共用的小工具：定位本机数据目录、读文件、生成复现命令。"""
import json
import os
from pathlib import Path

import config


def data_dir() -> Path:
    """本机数据目录，与 store.paths.data_dir()/runlog 同一套覆盖规则。

    这里不创建目录：检查器是只读的，连目录都不该因为「看了一眼」而出现。
    """
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        return Path(override)
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return Path(home) / ("." + config.APP_DIR_NAME)


def read_text(path: Path) -> str:
    """读 UTF-8 文本；读不到返回空串（一个坏文件不能拖垮整张工单）。"""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def read_json(path: Path):
    """读 JSON，返回 (data, error)。error 是可读原因，成功时为空串。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), ""
    except FileNotFoundError:
        return None, "文件不存在"
    except json.JSONDecodeError as exc:
        return None, f"JSON 解析失败：第 {exc.lineno} 行：{exc.msg}"
    except OSError as exc:
        return None, f"读取失败：{exc}"
    except Exception as exc:  # noqa: BLE001 —— 检查器必须返回原因而不是抛异常
        return None, f"{type(exc).__name__}: {exc}"


def rel(path: Path, root: Path) -> str:
    """相对仓库根目录的斜杠路径，方便页面/工单里直接点。"""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return str(path).replace("\\", "/")


def verify_command(module: str) -> str:
    """生成一条能直接粘贴执行的复现命令（只重跑这一项检查器）。"""
    inner = (
        f"from tools.checkers import {module}; "
        f"from pathlib import Path; print({module}.run(Path('.')))"
    )
    return f'python -c "{inner}"'
