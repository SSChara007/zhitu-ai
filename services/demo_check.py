# -*- coding: utf-8 -*-
"""开演自检：上场前 30 秒，一次把所有"现场会让你下不来台"的东西检查完。

为什么要单独一个模块：现有 preflight 是给"日常开发"看的（每次页面渲染都算一遍），
它只做静态判断；而这里要回答的是"现在能不能上台"，所以多了两件它不做的事：
真发一次模型请求、检查演示快照在不在。

原则：**宁可报红，不要假绿。** 每一项都写清"红了会怎样、怎么修"。
"""
from __future__ import annotations

import os
import time

import config


def _ok(key, label, detail, hint=""):
    return {"key": key, "label": label, "level": "ok", "detail": detail, "hint": hint}


def _bad(key, label, detail, hint=""):
    return {"key": key, "label": label, "level": "bad", "detail": detail, "hint": hint}


def _warn(key, label, detail, hint=""):
    return {"key": key, "label": label, "level": "warn", "detail": detail, "hint": hint}


def check_demo_mode() -> dict:
    """演示模式：快照数据 + 演示脚本页都依赖它。"""
    if getattr(config, "DEMO_MODE", False):
        return _ok("demo", "演示模式", "已开启（采集/筛选用快照）")
    return _warn(
        "demo", "演示模式", "没开：采集会真的联网，现场可能慢或失败",
        "用 职途AI.exe --dev --demo 启动（或设置 ZT_DEMO=1）",
    )


def check_port() -> dict:
    """端口：演示脚本里的链接都按 5000 写的。"""
    port = str(getattr(config, "PORT", "") or os.environ.get("ZT_PORT") or "5000")
    if port == "5000":
        return _ok("port", "端口", "5000（与演示脚本里的地址一致）")
    return _warn(
        "port", "端口", f"当前 {port}，和脚本里写的 5000 不一致",
        "关掉占用 5000 的程序后重启，或现场按实际端口念",
    )


def check_snapshot() -> dict:
    """演示快照：采集/筛选走它，缺了采集就要真联网。"""
    root = config.resource_path("demo/snapshot")
    needed = ("intel_cache.json", "runlog.jsonl")
    missing = [n for n in needed if not os.path.exists(os.path.join(root, n))]
    if not missing:
        return _ok("snapshot", "演示快照", "intel_cache.json / runlog.jsonl 都在")
    return _bad(
        "snapshot", "演示快照", "缺少：" + "、".join(missing),
        f"确认 {root} 下有这两个文件；打包时 demo/ 要一起带上",
    )


def check_dirs() -> dict:
    """数据与报告目录可写：不可写时工单会"看起来没生成"。"""
    from services import preflight

    data_dir = preflight._default_data_dir()
    problems = []
    if not preflight.probe_disk(data_dir):
        problems.append(f"数据目录不可写（{data_dir}）")
    try:
        from store import paths as store_paths

        reports_dir = store_paths.reports_dir()
        if not preflight.probe_disk(reports_dir):
            problems.append(f"报告目录不可写（{reports_dir}）")
    except Exception:  # noqa: BLE001 —— 取不到报告目录就只报数据目录
        pass
    if not problems:
        return _ok("dirs", "目录可写", "数据目录与报告目录都能写")
    return _bad("dirs", "目录可写", "；".join(problems), "换一个有写权限的目录，或关掉只读盘的设置")


def check_kb() -> dict:
    """知识库：三个 JSON 都要读得出来，否则出题会直接失败。"""
    from services import preflight

    docs = preflight.read_kb_docs()
    bad = [name for name, content in (docs or {}).items() if content is None]
    if bad:
        return _bad(
            "kb", "知识库", "读不出来：" + "、".join(bad),
            "到 /kb 页面用备份恢复，别直接保存",
        )
    total = 0
    for content in (docs or {}).values():
        if isinstance(content, dict):
            for value in content.values():
                if isinstance(value, list):
                    total = max(total, len(value))
    return _ok("kb", "知识库", f"三个库都能读（最大一库 {total} 条）")


def check_api_key(verify: bool = True) -> dict:
    """API Key：配了还不够，要真能通。现场第一句话就卡在这里最要命。"""
    if not config.SILICONFLOW_API_KEY:
        return _bad(
            "api_key", "API Key", "没有配置，任何模型调用都会失败",
            "首页粘贴一把 Key，或用 --dev 前的同名环境变量",
        )
    if not verify:
        return _ok("api_key", "API Key", f"已配置（{config.PROVIDER}），未验证连通性")
    started = time.time()
    try:
        from llm import chat

        chat("你是一个连通性检测助手。", "回复：ok", max_tokens=8, temperature=0)
        ms = int((time.time() - started) * 1000)
        return _ok("api_key", "API Key", f"{config.PROVIDER} 连通正常（{ms} ms）")
    except Exception as e:  # noqa: BLE001 —— 任何异常都意味着"现场会失败"
        return _bad(
            "api_key", "API Key", f"连不上：{str(e)[:120]}",
            "检查 Key 是否有效、余额是否足够；换一把 Key 后重跑本页",
        )


def check_workplan(deep: bool = False) -> dict:
    """今天的工单：演示第一拍就是它，必须有内容可看。

    直接看磁盘上的 opc_reports/workplan_*.md——这就是观众在报告页会看到的那份，
    比读内存状态更接近"现场真相"。
    """
    import glob

    try:
        from store import paths as store_paths

        reports = store_paths.reports_dir()
        # 演示模式写的是 demo_workplan_*.md（和真实工单隔离），只认 workplan_* 会漏掉；
        # 而且历史文件也在同目录，必须按「今天」过滤，否则昨天那份会让自检误判为已就绪。
        today = time.strftime("%Y%m%d")
        files = sorted(
            glob.glob(os.path.join(reports, "workplan_%s*.md" % today))
            + glob.glob(os.path.join(reports, "demo_workplan_%s*.md" % today))
        )
    except Exception as e:  # noqa: BLE001
        return _warn("workplan", "今日工单", f"读不到报告目录：{str(e)[:80]}",
                     "到 /__dev/daily 点一次「立即重跑」")
    if not files:
        return _warn(
            "workplan", "今日工单", "还没有生成过",
            "到 /__dev/daily 点一次「立即重跑」，确认有工单可讲",
        )
    latest = files[-1]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(latest)))
    try:
        with open(latest, "r", encoding="utf-8") as fh:
            text = fh.read()
    except Exception:  # noqa: BLE001
        return _warn("workplan", "今日工单", "报告文件读不出来", "重新跑一次工单")
    # 报告里会写"共 N 条"；数不到就只报时间，不编数字
    import re

    m = re.search(r"共\s*(\d+)\s*条", text)
    if m:
        issues = int(m.group(1))
        if issues == 0:
            return _warn(
                "workplan", "今日工单", f"最近一次（{when}）是 0 条问题",
                "0 条意味着演示第一拍没有东西可看：先确认 README 里的数字是否真的过时",
            )
        return _ok("workplan", "今日工单", f"最近一次（{when}）{issues} 条问题")
    return _ok("workplan", "今日工单", f"最近一次（{when}）已生成")


def check_feedback() -> dict:
    """反馈池：有没有可以现场演示「分析反馈」的样本。

    这一项是 warn 而不是 bad：没有样本只代表演示少一个亮点，
    不影响产品本身能不能跑。真正要拦的是"有样本但分析必失败"
    （没配 Key 时 api_key 那一项已经会报）。
    """
    try:
        from store import feedback

        pending = feedback.pending_analysis()
        blocking = feedback.blocking_bugs()
    except Exception as exc:  # noqa: BLE001
        return _warn("feedback", "反馈池", f"读不出来：{type(exc).__name__}", "检查数据目录权限")

    if pending:
        return _ok(
            "feedback", "反馈池",
            f"待分析 {len(pending)} 条（可按「分析反馈」现场演示）；当前阻塞 {len(blocking)} 条",
        )
    if blocking:
        return _warn(
            "feedback", "反馈池",
            f"有 {len(blocking)} 条阻塞反馈会进工单，但没有待分析的样本",
            "想演示「分析反馈」的话，先在产品页提一条",
        )
    # 池子里有记录、只是都处理完了，跟"空池子"是两回事：
    # 前者说明链路跑通过，后者说明没东西可演示。原来的文案把两者说成一样。
    total = len([row for row in feedback.list_items()])
    if total:
        return _ok(
            "feedback", "反馈池",
            f"池子里 {total} 条，都处理完了（没有待分析的）；想再演示一次就新提一条",
        )
    return _warn(
        "feedback", "反馈池",
        "池子是空的：演示「反馈 → 分析 → 进工单」这条链路会没东西可点",
        "演示前在产品页页脚提一条 bug（比如「上传后按钮一直转圈」），到控制台按一次分析",
    )


CHECKS = (
    ("demo", check_demo_mode),
    ("api_key", check_api_key),
    ("snapshot", check_snapshot),
    ("workplan", check_workplan),
    ("kb", check_kb),
    ("dirs", check_dirs),
    ("port", check_port),
    ("feedback", check_feedback),
)


def run_all(verify_key: bool = True) -> dict:
    """跑完整自检，返回 {items, verdict, bad, warn}。"""
    items = []
    for key, fn in CHECKS:
        try:
            if key == "api_key":
                items.append(fn(verify=verify_key))
            else:
                items.append(fn())
        except Exception as e:  # noqa: BLE001 —— 单项失败不能整页崩
            items.append(_bad(key, key, f"检查本身出错：{type(e).__name__}: {str(e)[:100]}"))
    bad = [i for i in items if i["level"] == "bad"]
    warn = [i for i in items if i["level"] == "warn"]
    if bad:
        verdict = f"先别上台：{len(bad)} 项必须先解决"
    elif warn:
        verdict = f"可以上台，但有 {len(warn)} 项建议先看看"
    else:
        verdict = "可以开始演示"
    return {"items": items, "verdict": verdict, "bad": len(bad), "warn": len(warn)}
