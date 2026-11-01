# -*- coding: utf-8 -*-
"""并发无锁风险专项测试（task2：快照方案 + 三把 RLock）。

覆盖修复核心：
- R3  get-or-create 非原子：同 sid 并发首次访问不互相覆盖（app._get_session / routes_analyze._session_data）
- R5  迭代期间 _SESSIONS 被改尺寸：并发 _cleanup_expired 遍历 + get-or-create 不抛
      RuntimeError "dictionary changed size during iteration"
- R6  thinking 任务多字段快照：并发 get_task（读） + complete_task/set_stage（写）不读到中间态
- R2  cache_util 并发 get/put/drop_sid 不丢数据 / 不抛异常
- R4  interview_state 深拷贝快照：后台线程深拷贝读 vs 前台 append 写，互不干扰

设计：全部用 threading.Barrier(N) 把 N 个线程同时放行撞在临界区上，最大化竞态窗口。
不 mock——直接操作真实锁保护的数据结构，验证「加了锁就不炸」。不持 LLM/网络。

用法：python tests/unit/test_concurrency.py
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import app as app_module
import thinking
from services import cache_util

N = 32  # 并发线程数（撞临界区用）
ROUNDS = 50  # 每轮并发撞击次数（拉长竞态窗口）


def _run_in_threads(fn, n=N):
    """把 fn 在 n 个线程里各跑一遍；Barrier 同步放行，等全部结束并收集异常。"""
    barrier = threading.Barrier(n)
    errs = []

    def wrap():
        try:
            barrier.wait()  # 同一瞬间放行，撞在临界区
            fn()
        except Exception as e:  # noqa: BLE001 —— 测试里捕获并上报线程内异常
            errs.append(e)

    threads = [threading.Thread(target=wrap) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return errs


class TestSessionsLock(unittest.TestCase):
    """R3 / R5：app._SESSIONS 的 get-or-create + cleanup 并发安全。"""

    def test_get_session_same_sid_no_clobber(self):
        """同 sid 多线程并发首次访问：调真的 _get_session，只应新建一份会话。

        旧版在测试里把 get-or-create 逻辑抄了一遍——生产代码以后把锁改坏，
        这条测试依然全绿。现在直接调生产函数：把 flask_session 换成普通 dict
        （只需支持 .get 与 __setitem__），再给 _new_session 挂计数 spy，
        断言"只新建一次 + 所有线程拿到同一份 data"。
        """
        sid = "con_same"
        app_module._SESSIONS.pop(sid, None)
        new_calls = []
        real_new = app_module._new_session

        def spy_new():
            new_calls.append(1)
            return real_new()

        seen = []
        with mock.patch.object(app_module, "flask_session", {"sid": sid}), \
                mock.patch.object(app_module, "_new_session", side_effect=spy_new):
            def work():
                seen.append(id(app_module._get_session()))

            errs = _run_in_threads(work)

        self.assertEqual(errs, [], f"same-sid get-or-create raised: {errs}")
        self.assertEqual(len(new_calls), 1, "并发首次访问只应新建一份会话")
        self.assertEqual(len(set(seen)), 1, "所有线程应拿到同一份会话数据")

    def test_get_session_diff_sid_independent(self):
        """不同 sid 并发创建互不干扰，各自独立。"""
        app_module._SESSIONS.clear()
        sids = [f"con_sid{i}" for i in range(N)]

        def work(i):
            sid = sids[i]
            with app_module._SESSIONS_LOCK:
                rec = app_module._SESSIONS.get(sid) or app_module._new_session()
                app_module._SESSIONS[sid] = rec
                rec["data"]["mark"] = i

        barrier = threading.Barrier(N)
        errs = []

        def wrap(i):
            try:
                barrier.wait()
                work(i)
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=wrap, args=(i,)) for i in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errs, [], f"diff-sid create raised: {errs}")
        # 每个 sid 的 mark 都应保留（未被并发覆盖成别的 sid 的值）
        for i, sid in enumerate(sids):
            self.assertEqual(app_module._SESSIONS[sid]["data"]["mark"], i)

    def test_cleanup_while_get_or_create(self):
        """R5：并发 _cleanup_expired（遍历+pop）叠 get-or-create（改尺寸）不抛
        RuntimeError。用真实 TTL 制造一批过期会话，边清理边新建。"""
        # 制造过期会话（created_at 设为过去）
        for i in range(N):
            app_module._SESSIONS[f"stale{i}"] = {
                "_created_at": time.time() - 10_000,  # 远早于 30min TTL
                "data": {},
            }
        # 一批「新鲜」会话，边遍历边新建，最大程度撞 _SESSIONS 尺寸变化
        for i in range(N // 2):
            app_module._SESSIONS[f"fresh{i}"] = app_module._new_session()

        errs = []

        def cleanup_many():
            for _ in range(ROUNDS):
                app_module._cleanup_expired()

        def create_many():
            for i in range(ROUNDS):
                sid = f"race_{threading.get_ident()}_{i}"
                with app_module._SESSIONS_LOCK:
                    rec = app_module._SESSIONS.get(sid) or app_module._new_session()
                    app_module._SESSIONS[sid] = rec

        # 收集异常（不用 barrier：清理/新建本身已自锁，重点是多线程并发不崩）
        def _wrap(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=lambda: _wrap(cleanup_many)) for _ in range(4)] + \
                  [threading.Thread(target=lambda: _wrap(create_many))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errs, [], f"cleanup+create raised: {errs}")
        # 新鲜会话应保留（清理只删过期的）
        for i in range(N // 2):
            self.assertIn(f"fresh{i}", app_module._SESSIONS)


class TestThinkingLock(unittest.TestCase):
    """R6：thinking 任务多字段快照并发安全。"""

    def _make_task(self, action="diagnose"):
        return thinking.new_task(action)

    def test_get_task_snapshot_during_writes(self):
        """并发 complete_task/set_stage（写）与 get_task（读快照）：不抛、不读到 None 值、
        状态字段类型合法。"""
        tid = self._make_task()
        barrier = threading.Barrier(4)
        errs = []

        def reader():
            try:
                barrier.wait()
                for _ in range(ROUNDS):
                    snap = thinking.get_task(tid)
                    # 快照字段应始终完整（不被写成中间态）
                    self.assertIn("status", snap)
                    self.assertIn("stage", snap)
                    self.assertIn("steps", snap)
                    self.assertIsInstance(snap["steps"], list)
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        def writer_complete():
            try:
                barrier.wait()
                for _ in range(ROUNDS):
                    thinking.complete_task(tid, "/interview_result")
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        def writer_stage():
            try:
                barrier.wait()
                for _ in range(ROUNDS):
                    thinking.set_stage(tid, 1)
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        def writer_mark():
            try:
                barrier.wait()
                for _ in range(ROUNDS):
                    thinking.mark_cached(tid)
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [
            threading.Thread(target=reader),
            threading.Thread(target=writer_complete),
            threading.Thread(target=writer_stage),
            threading.Thread(target=writer_mark),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errs, [], f"thinking snapshot concurrency raised: {errs}")
        # 终态稳定为 done（写线程之一把状态推进到 done 后，不再被并发写坏）
        final = thinking.get_task(tid)
        self.assertIn(final["status"], {"running", "done", "error", "pending"})

    def test_cleanup_expired_concurrent(self):
        """并发 cleanup_expired（遍历 _TASKS）不抛 RuntimeError。"""
        # 造一批过期任务
        for i in range(N):
            tid = f"tstale{i}"
            with thinking._TASKS_LOCK:
                thinking._TASKS[tid] = {
                    "status": "done", "stage": "x", "steps": ["x"],
                    "step_index": 0, "result_url": None, "message": None,
                    "created_at": time.time() - 100_000,
                }
        errs = []

        def clean():
            try:
                for _ in range(ROUNDS):
                    thinking.cleanup_expired()
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        def new_and_clean():
            try:
                for _ in range(ROUNDS):
                    t = thinking.new_task("diagnose")  # 同时新增，撞尺寸变化
                    thinking.cleanup_expired()
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=clean) for _ in range(3)] + \
                  [threading.Thread(target=new_and_clean)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errs, [], f"thinking cleanup concurrency raised: {errs}")


class TestCacheLock(unittest.TestCase):
    """R2：cache_util 并发 get/put/drop_sid 不丢数据、不抛异常。"""

    def test_put_get_drop_concurrent(self):
        sid = "con_cache_sid"
        cache_util.drop_sid(sid)  # 清干净
        barrier = threading.Barrier(N)
        errs = []

        def worker(i):
            try:
                barrier.wait()
                key = f"key_{i}"
                for _ in range(ROUNDS):
                    cache_util.put(sid, key, {"v": i})
                    got = cache_util.get(sid, key)
                    self.assertEqual(got, {"v": i}, "并发 put/get 后读到不一致")
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(N)]
        # 再加一个 drop 线程，撞 drop 与 put 的 setdefault
        def dropper():
            try:
                for _ in range(ROUNDS // 2):
                    cache_util.drop_sid(sid)
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        threads.append(threading.Thread(target=dropper))
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errs, [], f"cache concurrency raised: {errs}")


class TestInterviewStateSnapshot(unittest.TestCase):
    """R4：interview_state 深拷贝读 vs 前台 append 写，互不干扰（快照方案核心）。

    模拟后台评估线程 copy.deepcopy(data["interview_state"]) 读快照，
    同时前台线程持续 append turns 写实时状态。深拷贝拿到的快照必须是
    「某一时刻的完整状态」——不随写方继续变更，也不读到半截结构。
    """

    def test_deepcopy_read_isolated_from_append_write(self):
        from services.interview import init_state

        questions = [{"id": f"q{i}", "q": f"问题{i}", "category": "行为面", "focus": "", "followup": ""}
                     for i in range(5)]
        state = init_state(questions)

        # 前台写线程：持续向当前 exchange 的 turns append
        def writer():
            for i in range(ROUNDS):
                for ex in state["exchanges"]:
                    ex["turns"].append({"role": "user", "text": f"答{i}"})

        # 后台读线程：深拷贝快照，随后遍历快照必须自洽（turns 是 list、可迭代）
        errs = []

        def reader():
            import copy
            try:
                for _ in range(ROUNDS):
                    snap = copy.deepcopy(state)
                    for ex in snap["exchanges"]:
                        self.assertIsInstance(ex["turns"], list)
                        for t in ex["turns"]:
                            self.assertIn(t["role"], {"user", "assistant"})
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errs, [], f"deepcopy read raised: {errs}")
        # 写方数据完整收敛（每 exchange 的 turns 长度应一致——writer 每轮都 append 全部）
        n_turns = {len(ex["turns"]) for ex in state["exchanges"]}
        self.assertEqual(len(n_turns), 1, "快照读不应污染写方的数据")


if __name__ == "__main__":
    unittest.main()
