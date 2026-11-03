# -*- coding: utf-8 -*-
"""回归：展开说明后，面板必须换行到下面，且「收起」按钮留在原位。

用户报：宽屏下点开说明，面板跑到右边去了，想收起还得移动鼠标去找按钮。
根因是只写了 flex-basis:100%，但 max-width:900px 把"设想宽度"也压到 900，
超宽窗口（2532px）下它又能挤回第一行右侧。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

CSS = ROOT / "static" / "css" / "style.css"


class BannerPanelWrapsTest(unittest.TestCase):
    def _rule(self, selector: str) -> str:
        css = CSS.read_text(encoding="utf-8")
        start = css.index(selector)
        return css[start:css.index("}", start)]

    def test_panel_forces_its_own_line(self):
        rule = self._rule(".notice-more-body {")
        self.assertIn("min-width: 100%", rule, "超宽屏下必须靠 min-width 强制换行")
        self.assertNotIn("max-width: 900px", rule, "限宽不能留在换行判断的那一层")

    def test_readable_column_is_inner(self):
        rule = self._rule(".notice-more-inner {")
        self.assertIn("max-width: 900px", rule)
        self.assertIn("margin: 0 auto", rule)

    def test_markup_has_inner_wrapper(self):
        html = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn('class="notice-more-inner"', html)

    def test_toggle_and_panel_are_siblings(self):
        """按钮和面板是兄弟节点：展开时按钮不会跑到别处。"""
        html = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        toggle = html.index('id="noticeToggle"')
        panel = html.index('id="noticeMore"')
        self.assertLess(toggle, panel)
        between = html[toggle:panel]
        self.assertNotIn("<div class=\"card\"", between, "两者之间不该隔一层容器")


if __name__ == "__main__":
    unittest.main()
