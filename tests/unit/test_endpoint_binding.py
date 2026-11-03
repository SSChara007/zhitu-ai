# -*- coding: utf-8 -*-
"""回归测试：Key 和服务商/端点必须成套，不能串到另一家去。

真实事故：用户填的是 DeepSeek 官网的 Key，却报「硅基流动 的 API Key 无效」。
根因是配置里 provider 和 base_url 各自独立演化：
  · save_api_key 只写 provider，旧的 base_url 留在配置里
  · resolve_provider 让 cfg.base_url 的优先级高于所选服务商的默认值
于是请求发到了上一家的地址，拿着这一家的 Key，必然 401。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402


class EndpointBindingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # 配置路径现在跟着 ZT_DATA_DIR 走（一个变量管住所有落盘），
        # 测试用它隔离，绝不碰真实用户目录。
        self._old_data = os.environ.get("ZT_DATA_DIR")
        self._old_home = os.environ.get("USERPROFILE")
        os.environ["ZT_DATA_DIR"] = self.tmp.name
        os.environ["USERPROFILE"] = self.tmp.name

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = self._old_home
        if getattr(self, "_old_data", None) is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old_data
        self.tmp.cleanup()

    def _write(self, cfg):
        path = Path(self.tmp.name) / "config.json"
        path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    def test_saving_a_key_writes_matching_endpoint(self):
        config.save_api_key("sk-test", "deepseek")
        cfg = json.loads((Path(self.tmp.name) / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(cfg["base_url"], config.PROVIDER_DEFAULTS["deepseek"]["base_url"])
        self.assertEqual(cfg["model"], config.PROVIDER_DEFAULTS["deepseek"]["model"])

    def test_switching_provider_switches_endpoint_back(self):
        config.save_api_key("sk-test", "deepseek")
        config.save_api_key("sk-test", "siliconflow")
        cfg = json.loads((Path(self.tmp.name) / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["base_url"], config.PROVIDER_DEFAULTS["siliconflow"]["base_url"])
        self.assertEqual(cfg["model"], config.PROVIDER_DEFAULTS["siliconflow"]["model"])

    def test_stale_other_vendor_endpoint_is_ignored(self):
        """provider=deepseek，但配置里留着硅基流动的端点 → 必须忽略，用官网端点。"""
        self._write({
            "provider": "deepseek",
            "base_url": config.PROVIDER_DEFAULTS["siliconflow"]["base_url"],
            "model": config.PROVIDER_DEFAULTS["siliconflow"]["model"],
            "api_key": "sk-ds",
        })
        r = config.resolve_provider({}, config._load_local_config())
        self.assertEqual(r["provider"], "deepseek")
        self.assertEqual(r["base_url"], config.PROVIDER_DEFAULTS["deepseek"]["base_url"])

    def test_custom_proxy_endpoint_still_respected(self):
        """没有 provider 但填了自定义地址（代理/自建网关）→ 仍然采信。"""
        r = config.resolve_provider({}, {"base_url": "https://my-proxy.example/v1", "model": "m1"})
        self.assertEqual(r["base_url"], "https://my-proxy.example/v1")
        self.assertEqual(r["model"], "m1")


if __name__ == "__main__":
    unittest.main()
