# -*- coding: utf-8 -*-
r"""演示模式：只读快照 + 固定节奏，让现场演示不依赖场馆网络。

为什么单独成模块：
- intel（采集/筛选）与 pipeline_run（拓扑节点）都要读同一份快照；放在任何
  一边都会让另一边反向 import，形成不必要的耦合。
- 快照路径、模拟耗时、数据形状只在这里定义一次，页面和流水线才不会各读各的。

铁律：
- 只读 demo/snapshot/，不写任何文件；真实工单仍由 pipeline_run 照常落盘。
- 不发起网络请求、不调用模型。
- 快照缺失/损坏时抛 DemoSnapshotError，由调用方转成页面上的明确错误；
  绝不悄悄退回真实抓取——那会在断网的场馆里把 3 秒演示拖成 40 秒。
"""
from __future__ import annotations

import copy
import json
import os
import time

import config

# 采集 1.2s + 筛选 2.2s = 3.4s；自查与工单只读本地，通常再花几十毫秒。
# 整轮落在 3–4 秒，既让观众看清「它在干活」，又不会让人等得不耐烦。
DEMO_COLLECT_SECONDS = 1.2
DEMO_FILTER_SECONDS = 2.2


class DemoSnapshotError(RuntimeError):
    """快照不可用。调用方要把它变成页面上的说明，而不是 500。"""


def snapshot_dir() -> str:
    """快照目录。用 resource_path 是为了打包/源码运行都能定位到同一份文件。"""
    return config.resource_path(os.path.join("demo", "snapshot"))


def _read_json(name: str) -> dict:
    path = os.path.join(snapshot_dir(), name)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise DemoSnapshotError(f"演示快照缺失：{path}") from None
    except Exception as exc:  # noqa: BLE001 —— 坏文件也要给出可读原因
        raise DemoSnapshotError(
            f"演示快照读取失败：{path}（{type(exc).__name__}: {exc}）"
        ) from None
    if not isinstance(data, dict):
        raise DemoSnapshotError(f"演示快照格式不对（应为 JSON 对象）：{path}")
    return data


def load_intel() -> dict:
    """读取行业情报快照，并补齐页面/流水线都会用到的字段。

    返回深拷贝：调用方（页面、流水线）可能给嵌套 dict 加字段，不能互相污染；
    同一进程里反复演示也必须是同一份数据。
    """
    data = _read_json("intel_cache.json")
    data.setdefault("source_stats", [])
    data.setdefault("items", [])
    data.setdefault("raw_count", 0)
    data.setdefault("candidate_count", data.get("raw_count") or 0)
    data.setdefault("sent_to_model", 0)
    data.setdefault("fetched_at", "")
    data.setdefault("mode", "demo")
    if not isinstance(data.get("source_stats"), list):
        raise DemoSnapshotError("演示快照格式不对：source_stats 应为列表")
    if not isinstance(data.get("items"), list):
        raise DemoSnapshotError("演示快照格式不对：items 应为列表")
    return copy.deepcopy(data)


def snapshot_sources() -> list[dict]:
    """快照里记录的源清单。

    演示模式下 load_sources() 改读这里，而不是本机 intel_sources.json：
    否则观众看到的「4 个源」会和页面上实际列出的自定义源对不上。
    """
    sources = []
    for stat in load_intel().get("source_stats") or []:
        if not isinstance(stat, dict):
            continue
        sources.append(
            {
                "name": str(stat.get("name") or ""),
                "url": str(stat.get("url") or ""),
            }
        )
    return sources


def fetched_payload() -> dict:
    """采集阶段的返回形状（对应 intel.fetch_all）。

    items 留空是刻意的：真实 fetch_all 返回的是「原始条目」，而快照只保存了
    6 条摘要和 34 条的计数。演示筛选直接读摘要，不需要伪造 34 条原始条目。
    """
    data = load_intel()
    return {
        "fetched_at": data.get("fetched_at") or "",
        "mode": "snapshot",
        "sources": copy.deepcopy(data.get("source_stats") or []),
        "items": [],
        "raw_count": int(data.get("raw_count") or 0),
        "candidate_count": int(data.get("candidate_count") or 0),
        "sent_to_model": int(data.get("sent_to_model") or 0),
        "snapshot": True,
    }


def summaries() -> list[dict]:
    """快照里的 6 条摘要；筛选阶段原样返回。"""
    return [
        copy.deepcopy(item)
        for item in load_intel().get("items") or []
        if isinstance(item, dict)
    ]


def brief() -> str:
    """演示用的「今日速览」正文（页面自己会加「今日速览：」前缀）。"""
    parts = [
        str(item.get("why") or "").strip()
        for item in load_intel().get("items") or []
        if isinstance(item, dict) and str(item.get("why") or "").strip()
    ][:3]
    return ("；".join(parts) + "。") if parts else ""


def cache_payload(items: list[dict] | None = None) -> dict:
    """快照的「完整情报 payload」，形状与 intel.refresh 的返回值一致。

    fetched_at 保留快照原始时间（需求如此），不改成 now：
    演示要可复现，页面上出现一个每次都在变的抓取时间反而像实时数据。
    mode 固定为 demo，页面据此显示「快照数据」而不是「模型摘要」。
    """
    data = load_intel()
    payload = copy.deepcopy(data)
    payload["items"] = (
        [copy.deepcopy(item) for item in items]
        if items is not None
        else copy.deepcopy(data.get("items") or [])
    )
    payload["source_stats"] = copy.deepcopy(data.get("source_stats") or [])
    payload["ok"] = True
    payload["error"] = ""
    payload["mode"] = "demo"
    return payload


def load_runlog() -> list[dict]:
    """读取演示账本，并把日期改成「今天」。

    快照里的时刻是固定的（09:12、09:18…），只有日期随演示当天走：
    账本页按今天过滤，若写死某一天，换一天演示会变成一个空控制台。
    这样每天看到的记录内容完全一样，又始终是「当日调用」。
    """
    path = os.path.join(snapshot_dir(), "runlog.jsonl")
    rows: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return rows

    today = time.strftime("%Y-%m-%d")
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict):
            continue
        row = dict(row)
        ts = str(row.get("ts") or "")
        # 只重写日期部分（YYYY-MM-DD），保留快照里的时分秒。
        if len(ts) >= 10 and ts[4:5] == "-" and ts[7:8] == "-":
            row["ts"] = today + ts[10:]
        rows.append(row)
    return rows


def pause(seconds: float) -> None:
    """演示节奏。单独成函数，单测可以一次 mock 掉，不必真等 3.4 秒。"""
    time.sleep(max(0.0, float(seconds)))
