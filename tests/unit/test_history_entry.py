# -*- coding: utf-8 -*-
"""复盘入口的显示条件：有记录才出现，没记录不出现。

背景：复盘页以前只有一个入口——报告页最底部"保存到本机"提示里的一个小链接。
保存完记录、关掉程序，下次打开就再也找不到这个功能了。现在顶栏与面试页都加入口，
但只在确实有记录时显示：点进空页面只会让人以为坏了。
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import app as app_module  # noqa: E402


class HistoryEntryTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def _home_html(self) -> str:
        return self.client.get("/").get_data(as_text=True)

    def test_no_link_when_there_is_no_history(self):
        with mock.patch("services.history.load_all", return_value=[]):
            html = self._home_html()
        self.assertNotIn("面试复盘", html)

    def test_link_appears_with_history(self):
        with mock.patch("services.history.load_all", return_value=[{"id": "r1"}]):
            html = self._home_html()
        self.assertIn("面试复盘", html)
        self.assertIn("/interview/history", html)

    def test_broken_history_file_does_not_break_pages(self):
        """history.json 损坏/权限异常时，入口消失即可，页面必须照常渲染。"""
        with mock.patch("services.history.load_all", side_effect=OSError("disk gone")):
            html = self._home_html()
        self.assertNotIn("面试复盘", html)
        self.assertIn("职途 AI", html)

    def test_home_no_longer_links_to_interview_start_in_hero(self):
        """首页那个「或先看一次模拟面试」是死路（没简历会被弹回上传页），已删除。"""
        html = self._home_html()
        self.assertNotIn("或先看一次模拟面试", html)


if __name__ == "__main__":
    unittest.main()
