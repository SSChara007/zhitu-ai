# -*- coding: utf-8 -*-
"""回归：开演自检必须说真话。

- 没 Key 时必须红（现场第一句话就卡住）；
- Key 存在但连不通也必须红（"配了"和"能用"是两件事）；
- 演示模式没开要提醒（采集会真的联网）；
- 结论文案要能区分"别上台 / 可以但注意 / 干净"。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services import demo_check  # noqa: E402


class DemoCheckTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_pc_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def test_missing_key_is_red(self):
        with mock.patch("config.SILICONFLOW_API_KEY", ""):
            item = demo_check.check_api_key(verify=False)
        self.assertEqual(item["level"], "bad")
        self.assertIn("没有配置", item["detail"])

    def test_key_that_cannot_connect_is_red(self):
        """配了 Key 但调不通，现场一样完蛋——必须红。"""
        with mock.patch("config.SILICONFLOW_API_KEY", "sk-x"), \
                mock.patch("llm.chat", side_effect=RuntimeError("401 invalid key")):
            item = demo_check.check_api_key(verify=True)
        self.assertEqual(item["level"], "bad")
        self.assertIn("连不上", item["detail"])

    def test_working_key_is_green(self):
        with mock.patch("config.SILICONFLOW_API_KEY", "sk-x"), \
                mock.patch("llm.chat", return_value="ok"):
            item = demo_check.check_api_key(verify=True)
        self.assertEqual(item["level"], "ok")

    def test_demo_mode_off_is_a_warning(self):
        with mock.patch.object(demo_check.config, "DEMO_MODE", False):
            item = demo_check.check_demo_mode()
        self.assertEqual(item["level"], "warn")

    def test_verdict_distinguishes_bad_from_warn(self):
        with mock.patch("config.SILICONFLOW_API_KEY", ""):
            result = demo_check.run_all(verify_key=False)
        self.assertGreaterEqual(result["bad"], 1)
        self.assertIn("先别上台", result["verdict"])

    def test_all_checks_return_required_fields(self):
        result = demo_check.run_all(verify_key=False)
        for item in result["items"]:
            for field in ("key", "label", "level", "detail", "hint"):
                self.assertIn(field, item, f"{item.get('key')} 缺字段 {field}")
            self.assertIn(item["level"], ("ok", "warn", "bad"))


if __name__ == "__main__":
    unittest.main()
