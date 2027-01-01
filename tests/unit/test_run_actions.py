# -*- coding: utf-8 -*-
"""回归：运行动作/叫法统一（2027-01-01 作者确认）。

- 整条流水线 = 「跑一次」；只跑 5 个检查器 = 「只重新自查」；
- 「自检流程」页/导航 → 「流水线」页；不再有「立即重跑」「跑一次自检流程」这类旧名字；
- 每日工单页与流水线页都有两个按钮，分别串到对的入口：
  跑一次 → /__dev/pipeline/run；只重新自查 → /__dev/daily/run。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class RunActionNamesTest(unittest.TestCase):
    def test_nav_and_pipeline_page_titles(self):
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn(">流水线</a>", base)
        self.assertNotIn(">自检流程</a>", base)
        pipe = (ROOT / "templates" / "opc_pipeline.html").read_text(encoding="utf-8")
        self.assertIn("{% block title %}每日流水线{% endblock %}", pipe)
        self.assertIn("<h2>每日流水线</h2>", pipe)
        self.assertIn("url_for('dev_pipeline_run')", pipe)
        self.assertIn("url_for('dev_daily_run')", pipe)
        self.assertNotIn("跑一次自检流程", pipe)

    def test_daily_page_has_two_actions_to_the_right_routes(self):
        html = (ROOT / "templates" / "opc_daily.html").read_text(encoding="utf-8")
        self.assertNotIn("立即重跑", html)
        self.assertNotIn("四个检查项并行跑", html)
        self.assertIn("5 个检查器并行跑", html)
        self.assertNotIn("上面四项", html)
        self.assertIn("url_for('dev_pipeline_run')", html)
        self.assertIn("url_for('dev_daily_run')", html)
        self.assertIn(">跑一次</button>", html)
        self.assertIn(">只重新自查</button>", html)
        # 只重新自查不调模型：不能让全局弹「AI 正在分析中…」
        self.assertIn("正在自查…（不调模型）", html)

    def test_no_old_run_label_left_in_templates(self):
        for tpl in sorted((ROOT / "templates").glob("*.html")):
            text = tpl.read_text(encoding="utf-8")
            self.assertNotIn("跑一次自检流程", text, tpl.name)
            self.assertNotIn("立即重跑", text, tpl.name)

    def test_daily_route_flash_mentions_five_checkers(self):
        src = (ROOT / "web" / "opc.py").read_text(encoding="utf-8")
        self.assertIn("已重新自查（5 个检查器，不抓情报不调模型）", src)
        self.assertNotIn("已重新跑完四个检查器", src)


if __name__ == "__main__":
    unittest.main()
