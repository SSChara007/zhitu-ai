# -*- coding: utf-8 -*-
"""服务商选择 + API Key 保存/清除/连通性测试。

锁住的核心故障：网页表单只保存 Key、不保存「Key 是哪家申请的」，于是
resolve_provider 默认走 siliconflow，用户粘贴的 DeepSeek 官网 Key 被发到
硅基流动，返回 401——用户以为 Key 无效，界面也没有任何线索。

用法：python tests/unit/test_provider_config.py
"""
import builtins
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402

# 本机开发者环境变量会干扰纯配置断言，统一置空（resolve_provider 把空串当未设置）。
_ENV_KEYS = (
    "ZHITU_PROVIDER",
    "SILICONFLOW_API_KEY",
    "DEEPSEEK_API_KEY",
    "SILICONFLOW_BASE_URL",
    "SILICONFLOW_MODEL",
)


class ConfigFileCase(unittest.TestCase):
    """所有用例都写临时 config.json，绝不碰用户真实的 ~/.zhitu_ai/config.json。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "config.json")

        p = mock.patch.object(config, "_config_file", return_value=self.path)
        p.start()
        self.addCleanup(p.stop)

        env = mock.patch.dict(os.environ, {k: "" for k in _ENV_KEYS})
        env.start()
        self.addCleanup(env.stop)


class TestSaveApiKeyProvider(ConfigFileCase):
    def test_save_with_deepseek_provider_resolves_deepseek_without_env(self):
        config.save_api_key("sk-ds", "deepseek")

        resolved = config.resolve_provider({}, config._load_local_config())
        self.assertEqual(resolved["provider"], "deepseek")
        self.assertEqual(resolved["key"], "sk-ds")
        self.assertEqual(resolved["base_url"], "https://api.deepseek.com/v1")

    def test_save_without_provider_keeps_existing_provider(self):
        config.save_api_key("sk-old", "deepseek")
        config.save_api_key("sk-new")

        cfg = config._load_local_config()
        self.assertEqual(cfg["api_key"], "sk-new")
        self.assertEqual(cfg["provider"], "deepseek")

    def test_invalid_provider_is_ignored_and_old_value_kept(self):
        config.save_api_key("sk-old", "deepseek")
        config.save_api_key("sk-new", "foo")

        cfg = config._load_local_config()
        self.assertEqual(cfg["api_key"], "sk-new")
        self.assertEqual(cfg["provider"], "deepseek")

    def test_provider_is_case_insensitive(self):
        config.save_api_key("sk-ds", "DeepSeek")

        self.assertEqual(config._load_local_config()["provider"], "deepseek")


class TestClearApiKey(ConfigFileCase):
    def test_clear_returns_true_when_removed(self):
        config.save_api_key("sk-x", "deepseek")

        self.assertTrue(config.clear_api_key())
        self.assertNotIn("api_key", config._load_local_config())

    def test_clear_returns_false_when_write_fails(self):
        """写盘失败时明文 Key 还在文件里，必须返回 False，不能报「已重置」。"""
        config.save_api_key("sk-keep", "deepseek")
        real_open = builtins.open

        def fake_open(file, mode="r", *args, **kwargs):
            if "w" in mode:
                raise OSError("disk full")
            return real_open(file, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fake_open):
            self.assertFalse(config.clear_api_key())

        # 写失败没有破坏原文件：Key 仍然在
        self.assertEqual(config._load_local_config().get("api_key"), "sk-keep")


class ApiKeyRouteCase(ConfigFileCase):
    def setUp(self):
        super().setUp()
        import app as app_module

        self.app_module = app_module
        self.app = app_module.app
        self.app.config["TESTING"] = True
        app_module._SESSIONS.clear()
        self.addCleanup(app_module._SESSIONS.clear)

        # reload_api_key / 测试路由会改这些模块级变量；用例结束恢复，避免污染其它测试。
        for name, value in (
            ("SILICONFLOW_API_KEY", ""),
            ("SILICONFLOW_BASE_URL", config.PROVIDER_DEFAULTS["siliconflow"]["base_url"]),
            ("MODEL_NAME", config.PROVIDER_DEFAULTS["siliconflow"]["model"]),
            ("PROVIDER", "siliconflow"),
            ("LLM_TIMEOUT_SECONDS", 60),
            ("LLM_MAX_RETRIES", 4),
        ):
            p = mock.patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)

        self.client = self.app.test_client()

    def test_post_api_key_with_provider_persists_and_activates_it(self):
        # 保存后会真的发一次连通性验证；这里 mock 掉，避免测试打真实网络。
        # 另外验证失败（auth）时会主动丢弃 Key（见 api_key_route），所以必须是成功路径。
        with mock.patch("llm.chat", return_value="ok"):
            resp = self.client.post(
                "/api_key", data={"api_key": "sk-ds", "provider": "deepseek"}
            )

        self.assertEqual(resp.status_code, 302)
        cfg = config._load_local_config()
        self.assertEqual(cfg["api_key"], "sk-ds")
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(config.PROVIDER, "deepseek")

    def test_probe_does_not_save_config(self):
        """「先测一下」只验证，不落盘；用户想保存仍需点「保存并启动」。"""
        with mock.patch("llm.chat", return_value="连接正常"):
            self.client.post(
                "/api_key/test", data={"api_key": "sk-probe", "provider": "deepseek"}
            )

        self.assertFalse(os.path.exists(self.path), "测试连接不应写 config.json")

    def test_probe_returns_within_timeout_even_if_chat_hangs(self):
        """llm.chat 卡住时页面也必须按时返回，而不是一直转圈。"""
        import time

        from web import system as web_system

        def slow_chat(*args, **kwargs):
            time.sleep(0.3)
            return "迟到的回答"

        with mock.patch("llm.chat", side_effect=slow_chat), mock.patch.object(
            web_system, "_PROBE_TIMEOUT_SECONDS", 0.05
        ):
            started = time.time()
            resp = self.client.post(
                "/api_key/test",
                data={"api_key": "sk-x", "provider": "deepseek"},
                follow_redirects=True,
            )
            elapsed = time.time() - started

        html = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 200)
        self.assertLess(elapsed, 2, "超时上限没有生效")
        self.assertIn("连接超时", html)
        # 等后台线程收尾（它会把临时配置恢复），避免与下一个用例互相干扰。
        time.sleep(0.4)

    def test_probe_success_flashes_green_connection_ok(self):
        with mock.patch("llm.chat", return_value="连接正常"):
            resp = self.client.post(
                "/api_key/test",
                data={"api_key": "sk-ds", "provider": "deepseek"},
                follow_redirects=True,
            )

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("连接正常", html)
        self.assertIn("ok-box", html)

    def test_probe_no_key_says_not_configured_without_500(self):
        from llm import LLMError

        with mock.patch("llm.chat", side_effect=LLMError("", kind="no_key")):
            resp = self.client.post("/api_key/test", follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("未配置", html)
        self.assertIn("err-box", html)

    def test_probe_quota_error_is_readable_and_not_500(self):
        from llm import LLMError

        with mock.patch(
            "llm.chat", side_effect=LLMError("服务端返回 402", kind="quota")
        ):
            resp = self.client.post(
                "/api_key/test",
                data={"api_key": "sk-x", "provider": "siliconflow"},
                follow_redirects=True,
            )

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("余额不足", html)
        self.assertIn("服务端返回 402", html)

    def test_probe_unexpected_exception_is_readable_and_not_500(self):
        with mock.patch("llm.chat", side_effect=RuntimeError("boom")):
            resp = self.client.post("/api_key/test", follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("连接失败", html)
        self.assertIn("boom", html)

    def test_reset_write_failure_is_reported_as_failure(self):
        with mock.patch.object(config, "clear_api_key", return_value=False):
            resp = self.client.post("/api_key/reset", follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("没删掉", html)
        self.assertIn("config.json", html)


if __name__ == "__main__":
    unittest.main()
