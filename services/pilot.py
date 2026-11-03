# -*- coding: utf-8 -*-
r"""试点数据账本：把本机分数轨迹与别人导出的成绩合并成一份可信汇总。

全部在本机完成，没有上传接口，也没有遥测。设计上刻意做了三件事：

1. 导入只认白名单字段。导出文件里出现 answers / resume / jd / job_title
   这类字段时整份拒绝，而不是「帮你删掉再收下」——静默清洗会掩盖对方
   用了篡改过的导出文件，也会让用户误以为隐私字段真的被处理干净了。
2. 账本里没有原文位。pilot_files.json 只存 sha256 与结果，pilot_events.jsonl
   只存白名单字段 + 顶层 source_id；文件名、简历、岗位名一律不落盘。
3. 诊断分与面试分是两把尺，汇总只分别给中位数/分位数，绝不合成综合分；
   缓存命中（同一结果重复产生）与版本未知（老轨迹）都不参与分数统计。

文件损坏/缺失按「没有数据」处理；导入失败只返回结构化结果，不向上抛异常。
"""
import hashlib
import json
import os
import threading
import time
from datetime import datetime

import config
from store import trail
from store.jsonfile import read_json, write_json_atomic
from store.paths import pilot_events_path, pilot_files_path

# 文件名常量与 store.paths 保持一致；放在这里是为了让「账本有哪些文件」一眼可见。
FILE_REGISTRY = "pilot_files.json"
EVENTS_FILE = "pilot_events.jsonl"

# 单文件上限：试点阶段几十个人的成绩远小于这个量级；超限通常意味着
# 误传了别的文件（导出全量历史/日志），拒绝比慢慢解析更安全。
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_EVENTS = 5000

# source_id 只做标识，不需要长文本；限制长度顺便挡住异常文件。
MAX_SOURCE_ID = 80

# 「本机」是保留来源名：导入文件不能自报 self，否则会与本机轨迹混在一起，
# 让人分不清哪个数字来自自己、哪个来自别人。
SELF_SOURCE = "self"

# 单条事件允许出现的字段（= 导出白名单）。任何额外字段都意味着文件被改过，
# 整份拒绝；这比逐条清洗更诚实，也更容易在页面说清楚原因。
ALLOWED_FIELDS = frozenset(trail.EXPORT_FIELDS)

# 导入是「读旧账 → 追加 → 写文件台账」的复合操作；同进程内并发导入时
# 必须串行，否则两个请求会互相覆盖去重索引。
_LOCK = threading.RLock()

# 分数统计的固定类型顺序：诊断与面试永远分开。
_KINDS = trail.KINDS


# ---------- 文件读写 ----------

def _event_date(value) -> str:
    """取事件时间的日期部分；格式不对返回空串（汇总时跳过，不抛异常）。"""
    if not isinstance(value, str) or len(value) < 10:
        return ""
    date = value[:10]
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return ""
    return date


def _read_registry() -> list[dict]:
    """读文件台账；损坏/根类型不对返回空列表。"""
    data = read_json(pilot_files_path(), [])
    if not isinstance(data, list):
        return []
    return [dict(row) for row in data if isinstance(row, dict) and row.get("sha256")]


def _write_registry(rows: list[dict]) -> None:
    write_json_atomic(pilot_files_path(), rows)


def _normalize_stored_event(event: dict) -> dict:
    """把磁盘上的外部事件补成统一形状；legacy 与 cache_hit 按缺省值处理。

    外部事件本来就不允许带 cache_hit（白名单里没有），这里补 False 只是让
    汇总代码不用到处判断键是否存在；老的外部事件缺 app_version 时标 legacy。
    """
    out = {
        "event_id": str(event.get("event_id") or ""),
        "created_at": str(event.get("created_at") or ""),
        "kind": str(event.get("kind") or ""),
        "score": event.get("score"),
        "app_version": str(event.get("app_version") or ""),
        "model": str(event.get("model") or ""),
        "mode": str(event.get("mode") or ""),
        "question_count": event.get("question_count"),
        "source_id": str(event.get("source_id") or ""),
        "cache_hit": False,
    }
    out["legacy"] = not out["app_version"]
    return out


def _load_events() -> list[dict]:
    """读合并后的外部事件（不含本机 self）。坏行逐行跳过。"""
    try:
        with open(pilot_events_path(), "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return []
    events = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if isinstance(row, dict):
            events.append(_normalize_stored_event(row))
    return events


def _append_events(events: list[dict]) -> None:
    """一次性追加外部事件；调用方保证事件已经过白名单/值校验。"""
    if not events:
        return
    path = pilot_events_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = "".join(
        json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
        for event in events
    )
    with open(path, "a", encoding="utf-8") as f:
        f.write(payload)


def _record_file(**row) -> None:
    """追加一条导入结果。只记 sha256/来源/计数/原因，不记文件名与原文。"""
    rows = _read_registry()
    rows.append(row)
    _write_registry(rows)


def _reject(raw_sha: str, reason: str, source_id: str = "") -> dict:
    """整份文件拒绝：不写任何事件，只在台账留 sha256 + 原因。"""
    with _LOCK:
        _record_file(
            sha256=raw_sha,
            source_id=source_id,
            imported_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            ok=False,
            added=0,
            duplicated_event=0,
            conflicts=0,
            rejected=[{"reason": reason, "count": 1}],
            reason=reason,
        )
    return {
        "ok": False,
        "added": 0,
        "duplicated_file": False,
        "duplicated_event": 0,
        "rejected": [{"reason": reason, "count": 1}],
        "conflicts": [],
        "source_id": source_id,
    }


# ---------- 导入 ----------

def _validate_event(event, source_id: str):
    """校验一条事件，返回 (清洗后的事件, 拒绝原因)。严格但不夹值。"""
    if not isinstance(event, dict):
        return None, "事件不是对象"

    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        return None, "event_id 缺失或不是字符串"
    event_id = event_id.strip()
    if len(event_id) > 128:
        return None, "event_id 过长"

    created_at = event.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        return None, "created_at 缺失或不是字符串"
    try:
        # 只做可解析性校验，不接受 datetime 对象（JSON 里本来也不该有）。
        datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return None, "created_at 不是合法的 ISO 时间"

    kind = event.get("kind")
    if kind not in _KINDS:
        return None, "kind 必须是 interview 或 diagnosis"

    score = event.get("score")
    # bool 是 int 的子类，必须排除；"85" 这类字符串直接拒绝——不夹值，
    # 因为夹值会把「文件有问题」伪装成「成绩刚好满分/零分」。
    if not (type(score) is int and 0 <= score <= 100):
        return None, "score 必须是 0-100 的整数"

    app_version = event.get("app_version")
    model = event.get("model")
    mode = event.get("mode")
    for name, value in (("app_version", app_version), ("model", model), ("mode", mode)):
        if value is not None and not isinstance(value, str):
            return None, f"{name} 必须是字符串"

    question_count = event.get("question_count")
    if question_count is not None:
        if not (
            isinstance(question_count, int)
            and not isinstance(question_count, bool)
            and question_count >= 0
        ):
            return None, "question_count 必须是非负整数"

    clean = {
        "event_id": event_id,
        "created_at": created_at,
        "kind": kind,
        "score": score,
        "app_version": str(app_version or ""),
        "model": str(model or ""),
        # 诊断没有追问模式；即使文件里带了，也按「不适用」留空。
        "mode": str(mode or "") if kind == "interview" else "",
        "question_count": question_count if kind == "interview" else None,
        # source_id 来自顶层而不是单条事件：单条事件白名单里没有它。
        "source_id": source_id,
    }
    return clean, ""


def _rejected_list(reasons: list[str]) -> list[dict]:
    """把逐条拒绝原因聚合成 [{reason, count}]，保持首次出现顺序。"""
    counts: dict[str, int] = {}
    for reason in reasons:
        counts[reason] = counts.get(reason, 0) + 1
    return [{"reason": reason, "count": n} for reason, n in counts.items()]


def import_payload(raw: bytes, filename: str = "") -> dict:
    """导入一份他人导出的 JSON，返回结构化结果。

    文件名只用于调用方展示/日志，不落盘。返回键：
    ok / added / duplicated_file / duplicated_event / rejected / conflicts / source_id
    """
    raw = raw if isinstance(raw, bytes) else bytes(raw or b"")
    digest = hashlib.sha256(raw).hexdigest()

    with _LOCK:
        # 1) 文件级去重必须最先做：命中后一个字节都不写，连大小都不必再看。
        existing = next((r for r in _read_registry() if r.get("sha256") == digest), None)
        if existing is not None:
            return {
                "ok": bool(existing.get("ok", True)),
                "added": 0,
                "duplicated_file": True,
                "duplicated_event": 0,
                "rejected": list(existing.get("rejected") or []),
                "conflicts": [],
                "source_id": str(existing.get("source_id") or ""),
            }

        # 7) 上限：按字节判断，中文文件名/编码都不影响口径。
        if len(raw) > MAX_FILE_BYTES:
            return _reject(
                digest,
                f"文件大小 {len(raw)} 字节，超过 2 MB 上限",
            )

        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _reject(digest, "文件不是合法的 UTF-8 JSON")

        # 2) 结构校验：顶层必须是 {source_id: str, exported_at: str, events: [...]}。
        if not isinstance(payload, dict):
            return _reject(digest, "顶层必须是 JSON 对象")
        source_id = payload.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            return _reject(digest, "顶层缺少字符串字段 source_id")
        source_id = source_id.strip()
        if len(source_id) > MAX_SOURCE_ID:
            return _reject(
                digest, f"source_id 超过 {MAX_SOURCE_ID} 个字符", source_id[:MAX_SOURCE_ID]
            )
        if source_id == SELF_SOURCE:
            return _reject(digest, "source_id 不能为 self（本机来源保留）", source_id)
        if not isinstance(payload.get("exported_at"), str):
            return _reject(digest, "顶层缺少字符串字段 exported_at", source_id)
        events = payload.get("events")
        if not isinstance(events, list):
            return _reject(digest, "顶层 events 必须是列表", source_id)
        if len(events) > MAX_EVENTS:
            return _reject(
                digest,
                f"事件数 {len(events)} 超过 {MAX_EVENTS} 条上限",
                source_id,
            )

        # 3) 字段白名单：任何一条事件出现额外字段 → 整份拒绝，不写任何事件。
        #    job_title 也在白名单之外：岗位名属于隐私内容，试点汇总不需要它。
        unknown: list[str] = []
        for event in events:
            if isinstance(event, dict):
                for key in event:
                    if key not in ALLOWED_FIELDS and key not in unknown:
                        unknown.append(str(key))
        if unknown:
            return _reject(
                digest,
                "文件包含不允许的字段：" + "、".join(unknown),
                source_id,
            )

        # 4) 逐条值校验：不合格的条目跳过并计数，不影响其余合法条目。
        clean_events: list[dict] = []
        reasons: list[str] = []
        for event in events:
            clean, reason = _validate_event(event, source_id)
            if clean is None:
                reasons.append(reason)
            else:
                clean_events.append(clean)

        # 5)/6) 事件去重与冲突：按 event_id 建索引。
        #   同 id 同内容 = 重复（跳过）；同 id 但内容不同 = 冲突（两条都留）。
        by_id: dict[str, list[dict]] = {}
        for event in _load_events():
            by_id.setdefault(event["event_id"], []).append(event)

        to_write: list[dict] = []
        duplicated_event = 0
        conflicts: list[dict] = []
        for event in clean_events:
            event_id = event["event_id"]
            prior = by_id.get(event_id)
            if not prior:
                to_write.append(event)
                by_id[event_id] = [event]
                continue
            signature = (event["kind"], event["score"], event["created_at"])
            if any(
                (p.get("kind"), p.get("score"), p.get("created_at")) == signature
                for p in prior
            ):
                duplicated_event += 1
                continue
            # 不合并、不覆盖：两份都保留，让页面提示人工核对后再导出。
            to_write.append(event)
            prior.append(event)
            conflicts.append(
                {
                    "event_id": event_id,
                    "source_id": source_id,
                    "reason": "同一 event_id 的分数/类型/时间不一致",
                }
            )

        # 8) 只写白名单字段 + 顶层 source_id；被拒条目没有原文可写。
        try:
            _append_events(to_write)
        except OSError as exc:
            return _reject(digest, f"写入试点账本失败：{exc}", source_id)

        rejected = _rejected_list(reasons)
        _record_file(
            sha256=digest,
            source_id=source_id,
            imported_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            ok=True,
            added=len(to_write),
            duplicated_event=duplicated_event,
            conflicts=len(conflicts),
            rejected=rejected,
            reason="",
        )
        return {
            "ok": True,
            "added": len(to_write),
            "duplicated_file": False,
            "duplicated_event": duplicated_event,
            "rejected": rejected,
            "conflicts": conflicts,
            "source_id": source_id,
        }


# ---------- 查询 ----------

def sources() -> list[dict]:
    """按来源列出文件数、事件数与首末日期（只含导入来源，本机单独统计）。"""
    events = _load_events()
    files: dict[str, int] = {}
    for row in _read_registry():
        if row.get("ok") and row.get("source_id"):
            sid = str(row["source_id"])
            files[sid] = files.get(sid, 0) + 1

    by_source: dict[str, list[dict]] = {}
    for event in events:
        sid = event.get("source_id") or ""
        if sid:
            by_source.setdefault(sid, []).append(event)

    out = []
    for sid in sorted(by_source):
        dates = [_event_date(e.get("created_at")) for e in by_source[sid]]
        dates = [d for d in dates if d]
        out.append(
            {
                "source_id": sid,
                "files": files.get(sid, 0),
                "events": len(by_source[sid]),
                "first": min(dates) if dates else "",
                "last": max(dates) if dates else "",
            }
        )
    return out


def recent_imports(limit: int = 10) -> list[dict]:
    """最近导入结果，供页面展示（新增/跳过/拒绝/冲突）；不含文件名与 sha256。"""
    try:
        limit = max(0, int(limit))
    except (TypeError, ValueError):
        limit = 10
    rows = _read_registry()[-limit:] if limit else []
    rows.reverse()  # 最新在上
    return [
        {
            "imported_at": row.get("imported_at", ""),
            "source_id": row.get("source_id", ""),
            "ok": bool(row.get("ok", True)),
            "added": int(row.get("added") or 0),
            "duplicated_event": int(row.get("duplicated_event") or 0),
            "conflicts": int(row.get("conflicts") or 0),
            "rejected": list(row.get("rejected") or []),
            "reason": row.get("reason", ""),
        }
        for row in rows
    ]


def conflict_count() -> int:
    """有冲突的 event_id 组数；一组同 id 的不同版本算一条待确认冲突。"""
    groups: dict[str, set] = {}
    for event in _load_events():
        groups.setdefault(event["event_id"], set()).add(
            (event["kind"], event["score"], event["created_at"])
        )
    return sum(1 for signatures in groups.values() if len(signatures) > 1)


def _all_events() -> list[dict]:
    """本机 self 事件 + 外部事件。本机事件强制标 self，避免被旧文件改坏。"""
    events = []
    for point in trail.load_all():
        point = dict(point)
        point["source_id"] = SELF_SOURCE
        events.append(point)
    events.extend(_load_events())
    return events


def _eligible(event: dict) -> bool:
    """能否进入分数统计：类型合法、非缓存命中、非版本未知、分数合法。"""
    return (
        event.get("kind") in _KINDS
        and not event.get("cache_hit")
        and not event.get("legacy")
        and type(event.get("score")) is int
        and 0 <= event.get("score") <= 100
        and bool(_event_date(event.get("created_at")))
    )


def _percentile(values: list[int], p: float):
    """最朴素的分位数：排序后按位置取，不做线性插值。

    试点数据量小（几十个点），插值出来的 52.3 分只是假精度；直接取排序后
    的一个真实分数更容易解释，也不引 numpy。
    """
    if not values:
        return None
    ordered = sorted(values)
    idx = int(round((len(ordered) - 1) * p))
    return ordered[idx]


def _median(values: list[int]):
    """中位数：奇数取中间；偶数取中间两个的平均（仍用 sorted，不引依赖）。"""
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    total = ordered[mid - 1] + ordered[mid]
    return total // 2 if total % 2 == 0 else round(total / 2, 1)


def _score_block(values: list[int]) -> dict:
    return {
        "n": len(values),
        "median": _median(values),
        "p25": _percentile(values, 0.25),
        "p75": _percentile(values, 0.75),
    }


def summary() -> dict:
    """试点汇总。诊断与面试分别统计；缓存命中/版本未知不进入分数。"""
    events = [_e for _e in _all_events() if _e.get("kind") in _KINDS]
    external = _load_events()

    by_kind: dict[str, list[dict]] = {kind: [] for kind in _KINDS}
    for event in events:
        by_kind[event["kind"]].append(event)

    cache_hit_excluded = sum(1 for e in events if e.get("cache_hit"))
    legacy_count = sum(1 for e in events if e.get("legacy"))

    eligible = [e for e in events if _eligible(e)]
    scores = {
        kind: _score_block([e["score"] for e in eligible if e["kind"] == kind])
        for kind in _KINDS
    }

    # 版本未知的历史记录单独统计一份。
    # 它们不能进主口径（跨版本比较会失真），但如果一条都不显示，页面就会出现
    # 「35 条事件、分数线 n=0」这种看着像坏了的画面——而本机早期数据全是缺版本字段的。
    # 所以给一个明确标注"仅作参考"的第二行。
    legacy_eligible = [
        e for e in events
        if e.get("legacy") and not e.get("cache_hit")
        and type(e.get("score")) is int and 0 <= e.get("score") <= 100
        and bool(_event_date(e.get("created_at")))
    ]
    scores_legacy = {
        kind: _score_block([e["score"] for e in legacy_eligible if e["kind"] == kind])
        for kind in _KINDS
    }

    # 排除项的计数互不重叠，保证页面上的「排除数」可以直接相加/展示。
    # （一条事件既缓存命中又是老版本时，只归入缓存命中一类；events.legacy
    #   仍然按口径单独计数，两者用途不同。）
    excluded = []
    if cache_hit_excluded:
        excluded.append(
            {"reason": "缓存命中（同一结果重复产生）", "count": cache_hit_excluded}
        )
    legacy_only = sum(
        1 for e in events if e.get("legacy") and not e.get("cache_hit")
    )
    if legacy_only:
        excluded.append(
            {"reason": "版本未知（缺少 app_version）", "count": legacy_only}
        )

    days: dict[str, dict[str, list[int]]] = {}
    for event in eligible:
        date = _event_date(event.get("created_at"))
        bucket = days.setdefault(date, {kind: [] for kind in _KINDS})
        bucket[event["kind"]].append(event["score"])
    by_day = []
    for date in sorted(days):
        row = {"date": date}
        for kind in _KINDS:
            values = days[date][kind]
            row[kind] = _median(values)
            # 每个数字旁边都要能标 N：中位数是 3 个人还是 30 个人，结论完全不同。
            row[kind + "_n"] = len(values)
        by_day.append(row)

    by_source: dict[str, list[dict]] = {}
    for event in events:
        sid = event.get("source_id") or ""
        if sid:
            by_source.setdefault(sid, []).append(event)
    per_source = []
    ordered_sources = sorted(by_source, key=lambda sid: (sid != SELF_SOURCE, sid))
    for sid in ordered_sources:
        source_events = by_source[sid]
        source_eligible = [e for e in source_events if _eligible(e)]
        row = {
            "source_id": sid,
            "events": len(source_events),
        }
        for kind in _KINDS:
            values = [e["score"] for e in source_eligible if e["kind"] == kind]
            row[kind + "_median"] = _median(values)
            row[kind + "_n"] = len(values)
        per_source.append(row)

    imported_sources = {
        e.get("source_id") for e in external if e.get("source_id")
    }
    conflicts = conflict_count()

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        # 来源计数只算"真的产生过事件的人"。本机以前永远记 1，
        # 于是 0 条事件时页面显示"1 个人在用"——把 0 说成了 1。
        "sources": {
            "total": (1 if events else 0) + len(imported_sources),
            "self": 1 if events else 0,
            "imported": len(imported_sources),
        },
        "events": {
            "total": len(events),
            "interview": len(by_kind["interview"]),
            "diagnosis": len(by_kind["diagnosis"]),
            "cache_hit_excluded": cache_hit_excluded,
            "legacy": legacy_count,
        },
        "excluded": excluded,
        "excluded_total": sum(item["count"] for item in excluded),
        "by_day": by_day,
        # 两把尺分别给 n/median/p25/p75；没有任何「综合分」字段。
        "scores": scores,
        "scores_legacy": scores_legacy,
        "per_source": per_source,
        "conflicts": conflicts,
    }


def export_summary() -> dict:
    """导出用汇总：只有聚合值，没有事件明细/event_id/岗位名/具体时间。

    generated_at 在导出里只保留日期：导出物是按天聚合的材料，精确到秒的
    导出时刻没有分析价值，却可能被人和某条运行账本/训练记录对上。
    """
    data = summary()
    return {
        "kind": "zhitu_pilot_summary",
        "generated_at": data["generated_at"][:10],
        "app_version": str(getattr(config, "APP_VERSION", "") or ""),
        "sources": data["sources"],
        "events": data["events"],
        "scores": data["scores"],
        "per_source": data["per_source"],
        # 按天只到 YYYY-MM-DD 这一层，带不出某次训练的具体时刻。
        "by_day": data["by_day"],
    }


def clear_imported() -> int:
    """清空外部事件与文件台账，返回清掉的事件数；本机 trail.json 不动。"""
    with _LOCK:
        count = len(_load_events())
        for path in (pilot_events_path(), pilot_files_path()):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                # 单个文件删不掉时仍尝试清另一个；返回值告诉页面实际清了多少事件。
                pass
        return count
