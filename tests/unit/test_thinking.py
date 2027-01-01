# -*- coding: utf-8 -*-
"""thinking 单元测试：智能体思考流的纯函数部分（任务存储 + 阶段推进）。

覆盖：
- new_task（steps 正确 + 初始 pending/step_index=0）
- get_task（最小化快照 / 不存在返回 None）
- complete_task（step_index 同步推进到末位 = Bug1 回归）
- fail_task / mark_cached
- set_stage（推进 / 越界安全忽略）
- cleanup_expired（TTL 惰性清理）

刻意不测 run_task / _start_watchdog（会真起线程 + Flask test_request_context，
由 tests/e2e_test.py 真实线程链路覆盖，避免重复 + 避免测试起后台线程污染）。

隔离：setUp/tearDown 清空 thinking._TASKS，不依赖真实运行状态。

用法：python tests/unit/test_thinking.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import thinking


class ThinkingTestCase(unittest.TestCase):
    def setUp(self):
        thinking._TASKS.clear()

    def tearDown(self):
        thinking._TASKS.clear()


class TestNewTask(ThinkingTestCase):
    def test_extract_creates_expected_steps(self):
        task_id = thinking.new_task("extract")
        rec = thinking._TASKS[task_id]
        self.assertEqual(rec["status"], "pending")
        self.assertEqual(rec["step_index"], 0)
        self.assertEqual(len(rec["steps"]), len(thinking.STAGES["extract"]))
        self.assertEqual(rec["stage"], rec["steps"][0])

    def test_unknown_action_uses_default_steps(self):
        task_id = thinking.new_task("nope")
        rec = thinking._TASKS[task_id]
        self.assertIn("🧠 正在分析…", rec["steps"])

    def test_task_id_unique(self):
        a = thinking.new_task("extract")
        b = thinking.new_task("extract")
        self.assertNotEqual(a, b)


class TestGetTask(ThinkingTestCase):
    def test_returns_minimal_snapshot(self):
        task_id = thinking.new_task("extract")
        snap = thinking.get_task(task_id)
        expected = {"status", "stage", "steps", "step_index", "result_url",
                    "message", "error_link", "error_link_text", "cached"}
        self.assertEqual(set(snap.keys()), expected)
        self.assertFalse(snap["cached"])

    def test_missing_task_returns_none(self):
        self.assertIsNone(thinking.get_task("absent"))


class TestSetStage(ThinkingTestCase):
    def test_advances_stage_and_index(self):
        task_id = thinking.new_task("extract")
        thinking.set_stage(task_id, 2)
        rec = thinking._TASKS[task_id]
        self.assertEqual(rec["step_index"], 2)
        self.assertEqual(rec["stage"], thinking.STAGES["extract"][2])

    def test_negative_index_is_safe_noop(self):
        task_id = thinking.new_task("extract")
        thinking.set_stage(task_id, -1)
        rec = thinking._TASKS[task_id]
        self.assertEqual(rec["step_index"], 0)
        self.assertNotIn(-1, rec)

    def test_out_of_range_index_is_safe_noop(self):
        task_id = thinking.new_task("extract")
        thinking.set_stage(task_id, 99)
        rec = thinking._TASKS[task_id]
        # 越界不写进状态：仍停留在初始 index=0，避免 step_index 超出 steps 数组
        self.assertEqual(rec["step_index"], 0)

    def test_missing_task_noop(self):
        thinking.set_stage("absent", 1)  # 不应抛异常


class TestCompleteTaskBug1(ThinkingTestCase):
    def test_step_index_advances_to_last_position(self):
        """Bug1 回归：complete_task 必须把 step_index 推进到末位，使
        t.steps[t.step_index] == t.stage（前端二者才对得上，不再重复渲染同一行）。"""
        task_id = thinking.new_task("extract")
        thinking.complete_task(task_id, "/resume/result")
        rec = thinking._TASKS[task_id]
        self.assertEqual(rec["status"], "done")
        steps = rec["steps"]
        self.assertEqual(rec["step_index"], max(0, len(steps) - 1))
        # 关键一致性断言：前端 t.steps[t.step_index] 与 t.stage 相等
        self.assertEqual(steps[rec["step_index"]], rec["stage"])
        self.assertEqual(rec["stage"], steps[-1])
        self.assertEqual(rec["result_url"], "/resume/result")

    def test_complete_on_empty_steps_falls_back(self):
        # 人为造一条空 steps 任务，complete 应优雅收尾不抛
        task_id = thinking.new_task("extract")
        thinking._TASKS[task_id]["steps"] = []
        thinking.complete_task(task_id, "/x")
        rec = thinking._TASKS[task_id]
        self.assertEqual(rec["status"], "done")
        self.assertEqual(rec["stage"], "✅ 完成")

    def test_complete_missing_task_noop(self):
        thinking.complete_task("absent", "/x")  # 不应抛异常


class TestFailAndCache(ThinkingTestCase):
    def test_fail_task(self):
        task_id = thinking.new_task("extract")
        thinking.fail_task(task_id, "网络错误")
        rec = thinking._TASKS[task_id]
        self.assertEqual(rec["status"], "error")
        self.assertEqual(rec["message"], "网络错误")

    def test_fail_missing_task_noop(self):
        thinking.fail_task("absent", "x")  # 不应抛异常

    def test_mark_cached(self):
        task_id = thinking.new_task("extract")
        thinking.mark_cached(task_id)
        self.assertTrue(thinking.get_task(task_id)["cached"])

    def test_mark_cached_missing_task_noop(self):
        thinking.mark_cached("absent")  # 不应抛异常


class TestCleanupExpired(ThinkingTestCase):
    def test_removes_expired_only(self):
        old = thinking.new_task("extract")
        thinking._TASKS[old]["created_at"] = 0  # 强制极老
        fresh = thinking.new_task("extract")
        thinking.cleanup_expired()
        self.assertIsNone(thinking._TASKS.get(old))
        self.assertIsNotNone(thinking._TASKS.get(fresh))

    def test_empty_is_safe(self):
        thinking.cleanup_expired()  # 无任务不抛


if __name__ == "__main__":
    unittest.main()
