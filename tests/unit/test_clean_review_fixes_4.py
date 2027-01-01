# -*- coding: utf-8 -*-
"""第三轮干净验收评审（2027-01-02）后的修复：
- P1-1 输入版本（epoch）：简历/JD 一变，旧任务的迟到写回全部作废；看门狗判死也作废；
  改输入的那个任务自己不算过期；
- 围栏 JSON 不再被误判为截断；
- 同源预取/预渲染请求不触发（403）；
- MAX_TASK_SECONDS 覆盖输出预算翻倍的额外调用；
- ARCHITECTURE 行数表由 docs_stale 校对。
"""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import app as app_module
import llm
import thinking
from llm import LLMError
from services import cache_util, flow_actions
from services.session_keys import invalidate

ROOT = Path(__file__).resolve().parents[2]


class EpochStaleTest(unittest.TestCase):
    def setUp(self):
        thinking._TASKS.clear()
        thinking._GENERATIONS.clear()
        thinking._EPOCH.clear()
        thinking._LOCAL.task_id = ""
        cache_util._CACHE.clear()

    def tearDown(self):
        thinking._TASKS.clear()
        thinking._GENERATIONS.clear()
        thinking._EPOCH.clear()
        thinking._LOCAL.task_id = ""
        cache_util._CACHE.clear()

    def test_input_change_makes_running_task_stale(self):
        tid, _ = thinking.start_task("diagnose", sid="ep-1", fingerprint="a")
        thinking._LOCAL.task_id = tid
        self.assertFalse(thinking.task_is_stale("ep-1"))
        # 模拟「另一个线程（同步上传 / 别的任务）改了输入」：当前线程不是 tid
        thinking._LOCAL.task_id = ""
        thinking.bump_epoch("ep-1")
        thinking._LOCAL.task_id = tid
        self.assertTrue(thinking.task_is_stale("ep-1"), "简历/JD 换过后，旧任务的写回必须被拦")

    def test_invalidate_of_resume_bumps_epoch_even_without_downstream(self):
        data = {}  # 还没有任何下游结果：以前不会 bump，正是 P1-1 的场景
        invalidate(data, "resume", sid="ep-2")
        self.assertEqual(thinking._EPOCH.get("ep-2"), 1)

    def test_watchdog_error_is_stale(self):
        tid, _ = thinking.start_task("diagnose", sid="ep-3", fingerprint="a")
        thinking.fail_task(tid, "分析超时")
        thinking._LOCAL.task_id = tid
        self.assertTrue(thinking.task_is_stale("ep-3"), "看门狗已判死的任务线程跑完也不许写")

    def test_acting_task_updates_its_own_epoch(self):
        tid, _ = thinking.start_task("diagnose", sid="ep-4", fingerprint="a")
        thinking._LOCAL.task_id = tid
        thinking.bump_epoch("ep-4")
        self.assertFalse(thinking.task_is_stale("ep-4"), "改输入的那个任务不能把自己判过期")

    def test_match_jd_change_bumps_epoch(self):
        thinking.start_task("questions", sid="ep-5", fingerprint="a")
        data = {"resume_plain": "简历", "jd": "旧 JD"}
        with mock.patch("services.matching.match_jd", return_value={"score": 80}), \
                mock.patch("services.flow_actions.cache_util.cached",
                           side_effect=lambda sid, action, inputs, calc: (calc(), False)):
            flow_actions.match(data, "ep-5", "新 JD")
        self.assertEqual(thinking._EPOCH.get("ep-5"), 1, "换 JD 也要 bump 输入版本")


class FencedJsonTest(unittest.TestCase):
    def setUp(self):
        self._saved = (llm._client, llm._client_version)

    def tearDown(self):
        llm._client, llm._client_version = self._saved

    def test_fenced_json_is_not_treated_as_truncated(self):
        calls = []
        fenced = '```json\n{"ok": true}\n```'

        class _Completions:
            def create(self, **kwargs):
                calls.append(kwargs.get("max_tokens"))
                msg = SimpleNamespace(content=fenced, refusal=None)
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

        llm._client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
        llm._client_version = "test"
        out = llm.chat("s", "u", json_mode=True, max_tokens=700)
        self.assertEqual(out, fenced)
        self.assertEqual(calls, [700], "围栏 JSON 是合法输出，不该翻倍预算重试")


class PrefetchGuardTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def test_prefetch_headers_rejected(self):
        for header in ("Sec-Purpose", "Purpose"):
            r = self.client.get("/", headers={header: "prefetch"})
            self.assertEqual(r.status_code, 403, header)
        r = self.client.get("/", headers={"Sec-Purpose": "prerender"})
        self.assertEqual(r.status_code, 403)

    def test_normal_get_still_ok(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)


class TaskBudgetTest(unittest.TestCase):
    def test_timeout_covers_budget_doubling_and_outer_retry(self):
        import config

        self.assertGreaterEqual(
            thinking.MAX_TASK_SECONDS,
            config.LLM_TIMEOUT_SECONDS * config.LLM_MAX_RETRIES * 4,
            "看门狗时限要覆盖：输出预算翻倍（最多 3 次）+ 外层评估重试的最坏调用数",
        )


class ArchitectureTableTest(unittest.TestCase):
    def test_docs_stale_is_clean(self):
        from tools.checkers import docs_stale

        self.assertEqual(docs_stale.run(ROOT), [])


if __name__ == "__main__":
    unittest.main()
