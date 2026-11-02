# -*- coding: utf-8 -*-
"""调用变慢/失败率升高：从运行账本最近 20 次真实调用里看趋势。

只统计非缓存命中：缓存命中的 duration_ms 恒为 0，混进来会把 p90 拉低，
让「模型越来越慢」看起来像没事。阈值取 p90 > 15s 或失败率 > 20%——
15s 是用户还能接受单步等待的上限，20% 意味着五次里就有一次要重试。
"""
import json
from pathlib import Path

from .common import data_dir, verify_command

import config

NAME = "slow_calls"
TITLE = "模型调用慢/失败率高"
PRIORITY = "P1"

RECENT_CALLS = 20
# 样本太少时 p90 就是"最慢那一次"，冷启动一次 16s 就会天天报警——
# 所以少于这个条数直接不判定，避免噪声变成常驻工单。
MIN_SAMPLES = 5
P90_LIMIT_MS = 15_000
FAILURE_LIMIT = 0.20


def _recent_calls(path: Path) -> list[dict]:
    """读最近 RECENT_CALLS 条非缓存调用；坏行逐行跳过。"""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    calls: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or row.get("cache_hit"):
            continue
        calls.append(row)
    return calls[-RECENT_CALLS:]


def _p90(values: list[int]) -> int:
    """最朴素的分位数：排序后按位置取，不做插值（与 pilot 汇总口径一致）。"""
    ordered = sorted(values)
    return ordered[int(round((len(ordered) - 1) * 0.9))]


def run(root: Path) -> list[dict]:
    # 走 services.runlog.load()：它在演示模式下会读快照，保证同一份数据每次结论一致。
    # 直接读 data_dir()/runlog.jsonl 会绕过演示模式，导致"演示时告警时有时无"。
    from services import runlog as runlog_service

    if getattr(config, "DEMO_MODE", False):
        raw = runlog_service.load(limit=RECENT_CALLS * 4)
        calls = [
            {"duration_ms": r.get("duration_ms"), "ok": r.get("ok"), "cache_hit": r.get("cache_hit")}
            for r in raw
            if not r.get("cache_hit")
        ][-RECENT_CALLS:]
    else:
        path = data_dir() / "runlog.jsonl"
        calls = _recent_calls(path)
    if len(calls) < MIN_SAMPLES:
        # 样本不足就不下结论：1 条 16 秒的冷启动不代表"模型变慢了"。
        # 但也不能返回空列表假装"检查过了没问题"——那会给出错误的安心感，
        # 所以显式声明"这次没判定"，页面上会显示成灰色的"未判定"。
        return {"items": [], "skipped": f"只有 {len(calls)} 条调用记录，少于 {MIN_SAMPLES} 条，这次不判定"}

    durations = [max(0, int(row.get("duration_ms") or 0)) for row in calls]
    failures = sum(1 for row in calls if row.get("ok") is False)
    p90 = _p90(durations)
    failure_rate = failures / len(calls)

    if p90 <= P90_LIMIT_MS and failure_rate <= FAILURE_LIMIT:
        return []

    reasons = []
    if p90 > P90_LIMIT_MS:
        reasons.append(f"p90 {p90 / 1000:.1f}s > {P90_LIMIT_MS / 1000:.0f}s")
    if failure_rate > FAILURE_LIMIT:
        reasons.append(
            f"失败率 {failure_rate:.0%}（{failures}/{len(calls)}）> "
            f"{FAILURE_LIMIT:.0%}"
        )
    return [
        {
            "title": "最近调用超过性能/稳定性阈值",
            "detail": (
                f"最近 {len(calls)} 次调用（已排除缓存命中）："
                + "；".join(reasons)
                + f"；最慢一次 {max(durations) / 1000:.1f}s。"
            ),
            "files": [str(path)],
            "verify": verify_command(NAME),
        }
    ]
