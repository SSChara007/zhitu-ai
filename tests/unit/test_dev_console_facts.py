# -*- coding: utf-8 -*-
"""回归：开发者端的两处"数字会说谎"。

1) 总览"单测"卡片只报文件数（60），演示时远不如用例数（663）有说服力；
2) 演示脚本页把测试规模与提交数写死在模板里——它自己写着 585 条 / 53 次提交，
   早就过期了，而这正是我们拿来演示"文档过时会自动被发现"的那个产品。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

TESTS_DIR = str(Path(__file__).resolve().parent)


class PreflightCountsTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_pf_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def test_counts_actual_test_cases(self):
        from services import preflight

        files = preflight.list_test_files(TESTS_DIR)
        self.assertTrue(files, "应该能列出测试文件")
        cases = preflight.count_test_cases(files, TESTS_DIR)
        self.assertGreater(cases, 100, "用例数不该是 0——说明路径拼错了")
        card = preflight.unit_tests_status(files, cases)
        self.assertIn(str(cases), card["message"])
        self.assertIn("条用例", card["message"])

    def test_disk_card_hides_full_path(self):
        from services import preflight

        long_path = r"C:\Users\Someone\AppData\Local\Temp\zhitu_demo_x"
        card = preflight.disk_status(True, long_path)
        self.assertNotIn("C:\\Users", card["message"])
        self.assertIn("zhitu_demo_x", card["message"])


class DemoScriptUsesLiveNumbersTest(unittest.TestCase):
    def test_template_has_no_hardcoded_counts(self):
        # tests/unit → 上一级是 tests → 再上一级才是仓库根
        tpl = Path(TESTS_DIR).parents[1] / "templates" / "opc_demo.html"
        text = tpl.read_text(encoding="utf-8")
        for stale in ("585", "571", "48 个文件", "53 次提交"):
            self.assertNotIn(stale, text, f"演示脚本里还写死着旧数字 {stale}")


if __name__ == "__main__":
    unittest.main()
