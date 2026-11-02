# -*- coding: utf-8 -*-
"""智能体思考流：任务存储 + 后台线程执行 + 阶段进度。

前端把原本同步的表单提交改为：POST /api/analyze 创建一个异步任务 → 后台线程
跑对应的 LLM service → 前端轮询 GET /api/analyze/<task_id> 拿状态与阶段文案，
实现「打字机思考流」进度展示。

设计对齐 app.py 的既有模式：
- 任务存模块级 dict（同 _SESSIONS），带 TTL 惰性清理，不落盘。
- 结果写回会话字段，完成后前端跳到既有只读回溯路由渲染，零重复渲染代码。
- 后台线程内调用 llm.chat，捕获 LLMError 写回 error 状态。
"""
import logging
import threading
import time

# 思考流调试日志：肉眼观察 task_store 状态流转（用户/开发排查用）。
# 仅监听模块级 logger，不污染全局；打包后默认 INFO，可通过环境变量关闭。
_logger = logging.getLogger("zhitu.thinking")
if not _logger.handlers:
    _logger.addHandler(logging.StreamHandler())
_logger.setLevel(logging.INFO)
_logger.propagate = False

def _log(msg):
    _logger.info("[thinking] %s", msg)

# 任务状态：task_id -> dict
# {status: pending/running/done/error, stage: 当前阶段名,
#  steps: [阶段名...], result_url: 完成后的跳转地址,
#  message: 错误信息, created_at: 时间戳}
_TASKS: dict[str, dict] = {}

# 任务存储锁：保护 _TASKS 的所有读写/遍历/清理（后台线程 + 轮询线程并发访问）。
# 用 RLock 允许嵌套调用（run_task 的 _go -> complete_task 等重入）。
# 锁内只做内存操作（µs 级），LLM/网络等耗时调用绝不持锁。
_TASKS_LOCK = threading.RLock()

# 一次性任务最长存活（秒）：思考流通常 10-30s，完成后足够前端拿到即可回收
_TASK_TTL_SECONDS = 10 * 60

# 任务执行超时硬上限（秒）：LLM 最坏 4 次重试 × 60s = 240s，留余量取 300。
# 看门狗用它把「卡在 running」的僵尸任务强制置为 error，杜绝前端永久轮询。
MAX_TASK_SECONDS = 300

# 阶段进度文案（action -> [阶段文案...]），前端逐个动画展示。
# 语义契约（勿改段数与每段含义，app.py handler 按此下标推进 set_stage）：
#   0 = 读取输入  1 = LLM 主处理（最耗时，承载等待感）  2 = 知识库检索/收尾  末 = 完成（complete_task 自动补）
# 文案用「第一人称 agent」叙事，让用户感到是智能体在替他逐件干活（E6 方案 C1）。
STAGES = {
    "extract":   ["🔍 正在读取你的简历…", "🧠 我在逐段拆解：教育/经历/技能…", "📊 正在比对本地知识库…", "✅ 简历已解析"],
    "diagnose":  ["🔍 正在读取你的简历…", "🧠 我在逐条审视：量化、关键词、表达…", "📊 正在比对你的简历硬伤…", "✅ 诊断完成"],
    "match":     ["🔍 正在读取你的简历与 JD…", "🧠 我在逐项比对 JD 要求与你的经历…", "📊 正在检索目标岗位关键词…", "✅ 匹配分析完成"],
    "questions": ["🔍 正在读取你的简历与 JD…", "🧠 我在结合经历推演面试官会问什么…", "📊 正在提取可考的知识点…", "✅ 面试问题已生成"],
    "evaluate":  ["🔍 正在读取你的回答…", "🧠 我在逐题核对你是否讲清逻辑…", "📊 正在对照 STAR 与岗位要求…", "✅ 评估完成"],
    "optimize":  ["🔍 正在读取你的简历…", "🧠 我在逐行重写：措辞、数字、关键词…", "📊 正在对齐知识库建议…", "✅ 简历已优化"],
    "build":     ["🔍 正在读取你的回答…", "🧠 我在重组素材、串联经历…", "📊 正在按结构生成…", "✅ 简历已生成"],
}


def new_task(action: str) -> str:
    task_id = _gen_task_id()
    steps = STAGES.get(action, ["🧠 正在分析…", "✅ 完成"])
    with _TASKS_LOCK:
        _TASKS[task_id] = {
            # action 是任务看板唯一能显示「这是什么任务」的字段：阶段文案
            # （“正在读取你的简历…”）在诊断/优化/出题里是重复的，没有它
            # 页面上只能看到一条条长得一样的进度。
            "action": action,
            "status": "pending",
            "stage": steps[0] if steps else "🧠 正在分析…",
            "steps": steps,
            "step_index": 0,
            "result_url": None,
            "message": None,
            "created_at": time.time(),
            "finished_at": None,
        }
    _log(f"new_task action={action} task_id={task_id} steps={steps}")
    return task_id


def _gen_task_id() -> str:
    import secrets
    return secrets.token_hex(8)


def get_task(task_id: str) -> dict | None:
    # 锁内取任务并一次性构造返回快照，避免并发下读到 complete_task 的字段中间态（R6）
    with _TASKS_LOCK:
        rec = _TASKS.get(task_id)
        if rec is None:
            return None
        # steps 是只读列表（后台线程不 append），可直接返回引用；其余字段逐个拷贝成快照
        return {
            "status": rec["status"],
            "stage": rec["stage"],
            "steps": rec["steps"],
            "step_index": rec.get("step_index", 0),
            "result_url": rec.get("result_url"),
            "message": rec.get("message"),
            "cached": rec.get("cached", False),  # 是否命中缓存（前端据此显示「缓存命中」）
        }


def snapshot_tasks(limit: int = 20) -> list[dict]:
    """开发者任务看板用的快照：按创建时间倒序，最多 limit 条。

    为什么不直接在路由里读 _TASKS：后台线程随时可能写 status/stage，直接遍历
    会读到字段中间态；这里统一在锁内拷贝，页面拿到的每条都是自洽的。
    TTL 清理也留在 thinking 自己手里（cleanup_expired），看板不另写一套过期规则。
    """
    cleanup_expired()
    now = time.time()
    with _TASKS_LOCK:
        rows = []
        for task_id, rec in _TASKS.items():
            created = float(rec.get("created_at") or 0)
            finished = rec.get("finished_at")
            # 已结束的任务停在结束时刻；进行中的任务用当前时间。
            end = float(finished) if finished else now
            steps = list(rec.get("steps") or [])
            index = int(rec.get("step_index") or 0)
            rows.append(
                {
                    "task_id": task_id,
                    "action": str(rec.get("action") or ""),
                    "status": str(rec.get("status") or "pending"),
                    "stage": str(rec.get("stage") or ""),
                    "steps": steps,
                    "step_index": index,
                    "step_current": min(max(index + 1, 1), max(len(steps), 1)),
                    "step_total": len(steps),
                    "result_url": rec.get("result_url"),
                    "message": rec.get("message"),
                    "created_at": created,
                    "elapsed_seconds": max(0, int(round(end - created))) if created else 0,
                }
            )
    rows.sort(key=lambda row: row["created_at"], reverse=True)
    return rows[: max(0, int(limit))]


def set_stage(task_id: str, index: int):
    """推进到第 index 个阶段文案（用于后台线程标记进度）。"""
    with _TASKS_LOCK:
        rec = _TASKS.get(task_id)
        if rec is None:
            return
        steps = rec.get("steps", [])
        if 0 <= index < len(steps):
            rec["step_index"] = index
            rec["stage"] = steps[index]
            _log(f"set_stage task_id={task_id} index={index} stage={steps[index]}")


def fail_task(task_id: str, message: str):
    with _TASKS_LOCK:
        rec = _TASKS.get(task_id)
        if rec is None:
            return
        rec["status"] = "error"
        rec["message"] = message
        # 记下结束时刻：看板展示「已耗时」时，已完成任务应停在结束那一刻，
        # 而不是随着页面刷新一直涨到 TTL 过期。
        rec["finished_at"] = time.time()


def mark_cached(task_id: str):
    """标记本次任务命中缓存（前端据此展示「缓存命中，未调用模型」）。"""
    with _TASKS_LOCK:
        rec = _TASKS.get(task_id)
        if rec is None:
            return
        rec["cached"] = True
        # 命中缓存时阶段仍按 STAGES 正常推进（前端打字机照常播放，但首行替换为命中提示）
        _log(f"mark_cached task_id={task_id}")


def complete_task(task_id: str, result_url: str):
    with _TASKS_LOCK:
        rec = _TASKS.get(task_id)
        if rec is None:
            return
        steps = rec.get("steps", [])
        # 关键：把 step_index 同步推进到最后一个阶段，让 task_store 内部状态一致，
        # 前端 t.steps[t.step_index] 与 t.stage 才不会互相对不上（Bug1 修复）。
        rec["step_index"] = max(0, len(steps) - 1)
        rec["stage"] = steps[-1] if steps else "✅ 完成"
        rec["status"] = "done"
        rec["result_url"] = result_url
        rec["finished_at"] = time.time()
        _log(f"complete_task task_id={task_id} step_index={rec['step_index']} stage={rec['stage']} result_url={result_url}")


def run_task(task_id: str, runner, app=None):
    """在后台线程执行 runner(task_id)，完成后更新任务状态。

    app 非空时在工作线程内建立 Flask 应用上下文，让 runner 中的 url_for 可用。

    严格兜底（保证前端轮询永不卡死）：
    - 捕获 BaseException（不止 Exception），任何错误都立刻把任务置为 error。
    - 额外启动看门狗线程：若任务超过 MAX_TASK_SECONDS 仍未结束（如 LLM 网络
      阻塞/无限重试），强制置为 error，杜绝前端永远轮询同一个 running 任务。
    """
    def _go():
        with _TASKS_LOCK:
            rec = _TASKS.get(task_id)
            if rec is None:
                return
            rec["status"] = "running"

        def _body():
            result_url = runner(task_id)
            complete_task(task_id, result_url)

        try:
            if app is not None:
                # 注意：必须用 test_request_context 而不是 app_context——
                # url_for 需要 request context（对带参数的 endpoint 路由），
                # 只有 app_context 时 url_for("endpoint") 会抛
                # "Unable to build URLs outside an active request"。
                with app.test_request_context("/"):
                    _body()
            else:
                _body()
        except BaseException as e:  # 任何错误（含边缘 BaseException）都转 error
            fail_task(task_id, str(e))
        finally:
            # 清理过期任务（惰性，顺带回收旧任务）
            cleanup_expired()

    t = threading.Thread(target=_go, name=f"analyze-{task_id}")
    t.daemon = True
    t.start()

    # 看门狗：运行超过时限仍 running → 强制 error（防止僵尸任务卡死前端轮询）
    _start_watchdog(task_id)


def _start_watchdog(task_id: str) -> None:
    """后台看门狗线程：超过 MAX_TASK_SECONDS 仍为 running → 强制置 error。

    由于 LLM 调用是阻塞式的，执行线程无法中断它；看门狗在超时后把状态
    改为 error，前端轮询立即终止并展示错误信息。
    """
    def _watch():
        deadline = time.time() + MAX_TASK_SECONDS
        while time.time() < deadline:
            with _TASKS_LOCK:
                rec = _TASKS.get(task_id)
                if rec is None:
                    return  # 任务已被清理
                if rec.get("status") in ("done", "error"):
                    return  # 已正常结束，无需干预
            time.sleep(1.0)
        # 超时仍 running → 强制 error（fail_task 内部自行加锁）
        fail_task(task_id, "分析超时：后台任务超过 {} 秒未完成，请检查网络或稍后重试。".format(MAX_TASK_SECONDS))

    threading.Thread(target=_watch, name=f"watchdog-{task_id}", daemon=True).start()


def cleanup_expired():
    """惰性清理超过 TTL 的任务，防止内存无限增长。"""
    now = time.time()
    with _TASKS_LOCK:
        expired = [
            tid for tid, rec in _TASKS.items()
            if now - rec.get("created_at", 0) > _TASK_TTL_SECONDS
        ]
        for tid in expired:
            _TASKS.pop(tid, None)
