# -*- coding: utf-8 -*-
"""回归：S-20261104-01 知识库优化（2026-12-31 批准并落地）。

1. 首页入口「它凭什么这么判断」改名「知识库」；
2. 知识库内页：建议不再被 60 字截断（整段显示成灰底块）、关键词不截断、
   去掉每张卡片的 n/8 序号与「刷新」按钮、列表加宽/右栏收窄并吸顶。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class KbLayoutTest(unittest.TestCase):
    def test_home_entry_is_called_knowledge_base(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<h4>知识库</h4>", html)
        self.assertIn("_kb_link", html, "改名后仍然链到知识库页")
        self.assertNotIn("<h4>它凭什么这么判断</h4>", html)

    def test_kb_page_title_and_toolbar(self):
        html = (ROOT / "templates" / "kb_admin.html").read_text(encoding="utf-8")
        self.assertIn("📚 知识库", html)
        self.assertNotIn('id="kbReloadBtn"', html, "「刷新」按钮已去掉")
        self.assertNotIn("kb-num", html)
        self.assertIn('id="kbAddBtn"', html, "新增按钮还在")
        self.assertIn("恢复默认", html, "恢复默认还在")
        self.assertIn("真实检索直接复用预览", html, "右侧检索预览还在")

    def test_advice_is_not_truncated(self):
        html = (ROOT / "templates" / "kb_admin.html").read_text(encoding="utf-8")
        self.assertNotIn("slice(0, 60)", html)
        self.assertIn("kb-advice", html, "建议整段显示为灰底块")

    def test_css_layout_and_advice_block(self):
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn("grid-template-columns: minmax(0, 1fr) 280px", css)
        self.assertIn(".kb-advice {", css)
        self.assertIn("@media (max-width: 1024px)", css)


if __name__ == "__main__":
    unittest.main()
