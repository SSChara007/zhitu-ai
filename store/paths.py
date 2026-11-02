# -*- coding: utf-8 -*-
r"""本机数据文件路径。

默认目录与 config.py 保持一致：%USERPROFILE%\.zhitu_ai\。
测试/演示可用环境变量 ZT_DATA_DIR 整体改到临时目录——这样跑测试不会
碰用户真实的面试记录或分数轨迹。
"""
import os

import config

# 报告目录覆盖：测试/演示把它指到临时目录；生产不设置。
# 名称只在这里定义一次，web/opc.py 与 services/pipeline_run.py 都从这里取。
REPORTS_DIR_ENV = "ZT_OPC_REPORTS_DIR"


def _base_data_dir() -> str:
    """只算路径、不创建目录。

    为什么拆出来：读报告时两个目录都可能不存在，此时应该按空处理，
    不能因为「读了一下」就顺手在用户目录里建目录。
    """
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        return override
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(home, "." + config.APP_DIR_NAME)


def data_dir() -> str:
    """返回数据目录（不存在时创建）。

    ZT_DATA_DIR 优先于 USERPROFILE：它是显式覆盖，主要用于自动化测试；
    空字符串按「未设置」处理，避免测试里清空变量时反而得到空路径。
    """
    d = _base_data_dir()
    os.makedirs(d, exist_ok=True)
    return d


def reports_dir(create: bool = True) -> str:
    """报告/工单目录（可写目录）。

    为什么默认放在 ~/.zhitu_ai/opc_reports 而不是资源目录：PyInstaller
    onefile 下 config.resource_path() 指向临时解包目录，进程退出即清空；
    工单写进去重启就没了。打包进 exe 的 opc_reports/ 只作为只读历史，
    真正的写入统一落在这里。

    create=False 供「只读列表」使用：目录不存在时不要让一次读操作产生副作用。
    """
    override = os.environ.get(REPORTS_DIR_ENV)
    d = override or os.path.join(_base_data_dir(), "opc_reports")
    if create:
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
