# -*- coding: utf-8 -*-
"""轨迹 / 岗位名小工具（2027-01-01 从 web/common.py 挪到 services）。

为什么挪：`services/flow_actions.py`（同步/异步共用动作）也要记分数轨迹、取岗位名；
services 层不该反向 import web。web/common.py 保留同名 re-export，旧导入路径不变。
"""
from __future__ import annotations

_JOB_PREFIXES = ("岗位名称", "岗位", "职位名称", "职位", "应聘岗位", "目标岗位")


def job_title_from_jd(jd, limit: int = 40) -> str:
    """从 JD 取「岗位名」：通常第一行就是，只截前 limit 字。

    分数轨迹只存岗位标识，不存 JD 正文；跳过开头的空行，避免用户粘贴时
    多带一个换行就记成空岗位。JD 首行常写成「岗位：后端开发实习生」，
    那层标签要剥掉——否则复盘页的列表里会出现「岗位·岗位：后端开发实习生」。

    还有两种脏输入要处理：冒号可能是半角（"职位名称: 数据分析师"），
    首行可能是个项目符号（"- " / "• "），这种不算岗位名，跳过继续找。
    """
    for line in str(jd or "").splitlines():
        line = line.strip()
        # 只有符号没有文字的行（"-"、"•"、"*"）不是岗位名
        if not line or not any(ch.isalnum() for ch in line):
            continue
        for prefix in _JOB_PREFIXES:
            if line.startswith(prefix):
                rest = line[len(prefix):].lstrip()
                if rest[:1] in ("：", ":", " -", "-"):
                    rest = rest[1:] if rest[:1] in ("：", ":") else rest[2:]
                line = rest.strip()
                break
        line = line.lstrip("-•*·▪ \t")     # 去掉残留的项目符号
        if line:
            return line[:limit]
    return ""


def safe_append_trail(kind: str, score, job_title: str = "", **extra) -> None:
    """成功后追加一个分数点；任何异常都吞掉，绝不影响主流程。

    分数轨迹只是成长曲线的底料。磁盘满/无权限/文件被占用时，用户仍然应该
    正常拿到面试报告或诊断结果——统计失败是次要问题，不能让它变成 500。

    **extra 原样转给 store.trail.append（mode / question_count / cache_hit）。
    旧调用不传这些参数也完全不受影响。
    """
    try:
        from store import trail

        trail.append(kind, score, job_title, **extra)
    except Exception:  # noqa: BLE001
        pass
