# -*- coding: utf-8 -*-
"""打字机思考流「逐条队列播放」验收测试（用户验收要求 #5）。

目的：证明前端轮询 → 队列 → 打字机的状态机是「逐条、顺序、缓慢」展示 4 行阶段文案，
而不是 setInterval 重复触发（同一行原地抖）或一次性全部弹出 4 行。

A 部分：把 templates/base.html 里 poll()/processQueue()/typeLine() 的状态机
       等价直译为 Python（保留原注释语义），喂给两组典型轮询快照序列：
         场景1 慢模型：step_index 0 → 1 → 2 → done(3)，阶段逐个出现；
         场景2 快模型：0 → done(3) 一步到位 —— 模拟「模型推理很快」，
                       证明即使后端一跳到底，前端仍靠 processQueue +
                       PAUSE(1200ms) 逐条放映，节奏优雅。
       用离散事件时钟（无真实 sleep）回放 setTimeout，打印消费顺序与时间差。

B 部分：后端真实集成（mock llm.chat，确定性，无需真实 Key）：
       POST /api/analyze (action=extract) → 轮询 GET /api/analyze/<task_id>
       → 断言：过程中能看到中间过渡态（读取后停在 step_index=1、再推进），
         最终 done 且 step_index=3、result_url 指向 /resume/result。

用法：python tests/e2e_typewriter_test.py
"""
import heapq
import json
import math
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# 让项目根目录进 sys.path，方便 import llm / app（与 tests/mock_e2e.py 一致）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 与 base.html 常量一一对应
PAUSE_MS = 1200           # var PAUSE = 1200（每条打完后强制停留）
TICK_MS = 40              # typeLine 每 40ms 打 2 字符
CHARS_PER_TICK = 2        # i += 2
POLL_MS = 800             # 轮询间隔 800ms

# 阶段文案从 thinking.STAGES 动态读取（与后端唯一事实源解耦；改文案不再需要同步改这里）
import thinking
STEPS_EXTRACT = list(thinking.STAGES["extract"])


def typing_ms(text: str) -> float:
    """与 typeLine 一致：len<=4 立即完成；否则每 tick 打 2 字符直至打完全部。"""
    if len(text) <= 4:
        return 0
    return math.ceil(len(text) / CHARS_PER_TICK) * TICK_MS


# ---------- 离散事件时钟：回放 setTimeout，无真实 sleep ----------
class SimClock:
    def __init__(self):
        self.now = 0.0
        self._heap = []
        self._seq = 0

    def later(self, delay_ms, fn, tag=""):
        self._seq += 1
        heapq.heappush(self._heap, (self.now + delay_ms, self._seq, fn, tag))

    def run(self):
        while self._heap:
            t, _seq, fn, _tag = heapq.heappop(self._heap)
            self.now = t
            fn()


# ---------- A：前端队列状态机直译（对应 base.html 的 poll/processQueue/typeLine） ----------
def run_frontend(snapshots, label=""):
    """按快照序列驱动前端状态机，返回播放记录。

    rec["lines"]      -> [{index, text, start_ms, end_ms}]（按出场顺序）
    rec["redirect_ms"] -> 最终跳转时刻（None 表示未触发）
    rec["queue_max"]   -> 队列曾达到的最大长度（证明在排队缓冲，不是一次性弹出）
    """
    clock = SimClock()
    queue = []            # 待播队列：轮询只追加，从不覆盖旧状态
    busy = False          # 一次只播一条（串行）
    seen_stage = -1       # 已入队的最大 stage 下标
    done_scheduled = False
    rec = {"lines": [], "redirect_ms": None, "queue_max": 0}

    def process_queue():
        nonlocal busy
        if busy or not queue:
            return
        busy = True
        item = queue.pop(0)
        rec["queue_max"] = max(rec["queue_max"], len(queue) + 1)
        if item.get("complete"):
            # 全部播完，最后停留一拍后跳转结果页
            clock.later(PAUSE_MS, lambda: rec.__setitem__("redirect_ms", clock.now), "redirect")
            return
        idx, text = item["index"], item["text"]
        start = clock.now
        td = typing_ms(text)

        def on_typed():
            nonlocal busy
            rec["lines"].append({"index": idx, "text": text,
                                 "start_ms": start, "end_ms": clock.now})
            # 这一条打完了 → 强制停留 PAUSE → 释放 busy 再取下一条。
            # 与 base.html 的 processQueue 完全一致（busy 停留后才释放，串行关键）
            def _advance(idx_):
                nonlocal busy
                busy = False
                process_queue()
            clock.later(PAUSE_MS, lambda: _advance(idx), "pause_after_" + str(idx))

        clock.later(td, on_typed, "typing_" + str(idx))

    def handle_snapshot(t):
        nonlocal seen_stage, done_scheduled
        steps = t.get("steps") or []
        steps_top = len(steps) - 1
        cur = t.get("step_index") if t.get("step_index") is not None else 0
        cur = min(cur, steps_top) if cur is not None else 0
        # 入队所有新出现的阶段（从 seenStage+1 起）；同 stage 不重复入队，也不清旧
        for s in range(seen_stage + 1, cur + 1):
            queue.append({"index": s, "text": steps[s]})
        seen_stage = max(seen_stage, cur)
        # 完成：补入剩余全部阶段 + 结束哨兵
        if t.get("status") == "done" and not done_scheduled:
            done_scheduled = True
            if seen_stage < steps_top:
                queue.append({"index": steps_top, "text": steps[steps_top]})
            queue.append({"complete": True, "url": t.get("result_url")})
        process_queue()

    for i, s in enumerate(snapshots):
        clock.later(i * POLL_MS, lambda s=s: handle_snapshot(s), "poll")
    clock.run()
    return rec


def snap(status, idx, url=None):
    d = {"status": status, "stage": STEPS_EXTRACT[idx] if 0 <= idx < len(STEPS_EXTRACT) else "",
         "steps": STEPS_EXTRACT, "step_index": idx}
    if url:
        d["result_url"] = url
    return d


# ---------- 断言与打印 ----------
passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


def play_and_report(snapshots, label):
    print(f"\n── 场景：{label} ──")
    rec = run_frontend(snapshots, label)
    for s in snapshots:
        print(f"  轮询快照: status={s['status']} step_index={s['step_index']} "
              f"stage={s.get('stage','')}")
    print(f"  前端实际播放 {len(rec['lines'])} 行（队列曾最长 {rec['queue_max']} 条在缓冲）:")
    order = []
    for i, ln in enumerate(rec["lines"]):
        gap = ln["start_ms"] - rec["lines"][i - 1]["end_ms"] if i else 0
        order.append(ln["index"])
        print(f"    [{ln['index']}] start={ln['start_ms']:>6.0f}ms  end={ln['end_ms']:>6.0f}ms  "
              f"打完停留后再出下一条 gap={gap:>4.0f}ms  {ln['text']}")
    print(f"  跳转结果页时刻 redirect_ms={rec['redirect_ms']}")
    return rec


def scenario_slow_model():
    # 阶段逐步出现：读取 → 抽取 → 匹配知识库 → 完成
    shots = [snap("running", 0), snap("running", 1),
             snap("running", 2), snap("done", 3, "/resume/result")]
    rec = play_and_report(shots, "慢模型：0→1→2→done(3) 阶段逐个出现")
    check("逐条按序出场，4 行顺序 = [0,1,2,3]",
          [ln["index"] for ln in rec["lines"]] == [0, 1, 2, 3])
    check("非一次性弹出（队列峰值有缓冲，且行序由队列串行拉取）", rec["queue_max"] >= 2)
    check("4 行之间互不重叠（串行，前一行打完才开后一行）",
          all(rec["lines"][i]["end_ms"] + PAUSE_MS == rec["lines"][i + 1]["start_ms"]
              for i in range(len(rec["lines"]) - 1)))
    if len(rec["lines"]) >= 2:
        gap0 = rec["lines"][1]["start_ms"] - rec["lines"][0]["start_ms"]
        check(f"节奏控制：相邻两行开始间隔 {gap0:.0f}ms ≥ 1200ms（模型再快也留足演示拍）",
              gap0 >= PAUSE_MS and gap0 >= 1200)
    check("最终跳转结果页", rec["redirect_ms"] is not None)
    return rec


def scenario_fast_model():
    # 模型一瞬间返回：第一个快照就是 done(3)。这正是不加队列时的 Bug 场景——
    # 旧前端会"开始时一行，结束突然弹出 4 行"。队列 + PAUSE 让它照样逐条放映。
    shots = [snap("done", 3, "/resume/result")]
    rec = play_and_report(shots, "快模型：0→done(3) 一步到位（模型推理很快）")
    check("即便后端一跳到底，4 行仍逐条按序出场", [ln["index"] for ln in rec["lines"]] == [0, 1, 2, 3])
    # 峰值 = 等待中的文本行数 + 1（complete 哨兵也排在队列里），所以 >= 3 即有缓冲，
    # 说明 4 行不是一次全显示，而是在队列里排队、逐条拉取
    check("不是一次性全部弹出（4 行在队列缓冲中排队，峰值>=3）", rec["queue_max"] >= 3)
    check("串行：相邻行 start 间隔 >= typing+1200ms，互不重叠",
          all(rec["lines"][i]["end_ms"] + PAUSE_MS <= rec["lines"][i + 1]["start_ms"]
              for i in range(len(rec["lines"]) - 1)))
    if len(rec["lines"]) >= 4:
        spans = sorted(ln["start_ms"] for ln in rec["lines"])
        # 总放映时长 = 相邻行起始时刻之间的 3 段间隔之和；
        # 每段间隔 = 上一行打字时长 + 强制停留 1200ms（最后一行自身打字不计入行间间隔）
        total = sum(typing_ms(STEPS_EXTRACT[i]) for i in range(3)) + 3 * PAUSE_MS
        check(f"总放映时长 {spans[-1] - spans[0]:.0f}ms = 前 3 行打字 + 3 次 1200ms 停留（缓慢、有节奏）",
              abs((spans[-1] - spans[0]) - total) < 10)
    check("最终跳转结果页", rec["redirect_ms"] is not None)
    return rec


# ---------- B：后端真实集成（mock llm.chat，确定性） ----------
MOCK_STRUCTURED = {
    "basic": {"name": "张三", "phone": "13800000000", "email": "zhangsan@example.com",
              "school": "北京大学", "major": "计算机科学与技术", "degree": "本科", "graduation_year": "2026"},
    "education": [{"time": "2022-2026", "school": "北京大学", "major": "计算机科学与技术", "detail": "GPA 3.4/4.0"}],
    "experience": [{"time": "2025.06-2025.09", "org": "某科技有限公司", "role": "后端开发实习生",
                    "detail": "负责公司内部管理系统的后端接口开发；参与数据库设计"}],
    "projects": [{"time": "2024.10-2025.01", "name": "校园二手交易平台", "role": "后端开发",
                  "detail": "负责后端 API 编写；使用 Flask + MySQL"}],
    "skills": ["Python", "Flask", "MySQL", "Git"],
    "summary": "本人学习能力强，做事认真负责。",
}

FAKE_RESUME = """姓名：张三
电话：13800000000
邮箱：zhangsan@example.com

【教育背景】
北京大学 · 计算机科学与技术 · 本科 · 2026届
GPA 3.4/4.0

【技能】
Python, Flask, MySQL, Git
"""


def run_backend_integration():
    import llm as llm_module

    def _mock_chat(system, user, **kwargs):
        # 慢一点：给轮询留出观察中间过渡态的窗口（等同于"模型正在推理"）
        if "简历解析助手" in system:
            time.sleep(0.6)
            return json.dumps(MOCK_STRUCTURED, ensure_ascii=False)
        return '{"ok": true}'

    llm_module.chat = _mock_chat  # 全局替换，无需真实 Key

    import app as app_module
    c = app_module.app.test_client()
    print("\n── B：后端真实集成（mock llm.chat，poll 观察状态流转）──")
    r = c.post("/api/analyze", data={"action": "extract", "resume_text": FAKE_RESUME})
    body = r.get_json()
    check("POST /api/analyze 返回 task_id", r.status_code == 200 and body.get("task_id"))

    task_id = body["task_id"]
    seen = []          # 相邻去重的状态变迁序列
    last = None
    deadline = time.time() + 8
    while time.time() < deadline:
        snap = c.get(f"/api/analyze/{task_id}").get_json()
        key = (snap["status"], snap["step_index"])
        if not seen or seen[-1]["key"] != key:
            seen.append({"key": key, "stage": snap.get("stage", "")})
        last = snap
        if snap["status"] == "done":
            break
        time.sleep(0.02)

    for s in seen:
        print(f"  过渡态: status={s['key'][0]:<8} step_index={s['key'][1]} stage={s['stage']}")

    check("过程中出现中间过渡态 step_index=1（读取后、调模型前就地推进）",
          any(s["key"][0] == "running" and s["key"][1] == 1 for s in seen))
    check("最终 done 且 step_index=3（不卡在阶段 1）",
          last and last.get("status") == "done" and last.get("step_index") == 3)
    check("result_url 指向 /resume/result", last and str(last.get("result_url") or "").endswith("/resume/result"))
    return seen


if __name__ == "__main__":
    print("=" * 64)
    print("职途AI 打字机「逐条队列播放」验收：")
    print("  ✓ 目标：逐条、顺序、缓慢展示 4 行阶段文案")
    print("  ✓ 反例：setInterval 重复触发 / 一次性全部弹出")
    print("=" * 64)

    scenario_slow_model()
    scenario_fast_model()

    run_backend_integration()

    print(f"\n结果：{passed} 通过 / {failed} 失败")
    if failed:
        sys.exit(1)
    print("验收通过：前端逐条队列播放 + 后端逐步推进，节奏受 PAUSE 控制。")
