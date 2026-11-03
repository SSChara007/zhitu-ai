# -*- coding: utf-8 -*-
"""回归：保存 API Key 那一步的等待文案要说真话。

实际行为：保存后立刻用这把 Key 发一次 max_tokens=8 的请求（真调用，几秒），
通了就回「已保存，连接正常」，401 就丢弃这把 Key 并说明原因。
但按钮以前走通用兜底文案「AI 正在分析中…」——它既不是"分析"，也没说在验证什么。
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class KeySaveFlowTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_key_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def test_home_mentions_real_verification_in_loading_text(self):
        import config

        with mock.patch.object(config, "SILICONFLOW_API_KEY", ""):
            import app as m

            html = m.app.test_client().get("/").get_data(as_text=True)
        self.assertIn("正在验证这个 Key", html)
        self.assertIn("真的发一次请求", html)

    def test_saving_a_key_actually_calls_the_model(self):
        """保存 = 真发一次请求。这条测试锁住"不是纯前端动画"。"""
        import app as m

        calls = []

        def fake_chat(system, user, **kwargs):
            calls.append(kwargs.get("max_tokens"))
            return "ok"

        with mock.patch("llm.chat", side_effect=fake_chat):
            r = m.app.test_client().post(
                "/api_key", data={"api_key": "sk-test-key-123"}, follow_redirects=True
            )
        self.assertEqual(len(calls), 1, "保存 Key 必须真的发一次请求")
        self.assertLessEqual(calls[0] or 0, 8, "验证只用极小的 token 预算")
        self.assertIn("连接正常", r.get_data(as_text=True))

    def test_failed_verification_does_not_keep_the_key(self):
        """401 时那把 Key 不该留在配置里，否则后续每一步都会失败。"""
        import config
        from llm import LLMError
        import app as m

        with mock.patch("llm.chat", side_effect=LLMError("401 invalid key", kind="auth")):
            r = m.app.test_client().post(
                "/api_key", data={"api_key": "sk-bad"}, follow_redirects=True
            )
        body = r.get_data(as_text=True)
        self.assertIn("没通过验证", body)
        self.assertEqual(config._load_local_config().get("api_key"), None)


if __name__ == "__main__":
    unittest.main()
