# -*- coding: utf-8 -*-
"""本机 JSON 文件的读写原语。

读取策略与历史实现一致：文件不存在、没有权限、写了一半、根类型不对，
一律由调用方拿到 default——页面不能因为一个统计文件损坏而 500。
写入策略是「先写 .tmp 再 os.replace」：进程中断最多留下临时文件，
不会让正式文件变成半截 JSON。
"""
import json
import os
import tempfile


def read_json(path: str, default):
    """读取 JSON；任何异常（含内容损坏）都返回 default。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path: str, data) -> None:
    """原子写入 JSON：先落同目录临时文件，再替换正式文件。

    临时文件名必须唯一：固定 `path + ".tmp"` 时，两个线程同时写会让一方
    写到一半就被另一方截断，replace 后留下半截 JSON。tempfile.mkstemp 在
    同目录创建唯一文件，os.replace 仍是原子的。
    """
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=parent or "."
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
