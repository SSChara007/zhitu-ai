# -*- coding: utf-8 -*-
"""第四轮干净评审后的收口修复：
- P1-1 跨服务商回退泄露 Key：配置里存的是 B 家 Key 时，绝不回退给 A 家；
- P2-1 保存 Key 验证失败：恢复保存前的整份配置（不再 clear 掉旧配置/环境变量回落）；
- P2-2 异步错误结构化：message 纯文本 + error_link，由前端 DOM 生成链接；
- P1-2 去重指纹带会话输入版本（epoch）；
- HANDOFF 里过期的数字与描述已同步。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import config
import thinking
from llm import LLMError

ROOT = Path(__file__).resolve().parents[2]


class CrossProviderFallbackTest(unittest.TestCase):
    def test_saved_deepseek_key_never_sent_to_siliconflow(self):
        cfg = {"api_key": "sk-ds", "api_key_source": "ui", "provider": "deepseek"}
        r = config.resolve_provider(
            {"ZHITU_PROVIDER": "siliconflow", "SILICONFLOW_API_KEY": "", "DEEPSEEK_API_KEY": ""},
            cfg,
        )
        self.assertEqual(r["provider"], "siliconflow")
        self.assertEqual(r["key"], "", "DeepSeek 的 Key 被回退给了硅基流动")

    def test_saved_siliconflow_key_never_sent_to_deepseek(self):
        cfg = {"api_key": "sk-sf", "api_key_source": "ui", "provider": "siliconflow"}
        r = config.resolve_provider(
            {"ZHITU_PROVIDER": "deepseek", "SILICONFLOW_API_KEY": "", "DEEPSEEK_API_KEY": ""},
            cfg,
        )
        self.assertEqual(r["provider"], "deepseek")
        self.assertEqual(r["key"], "", "硅基流动的 Key 被回退给了 DeepSeek 官网")

    def test_same_provider_local_key_still_used(self):
        cfg = {"api_key": "sk-sf", "api_key_source": "ui", "provider": "siliconflow"}
        r = config.resolve_provider({"SILICONFLOW_API_KEY": ""}, cfg)
        self.assertEqual(r["key"], "sk-sf", "同一家的本地 Key 必须还能用")


class KeySaveRollbackTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = os.path.join(self._dir.name, "config.json")
        p = mock.patch.object(config, "_config_file", return_value=self.path)
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "SILICONFLOW_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_failed_verification_restores_previous_config(self):
        config.save_api_key("sk-old", "deepseek")
        before = config._load_local_config()

        import app as m

        with mock.patch("llm.chat", side_effect=LLMError("401 invalid key", kind="auth")):
            r = m.app.test_client().post(
                "/api_key", data={"api_key": "sk-bad", "provider": "deepseek"},
                follow_redirects=True,
            )
        body = r.get_data(as_text=True)
        self.assertIn("没通过验证", body)
        self.assertIn("没有保存", body)
        after = config._load_local_config()
        self.assertEqual(after.get("api_key"), "sk-old", "验证失败把上一份能用的 Key 毁了")
        self.assertEqual(after.get("provider"), "deepseek")
        self.assertEqual(before.get("api_key"), "sk-old")


class StructuredErrorTest(unittest.TestCase):
    def setUp(self):
        thinking._TASKS.clear()
        thinking._LOCAL.task_id = ""

    def tearDown(self):
        thinking._TASKS.clear()
        thinking._LOCAL.task_id = ""

    def test_fail_task_records_link_fields(self):
        tid, _ = thinking.start_task("questions", sid="se-1", fingerprint="a")
        thinking.fail_task(tid, "题库是空的", link="/kb", link_text="打开知识库")
        snap = thinking.get_task(tid)
        self.assertEqual(snap["message"], "题库是空的")
        self.assertEqual(snap["error_link"], "/kb")
        self.assertEqual(snap["error_link_text"], "打开知识库")

    def test_run_task_carries_link_from_exception(self):
        tid, _ = thinking.start_task("questions", sid="se-2", fingerprint="a")

        def runner(_tid):
            err = LLMError("题库是空的", kind="error")
            err.link = "/kb"
            err.link_text = "打开知识库"
            raise err

        thinking.run_task(tid, runner, app=None)
        deadline = time.time() + 3
        while time.time() < deadline:
            snap = thinking.get_task(tid)
            if snap and snap["status"] == "error":
                break
            time.sleep(0.02)
        snap = thinking.get_task(tid)
        self.assertEqual(snap["status"], "error")
        self.assertEqual(snap["error_link"], "/kb")

    def test_routes_and_page_use_structured_link(self):
        routes = (ROOT / "routes_analyze.py").read_text(encoding="utf-8")
        self.assertIn('err.link = "/kb"', routes)
        self.assertIn("KB_EMPTY_MESSAGE", routes)
        self.assertNotIn("kb_empty_html()", routes)
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("taskErr.link = t.error_link || ''", base)
        self.assertIn("errLink.textContent = err.link_text || '打开';", base)


class DedupeFingerprintTest(unittest.TestCase):
    def setUp(self):
        thinking._TASKS.clear()
        thinking._GENERATIONS.clear()
        thinking._EPOCH.clear()
        thinking._LOCAL.task_id = ""

    def tearDown(self):
        thinking._TASKS.clear()
        thinking._GENERATIONS.clear()
        thinking._EPOCH.clear()
        thinking._LOCAL.task_id = ""

    def test_epoch_changes_dedupe_key(self):
        thinking._EPOCH.clear()
        before = thinking.epoch_of("fp-1")
        thinking.bump_epoch("fp-1")
        self.assertNotEqual(before, thinking.epoch_of("fp-1"))

    def test_stale_inflight_task_is_not_reused(self):
        t1, created1 = thinking.start_task("questions", sid="fp-2", fingerprint="same")
        self.assertTrue(created1)
        # 完全相同输入，未过期 → 复用
        t2, created2 = thinking.start_task("questions", sid="fp-2", fingerprint="same")
        self.assertEqual(t1, t2)
        self.assertFalse(created2)
        # 输入版本变了（如换了简历/JD）→ 在途任务已过期，必须新建
        thinking.bump_epoch("fp-2")
        t3, created3 = thinking.start_task("questions", sid="fp-2", fingerprint="same")
        self.assertNotEqual(t3, t1, "过期的在途任务被复用，新请求等于没跑")
        self.assertTrue(created3)

    def test_task_that_changes_inputs_keeps_its_dedupe(self):
        t1, _ = thinking.start_task("extract", sid="fp-3", fingerprint="same")
        thinking._LOCAL.task_id = t1
        thinking.bump_epoch("fp-3")   # 任务自己改了输入
        thinking._LOCAL.task_id = ""
        t2, created = thinking.start_task("extract", sid="fp-3", fingerprint="same")
        self.assertEqual(t1, t2, "任务自己触发的输入版本更新不该让自己失去去重")
        self.assertFalse(created)


class HandoffFreshTest(unittest.TestCase):
    def test_handoff_numbers_are_current(self):
        src = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
        for stale in ("services/` 37 个", "463 条必须全过", "MAX_TASK_SECONDS=300",
                      "已支持两家", "web/               9 个文件"):
            self.assertNotIn(stale, src)
        self.assertIn("services/` 40 个", src)
        self.assertIn("web/               11 个文件", src)


if __name__ == "__main__":
    unittest.main()
