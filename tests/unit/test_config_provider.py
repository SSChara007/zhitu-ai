# -*- coding: utf-8 -*-
"""config.resolve_provider 的单元测试：决定"这次用哪家服务、哪个模型、哪把 Key"。

这个函数是纯的（只吃 env dict 和 config.json 内容），所以不需要起服务、不需要真 Key。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402


class TestResolveProvider(unittest.TestCase):
    def test_siliconflow_key_from_env(self):
        r = config.resolve_provider({"SILICONFLOW_API_KEY": "sk-sf"}, {})
        self.assertEqual(r["provider"], "siliconflow")
        self.assertEqual(r["key"], "sk-sf")
        self.assertEqual(r["base_url"], "https://api.siliconflow.cn/v1")
        self.assertEqual(r["model"], "deepseek-ai/DeepSeek-V3")

    def test_deepseek_env_only_switches_provider(self):
        """机器上只装了 DEEPSEEK_API_KEY 时，自动按官网走（本项目本机就是这种情况）。"""
        r = config.resolve_provider({"DEEPSEEK_API_KEY": "sk-ds"}, {})
        self.assertEqual(r["provider"], "deepseek")
        self.assertEqual(r["key"], "sk-ds")
        self.assertEqual(r["base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(r["model"], "deepseek-flash")

    def test_config_file_provider_deepseek_uses_ds_key_not_stale_key(self):
        """本机 config.json 声明了 deepseek：不能把里面存的旧（硅基流动）Key 拿去用。"""
        r = config.resolve_provider(
            {"DEEPSEEK_API_KEY": "sk-ds"},
            {"provider": "deepseek", "api_key": "sk-old-siliconflow"},
        )
        self.assertEqual(r["provider"], "deepseek")
        self.assertEqual(r["key"], "sk-ds")

    def test_unknown_provider_falls_back(self):
        r = config.resolve_provider({}, {"provider": "openrouter", "api_key": "sk-x"})
        self.assertEqual(r["provider"], "siliconflow")
        # 2027-01-02（跨服务商回退修复）：provider 认不出来时，那把 Key 不知道是谁家的，
        # 不能发给硅基流动；没有 provider 字段的旧配置仍然可用（单独有用例）。
        self.assertEqual(r["key"], "")

    def test_explicit_env_overrides_base_url_and_model(self):
        r = config.resolve_provider(
            {
                "DEEPSEEK_API_KEY": "sk-ds",
                "SILICONFLOW_BASE_URL": "http://127.0.0.1:8080/v1",
                "SILICONFLOW_MODEL": "local-model",
            },
            {},
        )
        self.assertEqual(r["base_url"], "http://127.0.0.1:8080/v1")
        self.assertEqual(r["model"], "local-model")

    def test_config_file_base_url_used_when_no_env(self):
        r = config.resolve_provider({}, {"base_url": "https://example.com/v1", "model": "m1"})
        self.assertEqual(r["base_url"], "https://example.com/v1")
        self.assertEqual(r["model"], "m1")

    def test_nothing_configured(self):
        r = config.resolve_provider({}, {})
        self.assertEqual(r["provider"], "siliconflow")
        self.assertEqual(r["key"], "")

    def test_siliconflow_env_beats_ds_env(self):
        r = config.resolve_provider(
            {"SILICONFLOW_API_KEY": "sk-sf", "DEEPSEEK_API_KEY": "sk-ds"}, {}
        )
        self.assertEqual(r["provider"], "siliconflow")
        self.assertEqual(r["key"], "sk-sf")


if __name__ == "__main__":
    unittest.main()
