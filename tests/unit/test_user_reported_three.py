# -*- coding: utf-8 -*-
"""回归：用户报的三件事。

① 合规横幅展开后排版错乱——根因是横幅不是 flex 容器，展开的 details
   会被挤成半宽居中；现在改成按钮 + 兄弟面板；
② 上传时按钮一直停在"正在启动 AI 分析…"——加了启动/轮询两个看门狗；
③ 地址栏敲 /dev 得到"页面不存在"——现在会说明开发者端地址与启动方式。
"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class BannerLayoutTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_banner_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _home(self):
        import app as m

        return m.app.test_client().get("/").get_data(as_text=True)

    def test_banner_uses_button_not_details(self):
        """<details> 展开时整个元素占满一行，标题会被挤到第二行——不用它。"""
        html = self._home()
        self.assertIn('id="noticeToggle"', html)
        self.assertNotIn('<details class="notice-more"', html)

    def test_banner_is_flex(self):
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        block = css[css.index(".notice-bar {"):]
        block = block[:block.index("}")]
        self.assertIn("display: flex", block, "横幅必须是 flex，否则展开面板排不对")
        self.assertIn("flex-wrap: wrap", block)

    def test_panel_starts_hidden(self):
        self.assertIn('id="noticeMore" hidden', self._home())


class UploadWatchdogTest(unittest.TestCase):
    def test_startup_and_stall_watchdogs_present(self):
        html = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("启动超时", html)
        self.assertIn("这一步比平时久", html)
        self.assertIn("25000", html, "启动看门狗 25 秒")
        self.assertIn("90000", html, "轮询看门狗 90 秒")

    def test_server_is_threaded(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("threaded=True", src, "长任务不能堵住整个应用")


class DevAliasTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_dev_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def test_dev_path_explains_itself_when_off(self):
        import config

        with mock.patch.object(config, "DEV_MODE", False):
            import app as m

            r = m.app.test_client().get("/dev")
        self.assertEqual(r.status_code, 404)
        body = r.get_data(as_text=True)
        self.assertIn("开发者端没有开启", body)
        self.assertIn("--dev", body)

    def test_unknown_dev_subpath_is_still_explained(self):
        import config

        with mock.patch.object(config, "DEV_MODE", False):
            import app as m

            r = m.app.test_client().get("/__dev/daily")
        body = r.get_data(as_text=True)
        self.assertIn("__dev", body)


if __name__ == "__main__":
    unittest.main()
