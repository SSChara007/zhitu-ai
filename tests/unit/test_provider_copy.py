# -*- coding: utf-8 -*-
"""服务商引导文案的单元测试：首页「没 Key」卡片必须跟着当前服务商走。

历史 bug：首页写死「请填写你的硅基流动 API Key」，但本机 PROVIDER=deepseek 时
用户会照着提示去硅基流动申请 Key，填进来照样 401。这里锁住「文案 = 当前服务商」。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app as app_module  # noqa: E402
import config  # noqa: E402


class TestProviderInfo(unittest.TestCase):
    def test_deepseek(self):
        info = config.provider_info("deepseek")
        self.assertEqual(info["key"], "deepseek")
        self.assertEqual(info["name"], "DeepSeek 官网")
        self.assertEqual(info["console_url"], "https://platform.deepseek.com/api_keys")
        self.assertIn("创建 API Key", info["signup_hint"])

    def test_siliconflow(self):
        info = config.provider_info("siliconflow")
        self.assertEqual(info["key"], "siliconflow")
        self.assertEqual(info["name"], "硅基流动")
        self.assertEqual(info["console_url"], "https://cloud.siliconflow.cn/account/ak")
        self.assertIn("API 密钥", info["signup_hint"])

    def test_unknown_falls_back_to_siliconflow(self):
        # 与 resolve_provider 的未知值回退规则一致
        self.assertEqual(config.provider_info("whatever"), config.provider_info("siliconflow"))


class TestIndexKeyGuide(unittest.TestCase):
    """首页引导卡片：同一份模板，换服务商就该换文案与链接。"""

    def _home_html(self, provider, setup=False):
        # 同时把 Key 清空，否则页面走 can_start 分支、不渲染引导卡片。
        # 两个 patch 都限定在请求期间，退出即还原（不污染其它测试）。
        # 服务商下拉只出现在 ?setup=1 的高级区（默认首屏保持一个输入框），
        # 所以断言「默认选中项」时要打开 setup。
        with mock.patch.object(config, "PROVIDER", provider), mock.patch.object(
            config, "SILICONFLOW_API_KEY", ""
        ):
            with app_module.app.test_client() as client:
                resp = client.get("/?setup=1" if setup else "/")
                self.assertEqual(resp.status_code, 200)
                return resp.get_data(as_text=True)

    def test_deepseek_home_guides_to_deepseek(self):
        html = self._home_html("deepseek", setup=True)
        self.assertIn("DeepSeek 官网", html)
        self.assertIn("https://platform.deepseek.com/api_keys", html)
        # 精确断言旧的写死引导语已消失（页面别处出现「硅基流动」不在此列）
        self.assertNotIn("硅基流动的 API Key", html)
        # 当前生效的是 DeepSeek 时，下拉默认选中它
        self.assertIn('value="deepseek" selected', html)

    def test_siliconflow_home_guides_to_siliconflow(self):
        html = self._home_html("siliconflow", setup=True)
        self.assertIn("硅基流动", html)
        self.assertIn("https://cloud.siliconflow.cn/account/ak", html)
        # 设置页下拉现在提供两家内置 + 其它平台；这里锁的是「当前引导卡片
        # 仍指向硅基流动」，以及硅基流动选项处于选中状态。
        self.assertIn('value="siliconflow" selected', html)


class TestCheckApiKeyCopy(unittest.TestCase):
    """check_api_key 与首页共用 provider_info 文案，不能各说各的服务商。"""

    def test_deepseek_hint_uses_provider_info(self):
        with mock.patch.object(config, "PROVIDER", "deepseek"), mock.patch.object(
            config, "SILICONFLOW_API_KEY", ""
        ):
            ok, hint = config.check_api_key()
        self.assertFalse(ok)
        self.assertIn("DeepSeek 官网", hint)
        self.assertIn("https://platform.deepseek.com/api_keys", hint)
        self.assertNotIn("cloud.siliconflow.cn", hint)


if __name__ == "__main__":
    unittest.main()
