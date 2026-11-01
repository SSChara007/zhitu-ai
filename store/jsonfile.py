# -*- coding: utf-8 -*-
"""本机 JSON 文件的读写原语。

读取策略与历史实现一致：文件不存在、没有权限、写了一半、根类型不对，
一律由调用方拿到 default——页面不能因为一个统计文件损坏而 500。
写入策略是「先写 .tmp 再 os.replace」：进程中断最多留下临时文件，
不会让正式文件变成半截 JSON。
"""
import json
import os


def read_json(path: str, default):
    """读取 JSON；任何异常（含内容损坏）都返回 default。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path: str, data) -> None:
    """原子写入 JSON：先落同目录临时文件，再替换正式文件。"""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)
