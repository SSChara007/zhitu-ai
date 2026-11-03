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

import config
from services.schema import as_int
from store.jsonfile import file_lock, read_json, write_json_atomic
from store.paths import trail_path

# 本地最多保留 500 个点：按每天两次训练算也够看一年，文件仍然很小。
MAX_POINTS = 500

# 只认这两种来源，拼错时显式报错，避免脏数据混进成长曲线。
KINDS = ("interview", "diagnosis")

# 允许离开本机的字段白名单。导入合并与导出汇总都只认这份清单：
# 其中没有任何一个字段可能承载简历/JD/作答正文，即使上游被篡改，
# 也无法借「合并导出的成绩」把隐私内容带进来或带出去。
EXPORT_FIELDS = (
    "event_id",
    "created_at",
    "kind",
    "score",
    "app_version",
    "model",
    "mode",
    "question_count",
)

def _clean_point(kind: str, score, job_title: str = "", **extra) -> dict:
    """按白名单构造记录：id/时间/event_id 由存储层生成，score 收敛到 0-100。

    **extra 让旧调用（只有 kind/score/job_title）保持一字不改；新调用可以补
    mode/question_count/cache_hit。未知键静默忽略——轨迹只是统计旁路，
    不能因为某个调用方多传了一个参数就把主流程弄挂。
    """
    if kind not in KINDS:
        raise ValueError(f"未知的分数轨迹类型：{kind!r}")
    # 版本与模型在写入时固化：以后升级版本，老点仍能说明「当时是哪个版本/模型」，
    # 这是跨版本对比的前提；config 取不到时留空串，读取侧会把它标成 legacy。
    app_version = str(getattr(config, "APP_VERSION", "") or "")
    model = str(getattr(config, "MODEL_NAME", "") or "")
    # mode 只对面试有意义（诊断没有追问模式）；非法值留空而不是报错。
    mode = str(extra.get("mode") or "") if kind == "interview" else ""
    if mode not in ("deep", "fast"):
        mode = ""
    question_count = extra.get("question_count") if kind == "interview" else None
    if not (isinstance(question_count, int) and not isinstance(question_count, bool) and question_count >= 0):
        question_count = None
    return {
        "id": uuid.uuid4().hex[:12],
        # event_id 是跨文件合并时的身份；uuid4().hex 不泄露机器/时间信息。
        "event_id": uuid.uuid4().hex,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": kind,
        # 模型偶尔给 "85"/85.7/None；as_int 统一收敛，脏值不会让曲线断掉。
        # 注意：这是本地写入口径；导入外部文件时值校验是严格的（见 services/pilot）。
        "score": as_int(score, 0, 0, 100),
        # 与 history 的岗位截断口径一致；这里只留岗位名，不留 JD 正文。
        "job_title": str(job_title or "")[:80],
        "source_id": "self",
        "app_version": app_version,
        "model": model,
        "mode": mode,
        "question_count": question_count,
        "cache_hit": bool(extra.get("cache_hit", False)),
    }


def _normalize_point(point: dict) -> dict:
    """把磁盘上的记录补成统一形状；缺失/类型不对的旧字段一律按空值处理。

    为什么读时补而不是迁移写回：trail.json 里既有 v3.0 前的老点，也可能有用户
    手动改过的点。迁移会改写用户文件，且一次失败就损失全部轨迹；读时宽容，
    再给缺 app_version 的点打 legacy=True，页面就能明确说「版本未知，不参与
    跨版本对比」，而不是把它当成今天的成绩。
    """
    p = dict(point)
    p["event_id"] = str(p.get("event_id") or "")
    p["created_at"] = str(p.get("created_at") or "")
    p["kind"] = str(p.get("kind") or "")
    p["score"] = as_int(p.get("score"), 0, 0, 100)
    p["job_title"] = str(p.get("job_title") or "")
    p["source_id"] = str(p.get("source_id") or "self")
    p["app_version"] = str(p.get("app_version") or "")
    p["model"] = str(p.get("model") or "")
    p["mode"] = str(p.get("mode") or "")
    qc = p.get("question_count")
    p["question_count"] = (
        qc if isinstance(qc, int) and not isinstance(qc, bool) and qc >= 0 else None
    )
    p["cache_hit"] = bool(p.get("cache_hit"))
    # 版本是判断「能不能跨版本对比」的唯一依据；老轨迹没有它，只能标 legacy。
    p["legacy"] = not p["app_version"]
    return p


def _load_raw() -> list[dict]:
    """按磁盘原样读取（不补字段），供 append 写回时保留老记录不动。"""
    data = read_json(trail_path(), [])
    if not isinstance(data, list):
        return []
    return [dict(p) for p in data if isinstance(p, dict)]


def load_all() -> list[dict]:
    """读取全部轨迹点（已补齐可选字段并标 legacy）。损坏/根类型不对返回空列表。"""
    return [_normalize_point(p) for p in _load_raw()]


def append(kind: str, score: int, job_title: str = "", **extra) -> dict:
    """追加一个分数点，超过 MAX_POINTS 丢最旧的；返回写入的那条。

    签名向后兼容：旧调用 `append(kind, score, job_title)` 不需要改。
    """
    point = _clean_point(kind, score, job_title, **extra)
    path = trail_path()
    # 「读—改—写」必须整段串行：两个线程都读到旧列表再先后写回时，
    # 后写的会覆盖先写的，用户只会发现成长曲线少了一个点。
    with file_lock(path):
        # 用 raw 读而不是 load_all：老记录不补字段、不写回，只在末尾追加新点。
        points = _load_raw()
        points.append(point)
        if len(points) > MAX_POINTS:
            points = points[-MAX_POINTS:]
        write_json_atomic(path, points)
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
    path = trail_path()
    with file_lock(path):
        count = len(load_all())
        write_json_atomic(path, [])
    return count
