# -*- coding: utf-8 -*-
r"""运行账本：每次模型调用追加一行，出问题时 60 秒内能定位。

存储：%USERPROFILE%\.zhitu_ai\runlog.jsonl（JSON Lines，追加写）。
测试/演示可用 ZT_DATA_DIR 整体改到临时目录（与 store.paths 同一口径）。

铁律：
- 只在 config.DEV_MODE 为真时工作。关闭时 record() 直接 return，不建目录、
  不写一个字节——普通用户跑完整流程不会多出任何开发者文件。
- 只记「动作 / 耗时 / 成败 / 失败类型 / 是否命中缓存 / 极短备注」。
  绝不记录提示词、回答、简历、JD 的任何片段；note 由调用方保证不含正文，
  这里再做一次单行化 + 60 字截断，避免一段意外换行把 jsonl 撑坏。
- 账本是旁路：任何磁盘/权限/并发异常都吞掉，绝不影响主流程。
"""
import json
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

import config

# 超过 2000 行后只保留最近一半：账本用于排查最近的问题，不需要无限长。
MAX_LINES = 2000

# 当前动作放在 contextvar 里：调用方用 `with runlog.action("diagnose")` 包住，
# llm.chat / chat_stream 不需要改签名就能知道该记到哪个动作名下。
_ACTION: ContextVar[str] = ContextVar("zhitu_runlog_action", default="")

# 追加 + 裁剪必须串行：前台请求线程与后台分析线程可能同时写同一个文件。
_LOCK = threading.RLock()

# error_kind 只允许这几类，脏值统一落 other，保证账本可聚合。
# parse：本机文件解析失败（上传简历那一步），和模型返回的 empty/shape 要分开，
# 否则「文件本身坏了」会被误读成「模型返回坏了」。
_VALID_ERROR_KINDS = {"", "empty", "truncated", "timeout", "shape", "parse", "other"}


def enabled() -> bool:
    """账本是否启用（= 开发者模式）。"""
    return bool(getattr(config, "DEV_MODE", False))


def _path() -> str:
    """账本文件路径。刻意不调用 store.paths.data_dir()：那个函数会创建目录，
    而关闭状态下我们连目录都不该碰。"""
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        base = override
    else:
        home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        base = os.path.join(home, "." + config.APP_DIR_NAME)
    return os.path.join(base, "runlog.jsonl")


@contextmanager
def action(name: str):
    """设定「当前动作」，供底层的 llm.chat / chat_stream 记录。

    用 contextvar 而不是参数：模型调用散落在 service 层，改每个函数签名会把
    「旁路记录」变成「业务代码为了统计而改接口」。调用点只需要包一层 with。
    """
    token = _ACTION.set(str(name or "").strip() or "llm")
    try:
        yield
    finally:
        _ACTION.reset(token)


def current_action() -> str:
    """当前动作名（不在 action() 里时为空串，由 llm 回退成 "llm"）。"""
    return _ACTION.get()


def _clean_note(note) -> str:
    """单行化 + 限长 60 字。账本只留备注，不留正文。"""
    text = " ".join(str(note or "").split())
    return text[:60]


def _clean_error_kind(kind) -> str:
    kind = str(kind or "").strip()
    return kind if kind in _VALID_ERROR_KINDS else "other"


def error_kind_for(exc: Exception) -> str:
    """把 LLMError / 服务层解析错误收敛到账本的失败类型。

    优先看 LLMError.detail（llm.chat 在「空响应」「截断」这两条路径上打的标记），
    再看 kind 与文案。没有标记的普通 error 归 other——账本不猜。
    """
    detail = getattr(exc, "detail", "")
    if detail in ("empty", "truncated", "timeout", "shape", "other"):
        return detail

    kind = str(getattr(exc, "kind", "") or "")
    if kind == "timeout":
        return "timeout"
    if kind in ("no_key", "auth", "quota", "network"):
        return "other"

    msg = str(exc or "")
    if "截断" in msg:
        return "truncated"
    if "空响应" in msg or "没有返回内容" in msg or "返回内容为空" in msg or "结果为空" in msg:
        return "empty"
    if "格式不对" in msg or "解析失败" in msg:
        return "shape"
    return "other"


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


def record(
    action: str,
    *,
    duration_ms: int,
    ok: bool,
    error_kind: str = "",
    cache_hit: bool = False,
    note: str = "",
) -> None:
    """追加一行运行记录。关闭状态、磁盘异常、并发异常全部静默返回。

    字段固定为 ts/action/duration_ms/ok/error_kind/cache_hit/note——没有正文位。
    """
    if not enabled():
        return
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "action": str(action or "llm")[:40],
        "duration_ms": max(0, int(duration_ms or 0)),
        "ok": bool(ok),
        "error_kind": _clean_error_kind(error_kind),
        "cache_hit": bool(cache_hit),
        "note": _clean_note(note),
    }
    line = json.dumps(row, ensure_ascii=False)
    try:
        path = _path()
        with _LOCK:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _trim(path)
    except Exception:
        # 统计是旁路：磁盘满/无权限/文件被占用时，用户仍然要能拿到模型结果。
        pass


def _read_file(limit: int) -> list[dict]:
    """读本机真实账本文件，最新在最后。文件不存在/损坏都按空/跳过处理。"""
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
        if isinstance(row, dict):
            rows.append(row)
    return rows[-limit:]


def load(limit: int = 200) -> list[dict]:
    """读取最近 limit 条记录，最新在最后。

    文件不存在/不可读返回空列表；损坏行逐行跳过（一行坏不能拖垮整个页面）。
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 200
    if limit <= 0:
        return []
    # 演示模式读固定账本，不读本机真实记录：现场演示不能因为这台机器今天
    # 恰好没有调用而出现一个空控制台。record() 仍走真实路径，演示里产生的
    # 真实调用也不会混进演示画面。
    if getattr(config, "DEMO_MODE", False):
        from services import demo

        return demo.load_runlog()[-limit:]
    return _read_file(limit)


def load_live(limit: int = 200) -> list[dict]:
    """只读本机真实账本，不套演示快照。

    给「上传简历」这类不经过模型、快照里也没有的节点用：演示现场的账本
    是固定快照，但用户真的传了一次文件，该节点也应该 +1。只应由调用方
    明确挑选动作后使用，别拿它替换 load() 的演示语义。
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 200
    if limit <= 0:
        return []
    return _read_file(limit)


def clear() -> int:
    """清空账本，返回删掉的条数。关闭状态不碰文件。"""
    if not enabled():
        return 0
    path = _path()
    try:
        with _LOCK:
            count = len(load(limit=10**9))
            if os.path.exists(path):
                os.remove(path)
            return count
    except Exception:
        return 0

# 动作名给机器看，页面上要给人看：diagnose 对读者来说没有意义。
ACTION_LABELS = {
    "upload": "上传简历",
    "extract": "解析简历",
    "diagnose": "简历诊断",
    "job_reco": "岗位推荐",
    "job_typical": "岗位要求",
    "match": "岗位匹配",
    "questions": "生成面试题",
    "followup": "追问",
    "evaluate": "评估报告",
    "answer": "示范回答",
    "optimize": "优化简历",
    "train": "深度训练",
    "build": "生成简历",
}


def action_label(action: str) -> str:
    """把内部动作名翻成页面上的说法；不认识的保持原样，方便排查。"""
    return ACTION_LABELS.get(str(action or ""), str(action or "—"))
