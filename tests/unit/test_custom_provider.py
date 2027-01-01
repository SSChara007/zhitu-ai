# -*- coding: utf-8 -*-
"""任意 OpenAI 兼容平台（custom）的配置、界面与路由。

锁住的核心边界：
  · Key 都是 sk- 开头，不能靠字符串猜平台，也不能把 Key 依次发给多家「探测」
    （那是泄露密钥）——所以 custom 的地址/模型必须由用户明确填写。
  · 地址/模型缺失时不能写坏已有配置，也不能让首页显示「已配置」。
  · 默认首屏仍然只有一个 Key 输入框；选平台的复杂度只放进 ?setup=1。
  · 两家内置服务商（硅基流动 / DeepSeek 官网）的解析与保存行为不能变。

用法：python tests/unit/test_custom_provider.py
"""
import json
import os
import re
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

_CUSTOM_URL = "https://api.moonshot.cn/v1"
_CUSTOM_MODEL = "moonshot-v1-8k"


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

    def _raw_cfg(self) -> dict:
        with open(self.path, "r", encoding="utf-8") as f:
            return json.load(f)


class TestProviderRegistry(unittest.TestCase):
    def test_custom_is_a_known_provider(self):
        self.assertIn("custom", config.PROVIDER_DEFAULTS)
        self.assertEqual(config.PROVIDER_DEFAULTS["custom"]["base_url"], "")
        self.assertEqual(config.PROVIDER_DEFAULTS["custom"]["model"], "")

    def test_presets_cover_six_choices(self):
        presets = config.CUSTOM_PRESETS
        self.assertEqual(len(presets), 6)
        self.assertEqual(
            [p["key"] for p in presets],
            ["moonshot", "zhipu", "dashscope", "openai", "ollama", "custom"],
        )
        for preset in presets:
            self.assertTrue({"key", "name", "base_url", "model"} <= set(preset))

    def test_missing_custom_config_has_a_readable_hint(self):
        """没有地址/模型时 check_api_key 要说清缺什么，而不是指向空控制台。"""
        with mock.patch.object(config, "PROVIDER", "custom"), mock.patch.object(
            config, "SILICONFLOW_API_KEY", ""
        ):
            ok, hint = config.check_api_key()
        self.assertFalse(ok)
        self.assertIn("接口地址", hint)
        self.assertIn("模型名", hint)
        self.assertIn("其它平台", hint)


class TestSaveCustom(ConfigFileCase):
    def test_save_custom_writes_key_provider_endpoint_and_model(self):
        self.assertTrue(
            config.save_api_key("sk-x", "custom", base_url=_CUSTOM_URL, model="m")
        )
        cfg = self._raw_cfg()
        self.assertEqual(cfg["api_key"], "sk-x")
        self.assertEqual(cfg["provider"], "custom")
        self.assertEqual(cfg["base_url"], _CUSTOM_URL)
        self.assertEqual(cfg["model"], "m")

    def test_missing_endpoint_or_model_is_rejected_without_touching_config(self):
        config.save_api_key("sk-good", "custom", base_url=_CUSTOM_URL, model="m")
        before = self._raw_cfg()

        self.assertFalse(
            config.save_api_key("sk-new", "custom", model="m")  # 缺地址
        )
        self.assertFalse(
            config.save_api_key("sk-new", "custom", base_url=_CUSTOM_URL)  # 缺模型
        )
        self.assertFalse(
            config.save_api_key("sk-new", "custom", base_url="", model="")  # 都缺
        )
        # 写坏配置比保存失败严重得多：先校验再写盘，原 Key/端点必须原样保留。
        self.assertEqual(self._raw_cfg(), before)

    def test_non_http_endpoint_is_rejected_without_touching_config(self):
        config.save_api_key("sk-good", "custom", base_url=_CUSTOM_URL, model="m")
        before = self._raw_cfg()

        self.assertFalse(
            config.save_api_key("sk-new", "custom", base_url="api.moonshot.cn/v1", model="m")
        )
        self.assertEqual(self._raw_cfg(), before)


class TestResolveCustom(ConfigFileCase):
    def test_resolve_uses_user_endpoint_and_model(self):
        config.save_api_key("sk-x", "custom", base_url=_CUSTOM_URL, model=_CUSTOM_MODEL)

        resolved = config.resolve_provider({}, config._load_local_config())
        self.assertEqual(resolved["provider"], "custom")
        self.assertEqual(resolved["key"], "sk-x")
        self.assertEqual(resolved["base_url"], _CUSTOM_URL)
        self.assertEqual(resolved["model"], _CUSTOM_MODEL)

    def test_local_ollama_endpoint_is_not_discarded_as_other_vendor(self):
        """127.0.0.1 不属于任何一家官方端点，串味规则不该把它丢掉。"""
        config.save_api_key(
            "sk-local", "custom", base_url="http://127.0.0.1:11434/v1", model="llama3.1"
        )

        resolved = config.resolve_provider({}, config._load_local_config())
        self.assertEqual(resolved["key"], "sk-local")
        self.assertEqual(resolved["base_url"], "http://127.0.0.1:11434/v1")
        self.assertEqual(resolved["model"], "llama3.1")

    def test_custom_ignores_builtin_env_endpoint_override(self):
        """SILICONFLOW_* 属于内置服务商，不能把 custom 的请求带回去。"""
        config.save_api_key("sk-x", "custom", base_url=_CUSTOM_URL, model=_CUSTOM_MODEL)

        resolved = config.resolve_provider(
            {
                "SILICONFLOW_BASE_URL": config.PROVIDER_DEFAULTS["siliconflow"]["base_url"],
                "SILICONFLOW_MODEL": "should-not-win",
            },
            config._load_local_config(),
        )
        self.assertEqual(resolved["base_url"], _CUSTOM_URL)
        self.assertEqual(resolved["model"], _CUSTOM_MODEL)

    def test_incomplete_custom_config_is_treated_as_no_key(self):
        """地址/模型缺一个 → 不可用；否则首页会显示已配置、调用才失败。"""
        for legacy in (
            {"provider": "custom", "api_key": "sk-x", "base_url": _CUSTOM_URL},
            {"provider": "custom", "api_key": "sk-x", "model": _CUSTOM_MODEL},
            {"provider": "custom", "api_key": "sk-x"},
        ):
            resolved = config.resolve_provider({}, legacy)
            self.assertEqual(resolved["key"], "")

    def test_custom_may_point_at_any_endpoint_even_a_vendor_url(self):
        """custom 不受「另一家官方端点就丢弃」规则约束（用户可能就想这样填）。"""
        cfg = {
            "provider": "custom",
            "api_key": "sk-x",
            "base_url": config.PROVIDER_DEFAULTS["deepseek"]["base_url"],
            "model": config.PROVIDER_DEFAULTS["deepseek"]["model"],
        }
        resolved = config.resolve_provider({}, cfg)
        self.assertEqual(resolved["key"], "sk-x")
        self.assertEqual(resolved["base_url"], config.PROVIDER_DEFAULTS["deepseek"]["base_url"])


class TestBuiltinRegression(ConfigFileCase):
    def test_deepseek_save_and_resolve_unchanged(self):
        config.save_api_key("sk-ds", "deepseek")
        cfg = self._raw_cfg()
        self.assertEqual(cfg["base_url"], config.PROVIDER_DEFAULTS["deepseek"]["base_url"])
        self.assertEqual(cfg["model"], config.PROVIDER_DEFAULTS["deepseek"]["model"])

        resolved = config.resolve_provider({}, config._load_local_config())
        self.assertEqual(
            (resolved["provider"], resolved["key"], resolved["base_url"]),
            (
                "deepseek",
                "sk-ds",
                config.PROVIDER_DEFAULTS["deepseek"]["base_url"],
            ),
        )

    def test_siliconflow_save_and_resolve_unchanged(self):
        config.save_api_key("sk-sf", "siliconflow")
        resolved = config.resolve_provider({}, config._load_local_config())
        self.assertEqual(resolved["provider"], "siliconflow")
        self.assertEqual(resolved["base_url"], config.PROVIDER_DEFAULTS["siliconflow"]["base_url"])

    def test_stale_other_vendor_endpoint_still_ignored(self):
        cfg = {
            "provider": "deepseek",
            "api_key": "sk-ds",
            "base_url": config.PROVIDER_DEFAULTS["siliconflow"]["base_url"],
            "model": config.PROVIDER_DEFAULTS["siliconflow"]["model"],
        }
        resolved = config.resolve_provider({}, cfg)
        self.assertEqual(resolved["base_url"], config.PROVIDER_DEFAULTS["deepseek"]["base_url"])

    def test_legacy_call_without_provider_keeps_current_provider(self):
        config.save_api_key("sk-old", "deepseek")
        config.save_api_key("sk-new")
        cfg = self._raw_cfg()
        self.assertEqual(cfg["api_key"], "sk-new")
        self.assertEqual(cfg["provider"], "deepseek")


class PageCase(ConfigFileCase):
    def setUp(self):
        super().setUp()
        import app as app_module

        self.app_module = app_module
        self.app = app_module.app
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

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


class TestIndexSetupUi(PageCase):
    def test_default_first_screen_has_only_the_key_input(self):
        """主路径不许变复杂：没有平台下拉，也没有地址/模型字段。"""
        html = self.client.get("/").get_data(as_text=True)

        self.assertIsNotNone(
            re.search(r'<form class="form"[^>]*>.*?name="api_key"', html, re.S),
            "默认首屏必须保留主 Key 输入框",
        )
        self.assertNotIn('name="base_url"', html)
        self.assertNotIn('name="model"', html)
        self.assertNotIn('id="providerSelect"', html)

    def test_setup_page_shows_provider_select_custom_fields_and_presets(self):
        html = self.client.get("/?setup=1").get_data(as_text=True)

        self.assertIn('id="providerSelect"', html)
        self.assertIn('name="base_url"', html)
        self.assertIn('name="model"', html)
        self.assertIn('value="custom"', html)
        # 预设按钮只需填表，绝不发请求；地址/模型写在 data-* 上。
        self.assertIn('data-base-url="https://api.moonshot.cn/v1"', html)
        self.assertIn('data-model="moonshot-v1-8k"', html)
        for label in ("Kimi", "智谱", "通义", "OpenAI", "本地 Ollama"):
            self.assertIn(label, html)
        self.assertIn("点一个名字，地址和模型名自动填好", html)

    def test_default_hint_points_to_setup_page(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("DeepSeek / 硅基流动的 Key 会自动识别", html)
        self.assertIn("智谱 GLM / Kimi / 通义千问", html)
        self.assertIn("/?setup=1", html)


class CustomRouteCase(PageCase):
    def tearDown(self):
        # reload_api_key 会改模块级变量；patch 的 cleanup 会恢复，但 cache 客户端
        # 可能还拿着刚才的 Key，统一清一下，避免影响其它用例。
        from llm import reset_client

        reset_client()
        super().tearDown()

    def test_post_custom_persists_endpoint_and_model(self):
        with mock.patch("llm.chat", return_value="ok"):
            resp = self.client.post(
                "/api_key",
                data={
                    "api_key": "sk-x",
                    "provider": "custom",
                    "base_url": _CUSTOM_URL,
                    "model": _CUSTOM_MODEL,
                },
                follow_redirects=True,
            )

        self.assertEqual(resp.status_code, 200)
        cfg = self._raw_cfg()
        self.assertEqual(cfg["api_key"], "sk-x")
        self.assertEqual(cfg["provider"], "custom")
        self.assertEqual(cfg["base_url"], _CUSTOM_URL)
        self.assertEqual(cfg["model"], _CUSTOM_MODEL)
        self.assertEqual(config.PROVIDER, "custom")
        self.assertEqual(config.SILICONFLOW_BASE_URL, _CUSTOM_URL)
        self.assertEqual(config.MODEL_NAME, _CUSTOM_MODEL)

        # 成功提示要带主机名，用户才认得出刚连的是 Kimi 还是别的平台。
        html = resp.get_data(as_text=True)
        self.assertIn("连接正常", html)
        self.assertIn("api.moonshot.cn", html)

    def test_post_custom_missing_fields_does_not_save(self):
        resp = self.client.post(
            "/api_key",
            data={"api_key": "sk-x", "provider": "custom", "base_url": _CUSTOM_URL},
            follow_redirects=True,
        )

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(os.path.exists(self.path), "缺模型名时不该写配置")
        self.assertIn("填了接口地址和模型名才能用", resp.get_data(as_text=True))

    def test_test_endpoint_receives_custom_base_url_and_model(self):
        seen = {}

        def fake_chat(*args, **kwargs):
            # 探测不再改写全局配置，目标地址/模型通过 override 显式传入。
            override = kwargs.get("override") or {}
            seen["base_url"] = override.get("base_url")
            seen["model"] = override.get("model")
            return "连接正常"

        with mock.patch("llm.chat", side_effect=fake_chat):
            resp = self.client.post(
                "/api_key/test",
                data={
                    "api_key": "sk-x",
                    "provider": "custom",
                    "base_url": _CUSTOM_URL,
                    "model": _CUSTOM_MODEL,
                },
                follow_redirects=True,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(seen["base_url"], _CUSTOM_URL)
        self.assertEqual(seen["model"], _CUSTOM_MODEL)
        # 先测一下绝不落盘。
        self.assertFalse(os.path.exists(self.path))
        self.assertIn("api.moonshot.cn", resp.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
