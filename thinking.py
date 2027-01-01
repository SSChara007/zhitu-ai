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

import config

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

# 会话级「代」（generation）：每次新建任务给该 sid 的代数 +1。
# 2027-01-02 干净评审 P2-3：看门狗判死、或同一会话又起了新任务之后，旧线程
# 就算跑完也不许把结果写回会话——否则新旧两次结果谁覆盖谁看谁先结束。
_GENERATIONS: dict[str, int] = {}
# 后台线程里记着「我正在替哪个任务干活」，用来判定自己是否已被新任务取代。
_LOCAL = threading.local()

# 会话「输入版本」：简历 / JD 内容一变就 +1。任务建时记下 epoch，写回前比对——
# 2027-01-02 第三轮评审 P1-1：代数只按 (sid, action) 记，挡不住「换了输入但没起
# 同动作新任务」的迟到写回（后台诊断跑旧简历，用户上传新简历后旧诊断仍写回）。
_EPOCH: dict[str, int] = {}

# 任务存储锁：保护 _TASKS 的所有读写/遍历/清理（后台线程 + 轮询线程并发访问）。
# 用 RLock 允许嵌套调用（run_task 的 _go -> complete_task 等重入）。
# 锁内只做内存操作（µs 级），LLM/网络等耗时调用绝不持锁。
_TASKS_LOCK = threading.RLock()

# 一次性任务最长存活（秒）：思考流通常 10-30s，完成后足够前端拿到即可回收
_TASK_TTL_SECONDS = 10 * 60

# 任务执行超时硬上限（秒）：按当前 LLM 预算推导，别再写死一个和调用预算打架的数字。
# 单次 chat 最坏 = LLM_TIMEOUT_SECONDS × LLM_MAX_RETRIES（+ 少量退避）；评估类
# 任务还会外层再试一轮 → ×2，再留 60 秒余量。默认 45×3×2+60 = 330 秒。
# 看门狗用它把「卡在 running」的僵尸任务强制置为 error，杜绝前端永久轮询。
MAX_TASK_SECONDS = max(
    300,
    int(getattr(config, "LLM_TIMEOUT_SECONDS", 60))
    * int(getattr(config, "LLM_MAX_RETRIES", 4))
    * 4
    + 60,
)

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


def new_task(action: str, sid: str = "", fingerprint: str = "") -> str:
    task_id = _gen_task_id()
    steps = STAGES.get(action, ["🧠 正在分析…", "✅ 完成"])
    with _TASKS_LOCK:
        gen = 0
        if sid:
            # 代数按 (sid, action) 记（2027-01-02 验收修复 P1-1）：以前按 sid，
            # 同一会话的两个标签页同时跑「诊断」与「岗位匹配」会互相判死，
            # 合法的并发任务有一个被丢弃。
            gen_key = (sid, action)
            gen = _GENERATIONS.get(gen_key, 0) + 1
            _GENERATIONS[gen_key] = gen
        _TASKS[task_id] = {
            # action 是任务看板唯一能显示「这是什么任务」的字段：阶段文案
            # （“正在读取你的简历…”）在诊断/优化/出题里是重复的，没有它
            # 页面上只能看到一条条长得一样的进度。
            "action": action,
            # sid + fingerprint 用于在途任务去重（同一会话、同一输入、同一动作
            # 正在跑时，重复提交复用同一个 task_id，不再重复扣一次模型费）。
            "sid": sid or "",
            "fingerprint": fingerprint or "",
            # 建任务时该 sid 的代数：写回会话前拿它和 _GENERATIONS 比对。
            "gen": gen,
            # 建任务时的输入版本：写回前还要和 _EPOCH 比对（简历/JD 变了就过期）。
            "epoch": _EPOCH.get(sid, 0) if sid else 0,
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


def start_task(action: str, sid: str = "", fingerprint: str = "") -> tuple[str, bool]:
    """（去重后）新建任务。返回 (task_id, 是否新建)。

    同一 sid + action + fingerprint（输入内容的哈希）已有 pending/running 中的任务时，
    直接复用那个 task_id——用户双击「生成」不会再并发跑两份付费调用。
    fingerprint 为空时不做去重（测试/旧调用方）。
    """
    with _TASKS_LOCK:
        if fingerprint:
            for tid, rec in _TASKS.items():
                if not (
                    rec.get("sid") == (sid or "")
                    and rec.get("action") == action
                    and rec.get("fingerprint") == fingerprint
                    and rec.get("status") in ("pending", "running")
                ):
                    continue
                # 2027-01-02 评审 P1-2：在途任务若已经过期（输入版本变了 / 同动作代数被
                # 新任务取代），不能复用它——复用了它，旧任务随后被判 stale，新请求
                # 等于没跑。过期就继续找/新建。
                if (rec.get("epoch") or 0) != _EPOCH.get(sid, 0):
                    continue
                if rec.get("gen") and rec.get("gen") != _GENERATIONS.get((sid, action), 0):
                    continue
                return tid, False
        return new_task(action, sid=sid, fingerprint=fingerprint), True


def current_task_id() -> str:
    """当前线程正在替哪个异步任务干活（同步请求线程里是空串）。"""
    return getattr(_LOCAL, "task_id", "")


def task_is_stale(sid) -> bool:
    """当前线程跑的任务是否已被同一会话的新任务取代。

    同步路由（没有任务上下文）恒为 False；后台线程的 gen 比对 _GENERATIONS。
    """
    tid = current_task_id()
    sid = str(sid or "")
    if not tid or not sid:
        return False
    with _TASKS_LOCK:
        rec = _TASKS.get(tid)
        if not rec:
            return False
        # 看门狗已经把任务判成 error：线程晚点跑完也不许再写会话。
        if rec.get("status") == "error":
            return True
        # 简历/JD 换过（输入版本 +1）→ 旧输入算出的结果一律作废。
        if (rec.get("epoch") or 0) != _EPOCH.get(sid, 0):
            return True
        gen = rec.get("gen") or 0
        if not gen:
            return False
        return gen != _GENERATIONS.get((sid, rec.get("action") or ""), 0)


def epoch_of(sid) -> int:
    """该会话当前的输入版本（没有则 0）。"""
    return _EPOCH.get(str(sid or ""), 0)


def bump_epoch(sid) -> int:
    """会话的输入版本 +1（简历 / JD 内容变了就调）。返回新的 epoch。

    如果当前线程正在替这个会话跑任务（例如异步「保存并去诊断」改了简历、异步 build
    生成了新简历），同步把这个任务记录的 epoch 也更新到新版本——它是改输入的
    那一方，不能把自己判过期；其它正在跑的旧任务则全部过期。
    """
    sid = str(sid or "")
    if not sid:
        return 0
    with _TASKS_LOCK:
        val = _EPOCH.get(sid, 0) + 1
        _EPOCH[sid] = val
        tid = current_task_id()
        if tid:
            rec = _TASKS.get(tid)
            if rec and (rec.get("sid") or "") == sid:
                rec["epoch"] = val
        return val


def forget_session(sid) -> None:
    """会话被回收 / 清空时顺手删掉该 sid 的代数与输入版本记录。"""
    sid = str(sid or "")
    with _TASKS_LOCK:
        _EPOCH.pop(sid, None)
        for key in [k for k in _GENERATIONS if isinstance(k, tuple) and k[0] == sid]:
            _GENERATIONS.pop(key, None)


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
            "error_link": rec.get("error_link") or "",
            "error_link_text": rec.get("error_link_text") or "",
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


def fail_task(task_id: str, message: str, link: str = "", link_text: str = ""):
    """把任务置为 error。link/link_text 是可选的结构化动作（前端用 DOM 生成链接，
    不再把 <a> 拼进 message 里 —— 2027-01-02 评审 P2-2）。"""
    with _TASKS_LOCK:
        rec = _TASKS.get(task_id)
        if rec is None:
            return
        rec["status"] = "error"
        rec["message"] = message
        rec["error_link"] = link or ""
        rec["error_link_text"] = link_text or ""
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
        if rec.get("status") == "error":
            # 看门狗（或外层异常）已经把这个任务标成 error，前端也已经看到错误。
            # 后台线程晚些跑完时不能偷偷改回 done：用户可能已经重试，两次结果谁算数
            # 说不清。只记日志、保留 error。
            _log(f"complete_task ignored (task already error) task_id={task_id}")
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
        _LOCAL.task_id = task_id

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
            fail_task(
                task_id,
                str(e),
                link=str(getattr(e, "link", "") or ""),
                link_text=str(getattr(e, "link_text", "") or ""),
            )
        finally:
            _LOCAL.task_id = ""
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
