# -*- coding: utf-8 -*-
r"""本机数据文件路径。

默认目录与 config.py 保持一致：%USERPROFILE%\.zhitu_ai\。
测试/演示可用环境变量 ZT_DATA_DIR 整体改到临时目录——这样跑测试不会
碰用户真实的面试记录或分数轨迹。
"""
import os

import config


def data_dir() -> str:
    """返回数据目录（不存在时创建）。

    ZT_DATA_DIR 优先于 USERPROFILE：它是显式覆盖，主要用于自动化测试；
    空字符串按「未设置」处理，避免测试里清空变量时反而得到空路径。
    """
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        d = override
    else:
        home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        d = os.path.join(home, "." + config.APP_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def history_path() -> str:
    """面试复盘记录（有内容）的绝对路径。"""
    return os.path.join(data_dir(), "history.json")


def trail_path() -> str:
    """分数轨迹（只有分数/时间/岗位）的绝对路径。"""
    return os.path.join(data_dir(), "trail.json")


def pilot_files_path() -> str:
    """试点导入文件台账（只记 sha256 与结果，不存文件原文）。"""
    return os.path.join(data_dir(), "pilot_files.json")


def pilot_events_path() -> str:
    """合并后的外部事件（JSON Lines；不含本机 self 事件）。"""
    return os.path.join(data_dir(), "pilot_events.jsonl")
