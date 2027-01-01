# -*- coding: utf-8 -*-
"""API Key 保存 / 重置 → 清空 llm 客户端缓存的专项测试。

背景：llm._get_client() 会把第一把 Key 构造出的 OpenAI 客户端缓存到模块级变量。
只更新 config.SILICONFLOW_API_KEY 而不重置缓存，用户填错 Key（401）后改成正确的
Key 依然会 401，直到重启进程——演示现场的死路。两个入口都必须无条件 reset。

用法：python tests/unit/test_api_key_reset.py
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config  # noqa: E402


class TestApiKeyResetsClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False
        cls.client = cls.app.test_client()

    def setUp(self):
        import app as app_module

        app_module._SESSIONS.clear()
        self.client = self.app.test_client()

    def test_save_api_key_resets_cached_client(self):
        with mock.patch("config.save_api_key") as save, mock.patch(
            "config.reload_api_key"
        ), mock.patch("llm.reset_client") as reset:
            with mock.patch("llm.chat", return_value="ok"):
                r = self.client.post("/api_key", data={"api_key": "sk-new"})

        self.assertEqual(r.status_code, 302)
        save.assert_called_once_with("sk-new")
        # 保存后必须清掉旧 Key 缓存的客户端，否则新 Key 不生效
        self.assertEqual(reset.call_count, 1)

    def test_reset_api_key_resets_client_unconditionally(self):
        """/api_key/reset 不能只在 config 里没有 Key 时才 reset。

        环境变量仍提供 Key 时 reload 后 SILICONFLOW_API_KEY 非空，旧代码会跳过
        reset，导致内存里的客户端继续使用被清掉/换掉的旧 Key。
        """
        for remaining_key in ("", "sk-from-env"):
            with self.subTest(remaining_key=remaining_key):
                with mock.patch("config.clear_api_key") as clear, mock.patch(
                    "config.reload_api_key"
                ), mock.patch.object(
                    config, "SILICONFLOW_API_KEY", remaining_key
                ), mock.patch("llm.reset_client") as reset:
                    r = self.client.post("/api_key/reset")

                self.assertEqual(r.status_code, 302)
                clear.assert_called_once_with()
                self.assertEqual(reset.call_count, 1)


if __name__ == "__main__":
    unittest.main()
