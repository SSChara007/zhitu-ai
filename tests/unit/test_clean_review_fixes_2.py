# -*- coding: utf-8 -*-
"""干净评审（2027-01-02）第二批修复：
- P2-3 异步回写加会话级代数（旧线程不得覆盖新任务/看门狗判死后的会话）；
- P2-4 有副作用的 GET 拒绝跨站触发；知识库写操作必须 POST；
- P2-5 config.json 原子写 + 保存失败如实报错。
"""
import json
import os
import tempfile
import unittest
from unittest import mock

import app as app_module
import config
import thinking
from llm import LLMError
from services import cache_util, flow_actions


class TaskGenerationTest(unittest.TestCase):
    def setUp(self):
        thinking._TASKS.clear()
        thinking._GENERATIONS.clear()
        cache_util._CACHE.clear()
        thinking._LOCAL.task_id = ""

    def tearDown(self):
        thinking._TASKS.clear()
        thinking._GENERATIONS.clear()
        cache_util._CACHE.clear()
        thinking._LOCAL.task_id = ""

    def test_new_task_supersedes_old_for_same_sid(self):
        t1, _ = thinking.start_task("diagnose", sid="gen-s", fingerprint="a")
        t2, _ = thinking.start_task("diagnose", sid="gen-s", fingerprint="b")
        self.assertNotEqual(t1, t2)
        thinking._LOCAL.task_id = t1
        self.assertTrue(thinking.task_is_stale("gen-s"), "旧任务应被新任务取代")
        thinking._LOCAL.task_id = t2
        self.assertFalse(thinking.task_is_stale("gen-s"))

    def test_sync_thread_is_never_stale(self):
        thinking.start_task("diagnose", sid="gen-t", fingerprint="a")
        self.assertFalse(thinking.task_is_stale("gen-t"), "同步请求线程没有任务上下文，不能被判 stale")

    def test_stale_task_cannot_write_diagnosis(self):
        t1, _ = thinking.start_task("diagnose", sid="gen-w", fingerprint="a")
        thinking.start_task("diagnose", sid="gen-w", fingerprint="b")   # 新任务取代 t1
        data = {"resume_plain": "简历"}
        thinking._LOCAL.task_id = t1
        with mock.patch("services.diagnosis.diagnose", return_value={"score": 70}), \
                mock.patch("services.flow_actions.cache_util.cached",
                           side_effect=lambda sid, action, inputs, calc: (calc(), False)):
            with self.assertRaises(LLMError) as ctx:
                flow_actions.diagnose(data, "gen-w")
        self.assertEqual(getattr(ctx.exception, "detail", ""), "stale")
        self.assertNotIn("diagnosis", data, "旧任务把结果写进了已经属于新任务的会话")

    def test_session_cleanup_forgets_generation(self):
        import time

        thinking.start_task("diagnose", sid="gen-x", fingerprint="a")
        old = time.time() - 7200
        app_module._SESSIONS["gen-x"] = {"_created_at": old, "_last_seen": old, "data": {}}
        try:
            app_module._cleanup_expired()
            keys = [k for k in thinking._GENERATIONS if isinstance(k, tuple) and k[0] == "gen-x"]
            self.assertEqual(keys, [])
        finally:
            app_module._SESSIONS.pop("gen-x", None)

    def test_other_actions_do_not_supersede_each_other(self):
        """诊断与匹配可以并发：代数按 (sid, action)，不能跨动作判死（验收 P1-1）。"""
        t_diag, _ = thinking.start_task("diagnose", sid="gen-m", fingerprint="a")
        t_match, _ = thinking.start_task("match", sid="gen-m", fingerprint="b")
        self.assertNotEqual(t_diag, t_match)
        thinking._LOCAL.task_id = t_diag
        self.assertFalse(thinking.task_is_stale("gen-m"), "不同动作的任务不该互相判 stale")
        thinking._LOCAL.task_id = t_match
        self.assertFalse(thinking.task_is_stale("gen-m"))


class SideEffectGetGuardTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def test_cross_site_get_to_llm_pages_is_rejected(self):
        # 验收 P1-3：不再按路径白名单 —— 任何路径的 cross-site 请求都拒绝，
        # 包括会调模型的 /interview/start 与 /health。
        for path in ("/resume/diagnosis", "/resume/extract", "/resume/optimize",
                     "/interview/start", "/health", "/"):
            r = self.client.get(path, headers={"Sec-Fetch-Site": "cross-site"})
            self.assertEqual(r.status_code, 403, path)

    def test_same_site_get_is_rejected_but_none_allowed(self):
        r = self.client.get("/", headers={"Sec-Fetch-Site": "same-site"})
        self.assertEqual(r.status_code, 403)
        r = self.client.get("/", headers={"Sec-Fetch-Site": "none"})
        self.assertEqual(r.status_code, 200)

    def test_same_origin_get_still_works(self):
        r = self.client.get("/resume/diagnosis", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertLess(r.status_code, 400)

    def test_kb_write_requires_post(self):
        from services import kb_admin

        lib = next(iter(kb_admin.LIBS))
        r = self.client.get("/kb/api/%s/add" % lib, json={"title": "x"})
        body = r.get_json() or {}
        self.assertFalse(body.get("ok"), body)
        self.assertIn("POST", body.get("error", ""), "GET 不应能改知识库")


class ConfigAtomicWriteTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = os.path.join(self._dir.name, "config.json")
        p = mock.patch.object(config, "_config_file", return_value=self.path)
        p.start()
        self.addCleanup(p.stop)

    def test_save_is_atomic_and_leaves_no_temp(self):
        self.assertTrue(config.save_api_key("sk-atomic", "deepseek"))
        with open(self.path, encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["api_key"], "sk-atomic")
        leftovers = [n for n in os.listdir(self._dir.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [], "原子写不该留下临时文件")

    def test_save_reports_failure_when_write_fails(self):
        with mock.patch.object(config, "_write_config", return_value=False):
            self.assertFalse(config.save_api_key("sk-x", "deepseek"))

    def test_clear_reports_failure_when_write_fails(self):
        with mock.patch.object(config, "_write_config", return_value=False):
            self.assertFalse(config.clear_api_key())


if __name__ == "__main__":
    unittest.main()
