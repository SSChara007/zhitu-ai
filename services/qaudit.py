# -*- coding: utf-8 -*-
r"""出题/评估质量账本：把「题库打底 → 模型改写 → 校验 → 兜底」与
「报告按 id 对齐」这两条黑盒链路变成可回看的过程。

存储：%USERPROFILE%\.zhitu_ai\qaudit.jsonl（JSON Lines，追加写）。
测试/演示用 ZT_DATA_DIR 整体改到临时目录（与 runlog / store.paths 同一口径）。

铁律与 runlog 一致：
- 只在 config.DEV_MODE 为真时写。关闭时 record_* 直接 return，不建目录、
  不写一个字节——普通用户跑完整流程不会多出开发者文件。
- 账本里没有正文位：只存骨架 id、固定校验原因、计数与耗时。
  简历、JD、题面、回答、报告点评一律不落盘。
- 任何磁盘/权限/并发异常都吞掉：统计是旁路，不能影响出题与评估。
"""
import json
import os
import threading
import time

import config

# 超过 500 行后只保留最近一半：质量页看的是近期趋势，不需要无限长。
MAX_LINES = 500

# 页面顶部三个数字取「最近 20 次出题」；aggregate() 用同一口径算兜底率。
RECENT_RUNS = 20

# 追加 + 裁剪必须串行：同步请求与异步评估线程可能同时写同一个文件。
_LOCK = threading.RLock()

# 两种记录，kind 只允许这两个值。
KINDS = ("questions", "evaluate")

# 存盘字段固定：多余字段不写，避免调用方将来把正文顺手塞进来。
_QUESTION_FIELDS = (
    "skeletons", "rejected", "retried", "fallback", "call_failed", "elapsed_ms",
)
_EVALUATE_FIELDS = (
    "questions", "aligned_by_id", "positional", "unknown_id_dropped",
    "duplicate_id", "zero_filled", "retried",
)


def enabled() -> bool:
    """质量账本是否启用（= 开发者模式）。"""
    return bool(getattr(config, "DEV_MODE", False))


def _path() -> str:
    """账本路径。刻意不调用 store.paths.data_dir()：那个函数会建目录，
    而关闭状态下我们连目录都不该碰。"""
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        base = override
    else:
        home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        base = os.path.join(home, "." + config.APP_DIR_NAME)
    return os.path.join(base, "qaudit.jsonl")


def _int(value, low: int = 0) -> int:
    """把外部/旧记录里的计数收敛成非负整数；bool 不算计数。"""
    if isinstance(value, bool):
        return low
    try:
        return max(low, int(value))
    except (TypeError, ValueError):
        return low


def _clean_question_stats(stats) -> dict:
    """只保留问题出题统计的白名单字段；id/原因做限长，便于聚合。"""
    stats = stats if isinstance(stats, dict) else {}
    skeletons = []
    for item in stats.get("skeletons") or []:
        qid = str(item or "").strip()[:20]
        if qid:
            skeletons.append(qid)

    rejected = []
    for item in stats.get("rejected") or []:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id") or "").strip()[:20]
        # 校验原因是我们自己生成的固定文案（如「太长（91 字，最多 80 字）」），
        # 仍然只留单行 40 字，防止未来调用方误传正文进来。
        reason = " ".join(str(item.get("reason") or "").split())[:40]
        if qid or reason:
            rejected.append({"id": qid, "reason": reason})

    return {
        "skeletons": skeletons,
        "rejected": rejected,
        "retried": _int(stats.get("retried")),
        "fallback": _int(stats.get("fallback")),
        "call_failed": bool(stats.get("call_failed")),
        "elapsed_ms": _int(stats.get("elapsed_ms")),
    }


def _clean_evaluate_stats(stats) -> dict:
    stats = stats if isinstance(stats, dict) else {}
    return {key: _int(stats.get(key)) for key in _EVALUATE_FIELDS}


def _trim(path: str) -> None:
    """超过 MAX_LINES 时重写为「最近一半」；调用方必须已持有 _LOCK。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return
    if len(lines) <= MAX_LINES:
        return
    keep = lines[-max(1, MAX_LINES // 2):]
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(keep)
        os.replace(tmp, path)
    except Exception:
        # 重写失败不影响已经追加的那一行；下次写还会再尝试裁剪。
        try:
            os.remove(tmp)
        except Exception:
            pass


def _record(kind: str, payload: dict) -> None:
    """追加一行质量记录。关闭状态、磁盘异常全部静默返回。"""
    if not enabled():
        return
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": kind,
    }
    row.update(payload)
    line = json.dumps(row, ensure_ascii=False)
    try:
        path = _path()
        with _LOCK:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _trim(path)
    except Exception:
        # 统计是旁路：磁盘满/无权限/文件被占用时，用户仍然要能拿到题目与报告。
        pass


def record_questions(stats: dict) -> None:
    """记一次出题过程；stats 来自 question_bank.generate(collect={})。"""
    _record("questions", _clean_question_stats(stats))


def record_evaluate(stats: dict) -> None:
    """记一次评估对齐；stats 来自 evaluate_answers(collect={})。"""
    _record("evaluate", _clean_evaluate_stats(stats))


def load(kind: str | None = None, limit: int = 100) -> list[dict]:
    """读取最近 limit 条记录，最新在最后。kind 为空表示不过滤。

    文件不存在/不可读返回空列表；损坏行逐行跳过（一行坏不能拖垮整个页面）。
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 100
    if limit <= 0:
        return []

    path = _path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return []

    rows = []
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
        if kind and row.get("kind") != kind:
            continue
        rows.append(row)
    return rows[-limit:]


def _count_rejections(rows: list[dict]) -> dict[str, int]:
    """按骨架 id 聚合 rejected 次数。"""
    counts: dict[str, int] = {}
    for row in rows:
        for item in row.get("rejected") or []:
            if not isinstance(item, dict):
                continue
            qid = str(item.get("id") or "").strip()
            if qid:
                counts[qid] = counts.get(qid, 0) + 1
    return counts


def aggregate() -> dict:
    """质量汇总。三个核心问题：

    1. 兜底率 = 最近 RECENT_RUNS 次出题里，Σfallback / Σlen(skeletons)。
       分母用实际返回条数（= 骨架条数），不是固定 6——题库不足或 n 变动时
       「6」会让比率失真。
    2. never_selected = 知识库全部骨架 id − 采集里出现过的 id（历史全部）。
    3. most_rejected = rejected 按 id 计数，降序；并列按 id 升序保证稳定。
    """
    rows = load(kind=None, limit=10 ** 9)
    q_rows = [r for r in rows if r.get("kind") == "questions"]
    e_rows = [r for r in rows if r.get("kind") == "evaluate"]

    recent = q_rows[-RECENT_RUNS:]
    skeleton_total = sum(len(r.get("skeletons") or []) for r in recent)
    fallback_total = sum(_int(r.get("fallback")) for r in recent)
    fallback_rate = (
        round(fallback_total * 100.0 / skeleton_total, 1) if skeleton_total else None
    )
    elapsed = [_int(r.get("elapsed_ms")) for r in recent]
    avg_elapsed = int(round(sum(elapsed) / len(elapsed))) if elapsed else None
    call_failed = sum(1 for r in recent if r.get("call_failed"))

    # 骨架维度的「被选中/被打回」按历史全部记录统计：单次 20 次很容易让
    # 一个冷门骨架看起来从未被选中，结论会随窗口大小漂移。
    selected: dict[str, int] = {}
    elapsed_by_id: dict[str, list[int]] = {}
    for row in q_rows:
        ids = [str(i) for i in (row.get("skeletons") or []) if str(i).strip()]
        duration = _int(row.get("elapsed_ms"))
        # 同一骨架在一次出题里重复出现（题库不足）只算一次「被选中」。
        for qid in set(ids):
            selected[qid] = selected.get(qid, 0) + 1
            elapsed_by_id.setdefault(qid, []).append(duration)
    rejected = _count_rejections(q_rows)

    # 知识库可能读取失败（打包/权限问题）；此时页面退回「采集里出现过的 id」，
    # 不会把 12 个骨架全部误标成未选中。
    from services import question_bank

    bank = question_bank.load_bank()
    bank_ids = [s.get("id") for s in bank if s.get("id")]
    if not bank_ids:
        bank_ids = sorted(selected)
    # 一次出题记录都没有时，"从没用上的题"不是结论而是废话：
    # 那时每道题当然都没用过，页面却会写成"题库标签可能和你的岗位不搭"，
    # 等于在空数据上下诊断。没有样本就返回空列表，页面自己说明"还没有记录"。
    never_selected = [qid for qid in bank_ids if qid not in selected] if q_rows else []

    skeleton_rows = []
    for skeleton in bank or [{"id": qid} for qid in bank_ids]:
        qid = str(skeleton.get("id") or "")
        if not qid:
            continue
        durations = elapsed_by_id.get(qid) or []
        # 页面不能直接显示 b1/p2 这种内部编号——读的人没见过。
        # 用「题型 · 题干前 22 字」做标签，编号留在 title 里供排查对照。
        question_text = " ".join(str(skeleton.get("q") or "").split())
        label = question_text[:22] + ("…" if len(question_text) > 22 else "")
        skeleton_rows.append({
            "id": qid,
            "label": label or qid,
            "category": skeleton.get("category") or "—",
            "selected": selected.get(qid, 0),
            "rejected": rejected.get(qid, 0),
            # 平均耗时是「选中该骨架的批次」的平均整批耗时，不是单题耗时：
            # 采集里只有每次出题一个 elapsed_ms，硬拆成单题会造出假精度。
            "avg_ms": int(round(sum(durations) / len(durations))) if durations else None,
            # 没有出题记录时，"从没用上"是废话不是结论：那时每道题都没用过。
            # 页面会据此不打标签（模板条件就是这一项）。
            "never_selected": (qid not in selected) if q_rows else False,
        })

    label_by_id = {row["id"]: row["label"] for row in skeleton_rows}
    most_rejected = [
        {"id": qid, "label": label_by_id.get(qid, qid), "count": count}
        for qid, count in sorted(rejected.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    max_rejected = most_rejected[0]["count"] if most_rejected else 0
    most_rejected_ids = [
        item["id"] for item in most_rejected
        if max_rejected and item["count"] == max_rejected
    ]

    evaluate = {
        "runs": len(e_rows),
        "questions": sum(_int(r.get("questions")) for r in e_rows),
        "aligned_by_id": sum(_int(r.get("aligned_by_id")) for r in e_rows),
        "positional": sum(_int(r.get("positional")) for r in e_rows),
        "unknown_id_dropped": sum(_int(r.get("unknown_id_dropped")) for r in e_rows),
        "duplicate_id": sum(_int(r.get("duplicate_id")) for r in e_rows),
        "zero_filled": sum(_int(r.get("zero_filled")) for r in e_rows),
        "retried": sum(_int(r.get("retried")) for r in e_rows),
    }

    return {
        "recent_runs": len(recent),
        "skeleton_total": skeleton_total,
        "fallback_total": fallback_total,
        "fallback_rate": fallback_rate,
        "avg_elapsed_ms": avg_elapsed,
        "call_failed": call_failed,
        "skeletons": skeleton_rows,
        "never_selected": never_selected,
        "most_rejected": most_rejected,
        "most_rejected_ids": most_rejected_ids,
        "evaluate": evaluate,
    }


def clear() -> int:
    """清空账本，返回删掉的条数。关闭状态不碰文件。"""
    if not enabled():
        return 0
    path = _path()
    try:
        with _LOCK:
            count = len(load(limit=10 ** 9))
            if os.path.exists(path):
                os.remove(path)
            return count
    except Exception:
        return 0
