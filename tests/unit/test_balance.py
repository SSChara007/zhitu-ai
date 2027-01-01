# -*- coding: utf-8 -*-
"""余额提示（2027-01-01）：查「还有没有额度」。

锁住的边界：
- 只认内置两家的余额接口（按 base_url 主机名）；自定义地址/其它平台不出数字；
- 超时/报错/返回看不懂 → ok=False + 原因，绝不抛、绝不编；
- 同一把 Key 5 分钟内不重复请求（失败 1 分钟内不重复）；
- 首页只放挂钩（/api/balance），不在 HTML 里写死余额数字。
"""
import unittest
from unittest import mock

import config
from services import balance


class BalanceParseTest(unittest.TestCase):
    def setUp(self):
        balance.reset_cache()

    def test_deepseek_parse(self):
        self.assertEqual(
            balance._parse_deepseek({"balance_infos": [{"currency": "CNY", "total_balance": "58.66"}]}),
            (58.66, "¥"),
        )
        self.assertEqual(
            balance._parse_deepseek({"balance_infos": [{"currency": "USD", "total_balance": "3.5"}]}),
            (3.5, "$"),
        )
        self.assertIsNone(balance._parse_deepseek({}))
        self.assertIsNone(balance._parse_deepseek({"balance_infos": [{"total_balance": "x"}]}))
        self.assertIsNone(balance._parse_deepseek(None))

    def test_siliconflow_parse(self):
        self.assertEqual(balance._parse_siliconflow({"data": {"totalBalance": "12.5"}}), (12.5, "¥"))
        self.assertEqual(balance._parse_siliconflow({"data": {"balance": "1.2"}}), (1.2, "¥"))
        self.assertIsNone(balance._parse_siliconflow({"data": {}}))
        self.assertIsNone(balance._parse_siliconflow(None))

    def test_endpoint_from_base_url(self):
        self.assertEqual(
            balance._endpoint("https://api.deepseek.com/v1"),
            ("deepseek", "https://api.deepseek.com/user/balance"),
        )
        self.assertEqual(
            balance._endpoint("https://api.siliconflow.cn/v1/"),
            ("siliconflow", "https://api.siliconflow.cn/v1/user/info"),
        )
        self.assertIsNone(balance._endpoint("https://api.moonshot.cn/v1"))
        self.assertIsNone(balance._endpoint(""))


class BalanceCheckTest(unittest.TestCase):
    def setUp(self):
        balance.reset_cache()

    def test_unsupported_or_no_key_returns_none_without_request(self):
        with mock.patch.object(balance, "_get") as get:
            self.assertIsNone(balance.check(base_url="https://api.moonshot.cn/v1", api_key="sk-x"))
            self.assertIsNone(balance.check(base_url="https://api.deepseek.com/v1", api_key=""))
        get.assert_not_called()

    def test_low_and_zero_and_failure(self):
        with mock.patch.object(balance, "_get", return_value={"data": {"totalBalance": "0.50"}}):
            info = balance.check(base_url="https://api.siliconflow.cn/v1", api_key="sk-1")
        self.assertTrue(info["ok"])
        self.assertTrue(info["low"])
        self.assertIn("偏少", info["line"])
        balance.reset_cache()
        with mock.patch.object(balance, "_get", return_value={"data": {"totalBalance": "0"}}):
            info = balance.check(base_url="https://api.siliconflow.cn/v1", api_key="sk-1")
        self.assertTrue(info["low"])
        self.assertIn("需充值", info["line"])
        balance.reset_cache()
        with mock.patch.object(balance, "_get", side_effect=RuntimeError("boom")):
            info = balance.check(base_url="https://api.deepseek.com/v1", api_key="sk-1")
        self.assertFalse(info["ok"])
        self.assertIn("查不到", info["line"])
        self.assertIn("RuntimeError", info["reason"])

    def test_cache_avoids_repeat_requests_and_force_refreshes(self):
        with mock.patch.object(balance, "_get", return_value={"data": {"totalBalance": "9"}}) as get:
            balance.check(base_url="https://api.siliconflow.cn/v1", api_key="sk-1")
            balance.check(base_url="https://api.siliconflow.cn/v1", api_key="sk-1")
            self.assertEqual(get.call_count, 1)
            balance.check(base_url="https://api.siliconflow.cn/v1", api_key="sk-1", force=True)
            self.assertEqual(get.call_count, 2)


class BalanceRouteTest(unittest.TestCase):
    def setUp(self):
        self.client = __import__("app").app.test_client()

    def test_route_hides_when_unsupported(self):
        with mock.patch("web.home.balance_service.check", return_value=None):
            data = self.client.get("/api/balance").get_json()
        self.assertFalse(data["supported"])

    def test_route_returns_line(self):
        fake = {"ok": True, "total": 12.3, "symbol": "¥", "line": "余额 ¥12.30", "low": False}
        with mock.patch("web.home.balance_service.check", return_value=fake):
            data = self.client.get("/api/balance").get_json()
        self.assertTrue(data["supported"])
        self.assertEqual(data["line"], "余额 ¥12.30")

    def test_route_never_500s(self):
        with mock.patch("web.home.balance_service.check", side_effect=RuntimeError("boom")):
            r = self.client.get("/api/balance")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["supported"])

    def test_home_has_balance_hook_without_hardcoded_number(self):
        with mock.patch.object(config, "SILICONFLOW_API_KEY", "sk-test"):
            html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="heroBalance"', html)
        self.assertIn('data-url="/api/balance"', html)
        self.assertNotRegex(html, r"余额 ¥\d", "页面里不能写死余额数字")


if __name__ == "__main__":
    unittest.main()
