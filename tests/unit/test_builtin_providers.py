# -*- coding: utf-8 -*-
"""更多可切换的模型服务商（2027-01-01）：智谱 GLM / Kimi（月之暗面）/ 通义千问 变成内置可选。

锁住：
- 三家的默认地址与模型都在 PROVIDER_DEFAULTS，且每家有对应的展示文案（名称/控制台/申请提示）；
- 用 ZHITU_PROVIDER=zhipu（或本机 config provider）能解析到它的端点；
- 换到新内置服务商时，绝不把别家的 Key 发过去（旧 Key 属硅基流动 → 新服务商 key 为空，
  提示语指向新服务商的控制台）；
- save_api_key 会把新服务商的默认端点一起写进 config；
- 首页 ?setup=1 的下拉里能看到这三家，当前服务商被选中。
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402

_NEW = ("zhipu", "moonshot", "dashscope")
_ENV_KEYS = ("ZHITU_PROVIDER", "SILICONFLOW_API_KEY", "DEEPSEEK_API_KEY", "SILICONFLOW_BASE_URL", "SILICONFLOW_MODEL")


class ProviderDefaultsTest(unittest.TestCase):
    def test_new_providers_have_endpoints_and_models(self):
        hosts = {"zhipu": "open.bigmodel.cn", "moonshot": "api.moonshot.cn", "dashscope": "dashscope.aliyuncs.com"}
        for name, host in hosts.items():
            defaults = config.PROVIDER_DEFAULTS[name]
            self.assertIn(host, defaults["base_url"])
            self.assertTrue(defaults["model"], name)

    def test_every_provider_has_display_copy(self):
        for name in config.PROVIDER_DEFAULTS:
            info = config.provider_info(name)
            self.assertEqual(info["key"], name, name)
            self.assertTrue(info["name"], name)
        for name in _NEW:
            self.assertTrue(config.provider_info(name)["console_url"].startswith("https://"), name)
            self.assertTrue(config.provider_info(name)["signup_hint"], name)

    def test_display_names(self):
        self.assertEqual(config.provider_info("zhipu")["name"], "智谱 GLM")
        self.assertIn("Kimi", config.provider_info("moonshot")["name"])
        self.assertEqual(config.provider_info("dashscope")["name"], "通义千问")


class ResolveNewProviderTest(unittest.TestCase):
    def test_env_selects_new_provider_with_its_saved_key(self):
        cfg = {"provider": "zhipu", "api_key": "sk-zp", "api_key_source": "ui"}
        r = config.resolve_provider({"ZHITU_PROVIDER": "zhipu"}, cfg)
        self.assertEqual((r["provider"], r["key"]), ("zhipu", "sk-zp"))
        self.assertEqual(r["base_url"], config.PROVIDER_DEFAULTS["zhipu"]["base_url"])
        self.assertEqual(r["model"], config.PROVIDER_DEFAULTS["zhipu"]["model"])

    def test_other_vendors_key_is_not_sent_to_a_new_provider(self):
        """配置里那把 Key 是硅基流动的（UI 存的）→ 拨到 zhipu 时不能拿它去发（会 401 / 泄露）。"""
        cfg = {"provider": "siliconflow", "api_key": "sk-sf", "api_key_source": "ui"}
        r = config.resolve_provider({"ZHITU_PROVIDER": "zhipu"}, cfg)
        self.assertEqual(r["provider"], "zhipu")
        self.assertEqual(r["key"], "")
        self.assertEqual(r["base_url"], config.PROVIDER_DEFAULTS["zhipu"]["base_url"])

    def test_deepseek_env_key_does_not_leak_into_new_provider(self):
        r = config.resolve_provider({"ZHITU_PROVIDER": "moonshot", "DEEPSEEK_API_KEY": "sk-ds"}, {})
        self.assertEqual(r["provider"], "moonshot")
        self.assertEqual(r["key"], "")

    def test_no_key_hint_points_to_the_new_provider_console(self):
        with mock.patch.object(config, "PROVIDER", "zhipu"), mock.patch.object(config, "SILICONFLOW_API_KEY", ""):
            ok, hint = config.check_api_key()
        self.assertFalse(ok)
        self.assertIn("智谱 GLM", hint)
        self.assertIn("open.bigmodel.cn", hint)
        self.assertIn("换平台", hint)
        self.assertIn("示例体验", hint)

    def test_custom_presets_still_cover_the_six_entries(self):
        # 内置新增三家后，custom 的预设按钮仍保留（方便自定义端点/代理），不受影响
        self.assertEqual(len(config.CUSTOM_PRESETS), 6)
        self.assertEqual(
            [p["key"] for p in config.CUSTOM_PRESETS],
            ["moonshot", "zhipu", "dashscope", "openai", "ollama", "custom"],
        )


class SaveNewProviderTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = os.path.join(self._dir.name, "config.json")
        p = mock.patch.object(config, "_config_file", return_value=self.path)
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {k: "" for k in _ENV_KEYS})
        env.start()
        self.addCleanup(env.stop)

    def test_save_writes_provider_defaults(self):
        self.assertTrue(config.save_api_key("sk-moon", "moonshot"))
        with open(self.path, encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["provider"], "moonshot")
        self.assertEqual(cfg["base_url"], config.PROVIDER_DEFAULTS["moonshot"]["base_url"])
        self.assertEqual(cfg["model"], config.PROVIDER_DEFAULTS["moonshot"]["model"])
        resolved = config.resolve_provider({}, cfg)
        self.assertEqual((resolved["provider"], resolved["key"]), ("moonshot", "sk-moon"))
        self.assertEqual(resolved["base_url"], config.PROVIDER_DEFAULTS["moonshot"]["base_url"])


class IndexSetupTest(unittest.TestCase):
    """首页 ?setup=1 的下拉要有这三家，当前生效那家默认选中。"""

    def _html(self, provider):
        with mock.patch.object(config, "PROVIDER", provider), mock.patch.object(
            config, "SILICONFLOW_API_KEY", ""
        ):
            import app as app_module

            client = app_module.app.test_client()
            return client.get("/?setup=1").get_data(as_text=True)

    def test_dropdown_lists_new_providers_and_selects_current(self):
        html = self._html("zhipu")
        for name in ("zhipu", "moonshot", "dashscope"):
            self.assertIn('value="%s"' % name, html)
        self.assertIn('value="zhipu" selected', html)
        self.assertIn("智谱 GLM", html)
        self.assertIn("Kimi（月之暗面）", html)
        self.assertIn("通义千问", html)
        # 没 Key 的引导卡片：控制台链接也要能指向这三家
        self.assertIn("https://open.bigmodel.cn/usercenter/apikeys", html)
        self.assertIn("https://platform.moonshot.cn/console/api-keys", html)


if __name__ == "__main__":
    unittest.main()
