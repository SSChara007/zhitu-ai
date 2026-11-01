# -*- coding: utf-8 -*-
r"""分数轨迹：只记「分数 · 时间 · 岗位」，用于回答「我到底有没有进步」。

与面试复盘 history.json 分成两个文件，原因：
- 成长曲线只需要轻量的数值序列，不应该把题目/作答/点评一起读进来；
- 用户清空分数不应连带删掉复盘记录（反之亦然）；
- 这里刻意不接收简历正文，避免未来某个调用方顺手把隐私内容写进统计文件。

文件 %USERPROFILE%\.zhitu_ai\trail.json 损坏或不存在时按「没有轨迹」处理，
读取绝不向上抛异常；写入失败由调用方兜底（见 web.common.safe_append_trail）。
"""
import time
import uuid

from services.schema import as_int
from store.jsonfile import read_json, write_json_atomic
from store.paths import trail_path

# 本地最多保留 500 个点：按每天两次训练算也够看一年，文件仍然很小。
MAX_POINTS = 500

# 只认这两种来源，拼错时显式报错，避免脏数据混进成长曲线。
KINDS = ("interview", "diagnosis")


def _clean_point(kind: str, score, job_title: str = "") -> dict:
    """按白名单构造记录：id/时间由存储层生成，score 收敛到 0-100。"""
    if kind not in KINDS:
        raise ValueError(f"未知的分数轨迹类型：{kind!r}")
    return {
        "id": uuid.uuid4().hex[:12],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": kind,
        # 模型偶尔给 "85"/85.7/None；as_int 统一收敛，脏值不会让曲线断掉。
        "score": as_int(score, 0, 0, 100),
        # 与 history 的岗位截断口径一致；这里只留岗位名，不留 JD 正文。
        "job_title": str(job_title or "")[:80],
    }


def load_all() -> list[dict]:
    """读取全部轨迹点。文件不存在/损坏/根类型不对时返回空列表。"""
    data = read_json(trail_path(), [])
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, dict)]


def append(kind: str, score: int, job_title: str = "") -> dict:
    """追加一个分数点，超过 MAX_POINTS 丢最旧的；返回写入的那条。"""
    point = _clean_point(kind, score, job_title)
    points = load_all()
    points.append(point)
    if len(points) > MAX_POINTS:
        points = points[-MAX_POINTS:]
    write_json_atomic(trail_path(), points)
    return point


def _point_date(point: dict) -> str:
    """取 created_at 的日期部分；格式不对的点不进曲线（不抛异常）。"""
    created_at = point.get("created_at")
    if not isinstance(created_at, str) or len(created_at) < 10:
        return ""
    date = created_at[:10]
    try:
        time.strptime(date, "%Y-%m-%d")
    except ValueError:
        return ""
    return date


def series() -> list[dict]:
    """按天聚合给成长曲线用：同一天同一类型取最后一次，日期升序。

    返回的每一天都带 interview / diagnosis 两个键，当天没有记录的一侧为 None
    ——曲线可以据此断开，而不会把「那天没练」误画成 0 分。
    """
    buckets: dict[str, dict] = {}
    # 按时间排序后再覆盖，保证「最后一次」看的是时间而不是文件里的偶然顺序。
    for point in sorted(load_all(), key=lambda p: str(p.get("created_at") or "")):
        date = _point_date(point)
        kind = point.get("kind")
        if not date or kind not in KINDS:
            continue
        bucket = buckets.setdefault(
            date, {"date": date, "interview": None, "diagnosis": None}
        )
        bucket[kind] = as_int(point.get("score"), 0, 0, 100)
    return [buckets[d] for d in sorted(buckets)]


def delete_all() -> int:
    """清空轨迹，返回删掉的条数。"""
    count = len(load_all())
    write_json_atomic(trail_path(), [])
    return count
