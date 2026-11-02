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
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import config
from services import intel as intel_service
from services import workplan as workplan_service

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
    "selfcheck": "正在跑四个检查器…",
    "ticket": "正在生成工单…",
}

# 与 web/opc.py 的报告目录口径保持一致：测试/演示可以用环境变量指到临时目录。
REPORTS_DIR_ENV = "ZT_OPC_REPORTS_DIR"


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
    key: str,
    state: str,
    *,
    started_ts: float | None = None,
    finished_ts: float | None = None,
    headline: str | None = None,
    detail: str | None = None,
    error: str | None = None,
) -> None:
    with _LOCK:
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


def _run_stage(key: str, fn, *args) -> dict:
    """执行一个阶段并维护 running→done/failed 迁移。

    阶段函数只返回展示字段；异常一律在这里收敛成节点状态。调用方（分支线程）
    自己决定要不要继续——采集失败后 filter 仍会被调用，再由 filter 自己说明
    「上游没产出」，这样分支 A 的失败不会悄悄消失。
    """
    started = time.time()
    _set_stage(
        key,
        "running",
        started_ts=started,
        finished_ts=None,
        headline="运行中…",
        detail=RUNNING_DETAILS[key],
        error="",
    )
    try:
        result = fn(*args) or {}
    except _StageFailure as exc:
        _set_stage(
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
    _set_stage(
        key,
        "done",
        finished_ts=finished,
        headline=str(result.get("headline") or "完成"),
        detail=str(result.get("detail") or ""),
        error=str(result.get("error") or ""),
    )
    if key == "ticket":
        with _LOCK:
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


def reset() -> None:
    """清空内存状态。只给测试用；正在跑时先等它结束，避免旧线程写新状态。"""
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
    return run_id


def _run_pipeline(run_id: str, force: bool) -> None:
    """两条分支并行，等齐后生成工单；ticket 本身再失败也不改前面节点的结果。"""
    branch_a: dict = {}
    branch_b: dict = {}
    try:
        pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pipeline")
        try:
            future_a = pool.submit(_branch_collect_filter, force)
            future_b = pool.submit(_branch_selfcheck)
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

        try:
            _run_stage("ticket", _stage_ticket, branch_a, branch_b)
        except Exception:  # noqa: BLE001 —— ticket 已标 failed；前面的节点保持原样
            pass
    finally:
        with _LOCK:
            # 只有本轮仍是当前 run 时才收尾；避免极端情况下旧线程结束把新 run
            # 的 running 改成 False。
            if _STATE.get("run_id") == run_id:
                _STATE["running"] = False
                _STATE["finished_ts"] = time.time()


# ---------- 分支 A：采集 → 筛选 ----------


def _branch_collect_filter(force: bool) -> dict:
    collected = None
    filtered = None
    try:
        collected = _run_stage("collect", _stage_collect, force)
    except Exception:  # noqa: BLE001
        collected = None
    try:
        filtered = _run_stage("filter", _stage_filter, collected)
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

    return {
        "headline": f"{raw_count} 条",
        "detail": detail,
        "fetched": fetched,
        "intel": None,
        "cached": False,
        "raw_count": raw_count,
    }


def _summaries_from_rules(candidates: list[dict]) -> list[dict]:
    """模型失败时的降级结果：why 留空，保留可点击的标题与链接。"""
    return [
        {
            "title": str(item.get("title") or ""),
            "link": str(item.get("link") or ""),
            "source": str(item.get("source") or ""),
            "why": "",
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
    if collected.get("cached"):
        return _cached_filter(collected.get("intel") or {})

    fetched = collected.get("fetched") or {}
    candidates = intel_service.score(fetched.get("items") or [])
    candidate_count = len(candidates)
    sent_to_model = min(candidate_count, intel_service.TOP_BEFORE_LLM)

    summaries: list[dict] = []
    model_error = ""
    if candidates:
        summaries, model_error = intel_service.summarize(candidates)

    fallback = bool(candidates) and not summaries
    if fallback:
        summaries = _summaries_from_rules(candidates)
        mode = "fallback"
    else:
        mode = "live" if summaries else str(fetched.get("mode") or "live")

    payload = {
        "ok": bool(summaries),
        "fetched_at": fetched.get("fetched_at")
        or time.strftime("%Y-%m-%d %H:%M:%S"),
        "source_stats": fetched.get("sources") or [],
        "items": summaries,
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
        "error": model_error if fallback else "",
    }


# ---------- 分支 B：自查 ----------


def _branch_selfcheck() -> dict:
    try:
        # 直接返回阶段结果：ticket 需要里面的 run（检查器结果）来渲染行动表。
        return _run_stage("selfcheck", _stage_selfcheck)
    except Exception:  # noqa: BLE001
        return {}


def _stage_selfcheck() -> dict:
    """③ 自查：四个只读检查器并行跑。单个检查器出错仍算 done。

    检查器自己的异常已经由 workplan.run_all 收敛到 results[name].error；
    只有 run_all 整体崩了（例如导入失败）才是 selfcheck failed。
    """
    run = workplan_service.run_all()
    results = {
        name: result
        for name, result in (run.get("results") or {}).items()
        if isinstance(result, dict)
    }
    total = sum(len(result.get("items") or []) for result in results.values())
    failed = [name for name, result in results.items() if not result.get("ok")]
    detail = "四个检查器正常"
    error = ""
    if failed:
        detail = f"{len(failed)} 个检查器出错"
        error = "；".join(
            f"{name}: {results[name].get('error') or '未知错误'}" for name in failed
        )
    return {
        "headline": f"四个检查器 · 问题 {total} 条",
        "detail": detail,
        "error": error,
        "run": run,
        "problems": total,
        "failed_checkers": len(failed),
    }


# ---------- 汇合：工单 ----------


def write_workplan(run: dict) -> str:
    """把工单写成 opc_reports/workplan_YYYYMMDD.md，返回文件名。

    先写临时文件再 replace：报告页随时可能读它，半截 Markdown 比「今天还没有」
    更难排查。这里用和 web/opc.py 相同的环境变量口径，测试可以指到临时目录。
    """
    directory = os.environ.get(REPORTS_DIR_ENV) or config.resource_path("opc_reports")
    os.makedirs(directory, exist_ok=True)
    name = f"workplan_{time.strftime('%Y%m%d')}.md"
    path = os.path.join(directory, name)
    temp = path + ".tmp"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(workplan_service.render_markdown(run))
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise
    return name


def _stage_ticket(branch_a: dict, branch_b: dict) -> dict:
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

    filtered = branch_a.get("filtered") if isinstance(branch_a, dict) else None
    collected = branch_a.get("collected") if isinstance(branch_a, dict) else None
    intel_data = None
    if isinstance(filtered, dict) and isinstance(filtered.get("intel"), dict):
        intel_data = filtered["intel"]
    elif isinstance(collected, dict) and isinstance(collected.get("intel"), dict):
        intel_data = collected["intel"]
    # 行动表只由检查器产生；情报单独成节，不参与排序。
    run["intel"] = intel_data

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
    }
