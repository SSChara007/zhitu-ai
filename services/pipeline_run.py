# -*- coding: utf-8 -*-
"""迭代流水线的运行状态机：采集/筛选与自查并行，最后汇合成工单。

为什么单独成模块：
- 拓扑图要变成「活的」，就需要一个和页面生命周期无关的运行状态。放在
  web/opc.py 里会让后台线程持有请求上下文，测试也没法直接驱动状态机。
- 这里只编排四个阶段，不重新实现抓取/打分/检查逻辑：采集与筛选复用
  services/intel，自查与工单复用 services/workplan。页面只读 status()。

运行时形状（不是一条链）：
    collect → filter ─┐
                      ├→ ticket
    selfcheck ────────┘
- 两条分支用 ThreadPoolExecutor 真并行；ticket 在两条 future 都返回后才启动。
- 任何一条分支抛异常只把自己的节点标 failed，另一条照常跑完，ticket 仍生成。

状态值固定为 idle / running / done / failed。节点细节（headline/detail）刻意
和状态分开：页面轮询时只需要替换文本与 class，不需要理解业务。
"""
from __future__ import annotations

import copy
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import config
from services import demo as demo_service
from services import intel as intel_service
from services import intel_suggest
from services import iteration_log
from services import runlog
from services import workplan as workplan_service
from store import paths as store_paths

STAGES = ("collect", "filter", "selfcheck", "ticket")

# 节点编号/名称与 SVG 保持一致；状态接口只返回数据，不返回展示用的 emoji。
STAGE_NUMBERS = {
    "collect": "①",
    "filter": "②",
    "selfcheck": "③",
    "ticket": "④",
}
STAGE_LABELS = {
    "collect": "采集",
    "filter": "筛选",
    "selfcheck": "自查",
    "ticket": "工单",
}

# 没跑过时节点写什么。和旧静态图一致，避免首屏从有内容的图突然变成空白。
IDLE_HEADLINES = {
    "collect": "今天还没抓取过",
    "filter": "还没有候选条目",
    "selfcheck": "今天还没跑过",
    "ticket": "还没生成",
}

RUNNING_DETAILS = {
    "collect": "正在抓取信息源…",
    "filter": "正在打分与摘要…",
    "selfcheck": "正在跑五个检查器…",
    "ticket": "正在生成工单…",
}

# 与 web/opc.py 共用 store.paths 的报告目录口径：测试/演示可以用环境变量指到临时目录。
REPORTS_DIR_ENV = store_paths.REPORTS_DIR_ENV

# 整轮流水线的硬上限。单次抓取已经有 8 秒超时，但一次模型调用可能卡很久；
# 没有这层看门狗，页面会永远显示「运行中」，用户既等不到结果也点不了重跑。
MAX_RUN_SECONDS = 180
# 看门狗轮询间隔：最多让前端多转这么久，换来取消/超时能及时收尾。
_WATCHDOG_TICK = 0.2


class _StageFailure(Exception):
    """阶段失败。detail 是给图上那行小字看的，error 是给排查看的完整原因。"""

    def __init__(self, detail: str, error: str = "", headline: str = "失败"):
        super().__init__(error or detail)
        self.detail = detail
        self.error = error or detail
        self.headline = headline


# ---------- 运行状态 ----------

_LOCK = threading.RLock()
_THREAD: threading.Thread | None = None
_SEQ = 0

# 流水线跑完后的回调（web/opc 用它把 _DAILY_RUN 换成刚生成的工单）。
# 用回调而不是在 services 里 import web：web.opc 已经 import 本模块，
# 反向 import 会形成循环；这里只依赖一个函数签名。
_FINISHED_LISTENERS: list[callable] = []


def add_finished_listener(callback) -> None:
    """注册「本轮跑完」回调；重复注册同一函数只保留一次。"""
    if callback not in _FINISHED_LISTENERS:
        _FINISHED_LISTENERS.append(callback)


def _notify_finished(run: dict | None) -> None:
    """把最终工单快照交给监听者。单个监听者失败不能影响流水线收尾。"""
    if not isinstance(run, dict):
        return
    for callback in list(_FINISHED_LISTENERS):
        try:
            callback(dict(run))
        except Exception:  # noqa: BLE001 —— 同步缓存是附加动作，不能反噬主流程
            continue


def _blank_stage(key: str) -> dict:
    return {
        "state": "idle",
        "started_ts": None,
        "finished_ts": None,
        "headline": IDLE_HEADLINES[key],
        "detail": "",
        "error": "",
    }


def _blank_state() -> dict:
    return {
        "run_id": "",
        "started_ts": None,
        "finished_ts": None,
        "running": False,
        # 结束原因分开记：前端不用从错误文案里猜这次是取消还是超时。
        "cancelled": False,
        "timed_out": False,
        "stages": {key: _blank_stage(key) for key in STAGES},
        # 工单节点的业务字段单独放一层：页面要直接拿文件名做下载链接，
        # 不该从展示文案里再解析一次。
        "ticket": {
            "state": "idle",
            "file": "",
            "actions": 0,
            "intel": 0,
            "generated_at": "",
        },
        "history": [],
    }


_STATE = _blank_state()


def _iso(ts) -> str:
    if ts is None:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _time_part(value: str) -> str:
    """`2026-11-02 10:12:34` → `10:12:34`；拓扑节点一行放不下完整日期。"""
    text = str(value or "")
    return text[11:19] if len(text) >= 19 else (text or "—")


def _event(key: str, state: str, at: float) -> None:
    """记一条状态迁移。调用方必须已持有 _LOCK。

    测试用时间戳断言「② 的 running 一定晚于 ① 的 done」以及「③ 在 ② 结束前
    已经开始」；只看最终快照分不出先后。只保留最近 120 条，长时间开发也不会
    把内存堆起来。
    """
    events = _STATE["history"]
    events.append({"stage": key, "state": state, "at": round(at, 6)})
    if len(events) > 120:
        del events[: len(events) - 120]


def _set_stage(
    run_id: str,
    key: str,
    state: str,
    *,
    started_ts: float | None = None,
    finished_ts: float | None = None,
    headline: str | None = None,
    detail: str | None = None,
    error: str | None = None,
) -> bool:
    """更新节点状态；返回 False 表示这次写入已被丢弃。

    两道闸：
    1. run_id 必须仍是当前 run——reset() 或新 run 启动后，旧线程的迟到写入
       不能覆盖新状态；
    2. 本轮已经收尾（正常/取消/超时把 running 置 False）后，不再接受任何
       节点迁移——看门狗已经把节点标成 failed，不能让晚回来的 done 翻案。
    """
    with _LOCK:
        if not run_id or _STATE.get("run_id") != run_id:
            return False
        if not _STATE.get("running"):
            return False
        stage = _STATE["stages"][key]
        stage["state"] = state
        if started_ts is not None:
            stage["started_ts"] = started_ts
        if finished_ts is not None:
            stage["finished_ts"] = finished_ts
        if headline is not None:
            stage["headline"] = headline
        if detail is not None:
            stage["detail"] = detail
        if error is not None:
            stage["error"] = error
        if key == "ticket":
            _STATE["ticket"]["state"] = state
        _event(key, state, time.time())
        return True


def _is_cancelled(run_id: str) -> bool:
    """本轮是否已被取消/超时收尾。阶段之间用它提前收手，不再白干活。"""
    with _LOCK:
        return (
            _STATE.get("run_id") == run_id
            and bool(_STATE.get("cancelled") or _STATE.get("timed_out"))
        )


def _run_stage(run_id: str, key: str, fn, *args) -> dict:
    """执行一个阶段并维护 running→done/failed 迁移。

    阶段函数只返回展示字段；异常一律在这里收敛成节点状态。调用方（分支线程）
    自己决定要不要继续——采集失败后 filter 仍会被调用，再由 filter 自己说明
    「上游没产出」，这样分支 A 的失败不会悄悄消失。
    """
    started = time.time()
    accepted = _set_stage(
        run_id,
        key,
        "running",
        started_ts=started,
        finished_ts=None,
        headline="运行中…",
        detail=RUNNING_DETAILS[key],
        error="",
    )
    if not accepted:
        # 已经取消/超时或被新 run 取代：不再执行阶段函数，避免白占用线程。
        raise _StageFailure("已取消", "本轮运行已结束", headline="已取消")
    try:
        result = fn(*args) or {}
    except _StageFailure as exc:
        _set_stage(
            run_id,
            key,
            "failed",
            finished_ts=time.time(),
            headline=exc.headline,
            detail=exc.detail,
            error=exc.error,
        )
        raise
    except Exception as exc:  # noqa: BLE001 —— 任何阶段都不能把整条流水线带崩
        _set_stage(
            run_id,
            key,
            "failed",
            finished_ts=time.time(),
            headline="失败",
            detail="执行失败",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise

    finished = time.time()
    result = dict(result)
    # 阶段函数可以返回 state="warn"，表示"跑完了，但不完全正常"（降级、部分源失败、
    # 有检查器没判定）。不这样做的话，这些情况都会被画成绿色，等于告诉读者"没事"。
    final_state = "warn" if str(result.get("state") or "") == "warn" else "done"
    _set_stage(
        run_id,
        key,
        final_state,
        finished_ts=finished,
        headline=str(result.get("headline") or "完成"),
        detail=str(result.get("detail") or ""),
        error=str(result.get("error") or ""),
    )
    if key == "ticket":
        with _LOCK:
            # running 也要一起判：工单阶段跑到一半被取消/超时时，迟到的
            # done 不能把 _close_run 写下的 failed 改回去。
            if _STATE.get("run_id") == run_id and _STATE.get("running"):
                _STATE["ticket"].update(
                    {
                        "state": "done",
                        "file": str(result.get("file") or ""),
                        "actions": int(result.get("actions") or 0),
                        "intel": int(result.get("intel") or 0),
                        "generated_at": str(result.get("generated_at") or ""),
                    }
                )
    return result


def _elapsed(stage: dict, now: float) -> float:
    started = stage.get("started_ts")
    if started is None:
        return 0.0
    end = stage.get("finished_ts")
    if end is None and stage.get("state") == "running":
        end = now
    if end is None:
        end = now
    return max(0.0, float(end) - float(started))


def status() -> dict:
    """当前/最近一次运行的快照。返回深拷贝，调用方随便改。"""
    now = time.time()
    with _LOCK:
        data = copy.deepcopy(_STATE)

    for key, stage in data["stages"].items():
        stage["elapsed_s"] = round(_elapsed(stage, now), 1)
        stage["started_at"] = _iso(stage.get("started_ts"))
        stage["finished_at"] = _iso(stage.get("finished_ts"))
        # 顶层 ticket 是给页面直接取链接的；state 必须和 stages.ticket 同步，
        # 但它自己的 elapsed_s 不重复暴露，避免两处数字不一致。
        if key == "ticket":
            data["ticket"]["state"] = stage["state"]

    started = data.get("started_ts")
    finished = data.get("finished_ts")
    data["elapsed_s"] = round(_elapsed(data, now), 1) if started else 0.0
    data["started_at"] = _iso(started)
    data["finished_at"] = _iso(finished) if finished else None

    # 「正在运行第 N 步」：并行时可能两个阶段同时 running，用已完成阶段数 +1
    # 表示整体进度，避免显示成「第 3 步」却在跑第 1 条分支。
    if data["running"]:
        done_count = sum(
            1
            for stage in data["stages"].values()
            if stage.get("state") in ("done", "failed")
        )
        data["step"] = min(len(STAGES), done_count + 1)
    else:
        data["step"] = 0

    return data


def _close_run(
    run_id: str,
    *,
    headline: str,
    detail: str,
    error: str,
    cancelled: bool = False,
    timed_out: bool = False,
) -> bool:
    """无条件结束本轮：仍处于 running 的节点标 failed，然后 running=False。

    和 _set_stage 不同，这里必须能在 running=False 之前把节点写完，所以直接
    持锁修改；同一把 _LOCK 保证「节点状态 + 结束标志」是一个原子快照，
    前端轮询不会看到「running=False 但节点还在转」的中间态。
    """
    with _LOCK:
        if _STATE.get("run_id") != run_id or not _STATE.get("running"):
            return False
        now = time.time()
        for key in STAGES:
            stage = _STATE["stages"][key]
            if stage.get("state") != "running":
                continue
            stage["state"] = "failed"
            stage["finished_ts"] = now
            stage["headline"] = headline
            stage["detail"] = detail
            stage["error"] = error
            if key == "ticket":
                _STATE["ticket"]["state"] = "failed"
            _event(key, "failed", now)
        if cancelled:
            _STATE["cancelled"] = True
        if timed_out:
            _STATE["timed_out"] = True
        _STATE["running"] = False
        _STATE["finished_ts"] = now
        return True


def cancel() -> bool:
    """取消当前 run。返回 False 表示本来就没有在跑。

    只是把状态收尾；正在阻塞的阶段函数（例如一次卡住的模型调用）无法被打断，
    但它之后所有 _set_stage 都会因为 running=False 而丢弃，前端不会一直转。
    """
    with _LOCK:
        run_id = str(_STATE.get("run_id") or "")
        running = bool(_STATE.get("running"))
    if not running:
        return False
    return _close_run(
        run_id,
        headline="已取消",
        detail="已取消",
        error="已取消",
        cancelled=True,
    )


def _watchdog(run_id: str, seconds: float) -> None:
    """整体看门狗：超过 seconds 仍未收尾就强制结束本轮。"""
    deadline = time.time() + max(0.0, seconds)
    while True:
        with _LOCK:
            if _STATE.get("run_id") != run_id or not _STATE.get("running"):
                return
        remaining = deadline - time.time()
        if remaining <= 0:
            _close_run(
                run_id,
                headline="超时",
                detail=f"超过 {seconds:g} 秒未完成",
                error="超时",
                timed_out=True,
            )
            return
        time.sleep(min(_WATCHDOG_TICK, remaining))


def reset() -> None:
    """清空内存状态。只给测试用；正在跑时先等它结束，避免旧线程写新状态。

    等不到（线程卡住）也照样清空：之后旧线程的 _set_stage 会因为 run_id
    对不上而被丢弃，这就是 run_id 闸门存在的意义。
    """
    global _THREAD, _SEQ, _STATE
    thread = _THREAD
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)
    with _LOCK:
        _THREAD = None
        _SEQ = 0
        _STATE = _blank_state()


def wait_idle(timeout: float = 5.0) -> bool:
    """等后台线程结束；测试和脚本用，页面永远用轮询。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not status()["running"]:
            return True
        time.sleep(0.01)
    return False


def start_run(force: bool = True) -> str:
    """起一个后台线程跑整条流水线，立刻返回 run_id。

    重复点击不是错误：上一轮还没结束就返回它的 run_id，避免两个线程同时写
    intel_cache.json 与同一份工单。按钮端也会禁用，但接口不能只靠前端自觉。
    """
    global _THREAD, _SEQ, _STATE

    with _LOCK:
        if _STATE["running"] and _THREAD is not None and _THREAD.is_alive():
            return _STATE["run_id"]

        _SEQ += 1
        run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{_SEQ:02d}"
        state = _blank_state()
        state["run_id"] = run_id
        state["started_ts"] = time.time()
        state["running"] = True
        _STATE = state
        thread = threading.Thread(
            target=_run_pipeline,
            args=(run_id, bool(force)),
            name=f"pipeline-run-{run_id}",
            daemon=True,
        )
        _THREAD = thread
        thread.start()
        # 看门狗独立于工作线程：即使某个阶段卡死在网络/模型调用里，
        # 它也能把状态收尾，前端不会永远转圈。上限在启动时读取，
        # 方便测试 monkeypatch 成秒级。
        threading.Thread(
            target=_watchdog,
            args=(run_id, float(MAX_RUN_SECONDS)),
            name=f"pipeline-watchdog-{run_id}",
            daemon=True,
        ).start()
    return run_id


def _run_pipeline(run_id: str, force: bool) -> None:
    """两条分支并行，等齐后生成工单；ticket 本身再失败也不改前面节点的结果。"""
    branch_a: dict = {}
    branch_b: dict = {}
    daily_run: dict | None = None
    try:
        pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pipeline")
        try:
            future_a = pool.submit(_branch_collect_filter, run_id, force)
            future_b = pool.submit(_branch_selfcheck, run_id)
            # 两个分支自己会吞掉异常；这里再兜一层，防止未来有人改成直接抛。
            try:
                branch_a = future_a.result() or {}
            except Exception:  # noqa: BLE001
                branch_a = {}
            try:
                branch_b = future_b.result() or {}
            except Exception:  # noqa: BLE001
                branch_b = {}
        finally:
            # 必须等两条分支真正结束再进 ticket；用 shutdown(wait=True) 比单独
            # join 更明确，也保证没有线程还在写分支结果。
            pool.shutdown(wait=True)

        # 已取消/超时就不再落工单：否则用户刚点完取消，报告目录里又多出
        # 一份「这次运行」的产物，状态与文件互相矛盾。
        if not _is_cancelled(run_id):
            try:
                ticket = _run_stage(
                    run_id, "ticket", _stage_ticket, branch_a, branch_b, run_id
                )
                daily_run = ticket.get("run")
            except Exception:  # noqa: BLE001 —— ticket 已标 failed；前面的节点保持原样
                pass
        if not isinstance(daily_run, dict) and isinstance(branch_b, dict):
            # 工单节点没产出（取消/写盘失败）时，至少把自查结果同步给日报页，
            # 免得流水线刚跑完、/__dev/daily 还是启动那一刻的旧数据。
            daily_run = branch_b.get("run")
    finally:
        with _LOCK:
            # 只有本轮仍是当前 run 时才收尾/同步；避免极端情况下旧线程结束
            # 把新 run 的 running 改成 False，或把旧工单盖到新日报缓存上。
            current = _STATE.get("run_id") == run_id
            if current and _STATE.get("running"):
                _STATE["running"] = False
                _STATE["finished_ts"] = time.time()
        # 取消/超时的 run 不往日报缓存里写：否则用户刚取消，日报页却换成了
        # 这次未完成的工单。正常失败（例如采集全挂）仍然同步，因为自查结果
        # 是真实跑完的，日报需要有东西可看。
        if current and not _is_cancelled(run_id):
            _notify_finished(daily_run if isinstance(daily_run, dict) else None)


# ---------- 分支 A：采集 → 筛选 ----------


def _branch_collect_filter(run_id: str, force: bool) -> dict:
    collected = None
    filtered = None
    try:
        collected = _run_stage(run_id, "collect", _stage_collect, force)
    except Exception:  # noqa: BLE001
        collected = None
    # 取消/超时后上游 next stage 直接跳过；_run_stage 自己也会拒绝写入。
    if _is_cancelled(run_id):
        return {"collected": collected, "filtered": None}
    try:
        filtered = _run_stage(run_id, "filter", _stage_filter, collected)
    except Exception:  # noqa: BLE001
        filtered = None
    return {"collected": collected, "filtered": filtered}


def _source_summary(stats: list[dict], ok_stats: list[dict], raw_count) -> str:
    """采集节点那行小字：全部成功写 4 个源，部分成功写 3 / 4。"""
    if not stats:
        return "0 个源可用"
    if len(ok_stats) == len(stats):
        return f"{len(stats)} 个源 · {raw_count} 条"
    return f"{len(ok_stats)} / {len(stats)} 个源 · {raw_count} 条"


def _cached_collect(payload: dict) -> dict:
    stats = [
        stat for stat in (payload.get("source_stats") or []) if isinstance(stat, dict)
    ]
    raw_count = payload.get("raw_count")
    if raw_count is None:
        # 老缓存没有 raw_count：按各源条数兜底，不凭空编一个数。
        raw_count = sum(int(stat.get("count") or 0) for stat in stats)
    ok_stats = [stat for stat in stats if stat.get("ok")]
    if stats:
        detail = _source_summary(stats, ok_stats, raw_count)
    else:
        # 没有 source_stats 的旧缓存至少还有最终 items，不显示成 0 个源。
        detail = f"{len(payload.get('items') or [])} 条"
    return {
        "headline": f"{raw_count} 条",
        "detail": f"{detail} · 用了当天缓存",
        "intel": payload,
        "cached": True,
        "raw_count": raw_count,
    }


def _stage_collect(force: bool) -> dict:
    """① 采集：只抓取、不筛选。

    和 intel.refresh 的区别：refresh 把抓取、打分、模型摘要一次做完，适合
    「打开页面拿结果」；流水线要分别展示两段的耗时与失败语义，所以拆开调用
    fetch_all，再由 filter 写回同一份缓存。force=False 时优先当天缓存。
    """
    # 演示模式：采集只读快照，detail 必须直说「快照数据」，不能让人误以为
    # 刚才真的访问了 4 个境外源。force 在这里不影响结果——快照没有「今天」。
    if getattr(config, "DEMO_MODE", False):
        fetched = intel_service.fetch_all()  # 内部暂停 1.2 秒，不联网
        stats = [
            stat for stat in (fetched.get("sources") or []) if isinstance(stat, dict)
        ]
        raw_count = int(fetched.get("raw_count") or 0)
        if not raw_count:
            raw_count = sum(int(stat.get("count") or 0) for stat in stats)
        if not stats:
            raise _StageFailure(
                "快照数据不可用",
                "演示快照里没有信息源状态，请检查 demo/snapshot/intel_cache.json",
                headline="采集失败",
            )
        return {
            "headline": f"{raw_count} 条",
            "detail": f"快照数据（{len(stats)} 个源 · {raw_count} 条）",
            "fetched": fetched,
            "intel": None,
            "cached": False,
            "raw_count": raw_count,
            "snapshot": True,
        }

    if not force:
        cached = intel_service.cached()
        if cached is not None:
            return _cached_collect(cached)

    fetched = intel_service.fetch_all()
    stats = [
        stat for stat in (fetched.get("sources") or []) if isinstance(stat, dict)
    ]
    ok_stats = [stat for stat in stats if stat.get("ok")]
    items = fetched.get("items") or []
    raw_count = len(items)

    if not stats or not ok_stats:
        reasons = "；".join(
            f"{stat.get('name') or '源'}（{stat.get('error') or '失败'}）"
            for stat in stats
            if not stat.get("ok")
        )
        error = (
            "所有信息源都没抓到：" + reasons
            if reasons
            else "没有配置任何信息源"
        )
        # 失败时 detail 必须直说「0 个源可用」，否则页面只会显示「0 条」，
        # 看起来像信息源正常但今天没内容。
        raise _StageFailure("0 个源可用", error, headline="采集失败")

    detail = _source_summary(stats, ok_stats, raw_count)
    if fetched.get("fetched_at"):
        detail += f" · 抓取于 {_time_part(fetched.get('fetched_at'))}"
    if len(ok_stats) < len(stats):
        detail += f" · {len(stats) - len(ok_stats)} 个源失败"
    timed_out = sum(1 for stat in stats if stat.get("timed_out"))
    if timed_out:
        # 超时是「没抓完」，不是「源挂了」：分开写，才知道该重试还是该删源。
        detail += f"（其中 {timed_out} 个超时）"

    # 有源失败或超时：跑完了，但信息不全 —— 黄色，不是绿色。
    degraded = len(ok_stats) < len(stats) or timed_out > 0
    return {
        "headline": f"{raw_count} 条",
        "detail": detail,
        "state": "warn" if degraded else "done",
        "fetched": fetched,
        "intel": None,
        "cached": False,
        "raw_count": raw_count,
    }


def _summaries_from_rules(candidates: list[dict]) -> list[dict]:
    """模型失败时的降级结果：why 留空，主题用关键词规则兜底。"""
    return [
        {
            "title": str(item.get("title") or ""),
            "link": str(item.get("link") or ""),
            "source": str(item.get("source") or ""),
            "why": "",
            "theme": intel_service.theme_by_rules(item),
        }
        for item in candidates[: intel_service.SUMMARY_COUNT]
    ]


def _cached_filter(payload: dict) -> dict:
    items = payload.get("items") or []
    candidates = payload.get("candidate_count")
    sent = payload.get("sent_to_model")
    mode = str(payload.get("mode") or "")
    if mode == "fallback":
        detail = "规则降级（模型未成功） · 用了当天缓存"
    else:
        def show(value):
            return "—" if value is None else value

        detail = (
            f"候选 {show(candidates)} → 送模型 {show(sent)} → 最终 {len(items)}"
            " · 用了当天缓存"
        )
    return {
        "headline": f"最终 {len(items)} 条",
        "detail": detail,
        "intel": payload,
        "mode": mode,
        "cached": True,
    }


def _stage_filter(collected: dict | None) -> dict:
    """② 筛选：规则打分 → 一次模型摘要；模型失败时保留规则结果。

    模型失败不是筛选失败：规则挑出的前 6 条仍然可用，只是 why 为空。因此
    这里是 done + detail 明确写「规则降级」，而不是 failed。
    """
    if not isinstance(collected, dict):
        raise _StageFailure("采集失败，筛选未执行", "上游采集没有产出", headline="未筛选")

    # 演示模式：不跑规则打分、不调模型，直接取快照里的 6 条摘要。
    # 暂停 2.2 秒只是让页面上的「正在打分与摘要」看起来真的在干活；
    # mode=demo 让页面/工单能区分「快照」和「模型摘要」。
    if getattr(config, "DEMO_MODE", False) or collected.get("snapshot"):
        # 这里只暂停、不调模型；仍标上 intel，保持两条分支的上下文一致。
        with runlog.action("intel"):
            summaries, brief, _model_error = intel_service.summarize([])  # 暂停 2.2 秒
        payload = demo_service.cache_payload(summaries)
        payload["brief"] = brief
        fetched = collected.get("fetched") or {}
        if fetched.get("sources"):
            payload["source_stats"] = list(fetched.get("sources") or [])
        if collected.get("raw_count"):
            payload["raw_count"] = int(collected.get("raw_count") or 0)
        # 和真实筛选落同一份缓存位置；演示模式下 save_cache 是 no-op，
        # 这里保留调用是为了让两条路径的形状/顺序保持一致。
        intel_service.save_cache(payload)
        candidates = payload.get("candidate_count")
        return {
            "headline": f"最终 {len(summaries)} 条",
            "detail": (
                f"快照数据 · 候选 {candidates} → 最终 {len(summaries)}"
                if candidates is not None
                else f"快照数据 · 最终 {len(summaries)} 条"
            ),
            "intel": payload,
            "mode": "demo",
            "fallback": False,
            "error": "",
        }

    if collected.get("cached"):
        return _cached_filter(collected.get("intel") or {})

    fetched = collected.get("fetched") or {}
    candidates = intel_service.score(fetched.get("items") or [])
    candidate_count = len(candidates)
    sent_to_model = min(candidate_count, intel_service.TOP_BEFORE_LLM)

    summaries: list[dict] = []
    model_error = ""
    brief = ""
    if candidates:
        # 给筛选阶段的模型调用一个明确动作名。否则 llm.chat 会回退记成 "llm"，
        # 产品链页无法把它归到任何节点，等于这次调用从画面上消失了。
        with runlog.action("intel"):
            summaries, brief, model_error = intel_service.summarize(candidates)

    fallback = bool(candidates) and not summaries
    if fallback:
        summaries = _summaries_from_rules(candidates)
        mode = "fallback"
        brief = ""
    else:
        mode = "live" if summaries else str(fetched.get("mode") or "live")

    payload = {
        "ok": bool(summaries),
        "fetched_at": fetched.get("fetched_at")
        or time.strftime("%Y-%m-%d %H:%M:%S"),
        "source_stats": fetched.get("sources") or [],
        "items": summaries,
        "brief": brief,
        "error": intel_service._collect_error(fetched, candidates, model_error),
        "mode": mode,
        "raw_count": collected.get("raw_count", len(fetched.get("items") or [])),
        "candidate_count": candidate_count,
        "sent_to_model": sent_to_model,
    }
    # 和 intel.refresh 落同一份缓存：行业动态页/每日工单读到的必须和拓扑图一致。
    intel_service.save_cache(payload)

    if fallback:
        detail = "规则降级（模型未成功）"
    elif not candidates:
        detail = "候选 0 条"
    else:
        detail = f"候选 {candidate_count} → 送模型 {sent_to_model} → 最终 {len(summaries)}"

    return {
        "headline": f"最终 {len(summaries)} 条",
        "detail": detail,
        "intel": payload,
        "mode": mode,
        "fallback": fallback,
        # 规则降级 = 跑完了但模型没成功，画黄色而不是绿色。
        "state": "warn" if fallback else "done",
        "error": model_error if fallback else "",
    }


# ---------- 分支 B：自查 ----------


def _branch_selfcheck(run_id: str) -> dict:
    try:
        # 直接返回阶段结果：ticket 需要里面的 run（检查器结果）来渲染行动表。
        return _run_stage(run_id, "selfcheck", _stage_selfcheck)
    except Exception:  # noqa: BLE001
        return {}


def _stage_selfcheck() -> dict:
    """③ 自查：四个只读检查器并行跑。

    判定口径与工单 Markdown 完全一致（都走 workplan.summarize_results）：
    - 全部检查器出错 → 这个节点就是 failed，不能写「问题 0 条」；
    - 部分 skipped / 出错 → 节点仍算 done（自己没崩），但 detail 必须写出
      「未判定 N 项 / 出错 M 个」，不能只报「问题 2 条」。
    """
    run = workplan_service.run_all()
    results = {
        name: result
        for name, result in (run.get("results") or {}).items()
        if isinstance(result, dict)
    }
    summary = workplan_service.summarize_results(results)
    failed = summary["failed"]
    error = "；".join(f"{item['name']}: {item['error']}" for item in failed)

    if summary["all_failed"]:
        # 一个检查器都没给出结果时，「问题 0 条」是彻头彻尾的假绿。
        raise _StageFailure("全部检查器出错", error or "自查没有产生任何检查器结果", headline="自查失败")

    # 有检查器没判定 / 出错 → 黄色：自查跑完了，但结论不完整。
    degraded = bool(failed) or bool(summary["skipped"])
    return {
        "headline": summary["headline"],
        "detail": summary["detail"],
        "error": error,
        "run": run,
        "problems": summary["problems"],
        "failed_checkers": len(failed),
        "skipped_checkers": len(summary["skipped"]),
        "state": "warn" if degraded else "done",
    }


# ---------- 汇合：工单 ----------


def write_workplan(run: dict, run_id: str = "") -> str:
    """把工单写成 opc_reports/workplan_YYYYMMDD.md，返回文件名。

    演示模式写成 demo_workplan_YYYYMMDD.md：自查与工单在演示里是真实运行的，
    必须真的落盘，但文件名前缀要隔离，避免覆盖同一天的真实工单。

    先写临时文件再 replace：报告页随时可能读它，半截 Markdown 比「今天还没有」
    更难排查。临时文件名必须唯一（tempfile），固定 `path + ".tmp"` 会让并发
    的两次写互相截断。这里和 web/opc.py 共用 store.paths.reports_dir()：写到
    可写数据目录，onefile 重启后仍在；测试/演示用 ZT_OPC_REPORTS_DIR 指到临时目录。
    """
    directory = store_paths.reports_dir()
    os.makedirs(directory, exist_ok=True)
    # 演示工单加 demo_ 前缀：演示会真的写文件（这是「系统在做事」的证据），
    # 但不能覆盖开发者同一天的真实工单 workplan_YYYYMMDD.md。
    prefix = "demo_" if getattr(config, "DEMO_MODE", False) else ""
    name = f"{prefix}workplan_{time.strftime('%Y%m%d')}.md"
    path = os.path.join(directory, name)
    payload = dict(run)
    run_id = run_id or str(payload.get("run_id") or "")
    if run_id:
        payload["run_id"] = run_id
    fd, temp = tempfile.mkstemp(
        prefix=f".{name}.", suffix=".tmp", dir=directory
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(workplan_service.render_markdown(payload))
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise
    try:
        # 每次生成工单都记一行（演示模式由 record 自己跳过），
        # 给开发者端「最近 7 天」和自迭代实验用。
        iteration_log.record(payload, source="pipeline")
    except Exception as exc:  # noqa: BLE001 —— 工单已经落盘，记录失败单独报出来
        raise RuntimeError(
            f"工单已保存为 {name}，但自迭代记录没写进去：{type(exc).__name__}: {exc}"
        ) from exc
    return name


def _stage_ticket(branch_a: dict, branch_b: dict, run_id: str = "") -> dict:
    """④ 工单：等两条分支都结束后才执行，缺一条来源也照常落盘。

    自查分支整体失败时 run 为空，这里用一张空工单继续写——工单是每天要看的
    产物，不能因为另一个节点挂了就一条都不留。
    """
    run = branch_b.get("run") if isinstance(branch_b, dict) else None
    if not isinstance(run, dict):
        run = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": {},
            "merged": [],
            "deep": False,
        }
    run = dict(run)
    run.setdefault("generated_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    if run_id:
        run["run_id"] = run_id

    filtered = branch_a.get("filtered") if isinstance(branch_a, dict) else None
    collected = branch_a.get("collected") if isinstance(branch_a, dict) else None
    intel_data = None
    if isinstance(filtered, dict) and isinstance(filtered.get("intel"), dict):
        intel_data = filtered["intel"]
    elif isinstance(collected, dict) and isinstance(collected.get("intel"), dict):
        intel_data = collected["intel"]
    # 行动表只由检查器产生；情报单独成节，不参与排序。
    run["intel"] = intel_data

    # 行业动态 → 产品建议：模型提的、单独一栏，不会自动进行动表。
    # 失败只记原因，绝不影响工单落盘（建议是参考项）。
    suggestions: list[dict] = []
    suggestion_error = ""
    if isinstance(intel_data, dict) and intel_data.get("items"):
        try:
            suggestions, suggestion_error = intel_suggest.generate(intel_data, run)
        except Exception as exc:  # noqa: BLE001
            suggestions, suggestion_error = [], f"{type(exc).__name__}: {exc}"
        try:
            intel_suggest.save(suggestions, suggestion_error)
        except Exception:  # noqa: BLE001 —— 建议快照写不进去不影响工单
            pass
    run["intel_suggestions"] = suggestions
    run["intel_suggestions_error"] = suggestion_error

    name = write_workplan(run)
    actions = len(run.get("merged") or [])
    intel_count = len((intel_data or {}).get("items") or [])
    generated_at = str(run.get("generated_at") or "")
    return {
        "headline": f"行动 {actions} 条 + 情报 {intel_count} 条",
        # 拓扑节点里只放文件名 + 时刻；「生成于」三个字再写进去会超出卡片宽。
        "detail": (
            f"{name} · {_time_part(generated_at)}" if generated_at else name
        ),
        "file": name,
        "actions": actions,
        "intel": intel_count,
        "generated_at": generated_at,
        # 给「跑完后同步日报缓存」用：完整 run 里有检查器结果与行动表，
        # 不能只拿拓扑节点的展示字段。
        "run": run,
    }
