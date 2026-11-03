# -*- coding: utf-8 -*-
"""回归：「展开完整报告」要像一个按钮，不是 13px 灰字。

报告页最难的一步做完之后，下面是完整报告（逐题点评/分析/建议），
以前只有一个不起眼的折叠链接，用户容易以为页面到此为止。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class ReportMoreButtonTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_rm_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _report_html(self):
        import app as m

        data = {
            "resume_plain": "张三 某大学 计算机 本科；实习：某后端；技能：Python",
            "jd": "后端",
            "questions": [{"id": "q1", "q": "介绍自己"}],
            "report": {"overall_score": 60, "summary": "还行",
                       "per_question": [{"id": "q1", "score": 60, "comment": "可以",
                                         "model_answer": "示范"}],
                       "expression": "清楚", "improvement_plan": ["补数字"]},
        }
        sid = "rm-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c.get("/interview", follow_redirects=True).get_data(as_text=True)

    def test_summary_is_a_button_with_two_labels(self):
        html = self._report_html()
        self.assertIn("report-more-btn", html)
        self.assertIn("展开完整报告", html)
        self.assertIn("收起完整报告", html)
        self.assertIn("逐题点评", html)

    def test_css_styles_it_as_a_block(self):
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        start = css.index(".report-more > summary.report-more-btn")
        block = css[start:start + 700]
        for token in ("display: flex", "border-radius", "cursor: pointer", "background"):
            self.assertIn(token, block, f"展开条缺少 {token}，看起来就不像按钮")

    def test_open_state_swaps_labels_by_css(self):
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".report-more[open] .rm-when-open { display: inline; }", css)
        self.assertIn(".report-more[open] .rm-when-closed { display: none; }", css)


if __name__ == "__main__":
    unittest.main()
