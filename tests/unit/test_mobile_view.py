# -*- coding: utf-8 -*-
"""T4（2027-01-01）：窄屏 / 手机上能做完一次练习。

用 390px / 360px 的真实 iframe 视口验证过：面试页（首次作答 / 待答追问 / 全部答完）
没有横向溢出，按钮都能点。这里锁住支撑它的规则，防止以后改样式时被删掉。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class MobileViewCssTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")

    def test_base_viewport_does_not_overflow(self):
        self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1.0">',
                      (ROOT / "templates" / "base.html").read_text(encoding="utf-8"))
        self.assertIn(".steps { overflow-x: auto; padding-bottom: 4px; min-width: 0; }", self.css)
        self.assertIn(".container { overflow-x: hidden; }", self.css)

    def test_phone_size_media_rules(self):
        self.assertIn("@media (max-width: 480px) {", self.css)
        block = self.css.split("@media (max-width: 480px) {", 1)[1][:900]
        for needle in (
            ".mode-switch { flex-wrap: wrap; }",
            "white-space: nowrap;",
            ".chat-bubble { max-width: 94%; font-size: 13.5px; }",
            ".answer-form textarea { min-height: 120px; }",
        ):
            self.assertIn(needle, block, needle)

    def test_interview_page_marks_its_controls(self):
        html = (ROOT / "templates" / "interview.html").read_text(encoding="utf-8")
        # 手机上要能用到的控件与文案都在
        for needle in ("提交回答", "这题先跳过", "够了，进入下一题", "下一题", "生成评估报告"):
            self.assertIn(needle, html)


class TableCardsTest(unittest.TestCase):
    """手机上的宽表格：诊断问题清单 / 缺失关键词 / 示例体验 / 我提交过的 → 一行一张小卡片。"""

    def test_templates_use_table_cards(self):
        for name in ("diagnosis.html", "match_result.html", "example.html", "feedback.html"):
            html = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn('class="table-cards"', html, name)
            self.assertIn("data-label=", html, name)
            self.assertIn("<thead>", html, name)

    def test_css_rules(self):
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn("@media (max-width: 640px) {", css)
        self.assertIn(".table-cards thead { display: none; }", css)
        self.assertIn("content: attr(data-label);", css)


if __name__ == "__main__":
    unittest.main()
