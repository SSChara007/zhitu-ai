# -*- coding: utf-8 -*-
"""P1 闭环走查（2027-01-01）：报告 → 逐题训练 → 优化简历 → 导出。

走查发现的三个不顺手点，测试锁住修法：
1) 点动作卡「把第 N 题练透」跳到那道题时，「深度训练」折叠条还收着 → JS 里自动打开它
   （只开训练框，不自动开「看示范」，免得一点动作卡就触发一次模型调用）；
2) 示范/训练展开时会挤在 340px 的卡片格子里 → CSS 让这张卡也横跨整行（复用追问过程的写法）；
3) 练完/看完在折叠区底部没有出口 → 折叠区末尾也放一组「下载报告 / 下一步：优化简历」。
"""
import time
import unittest

import app as app_module

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "请讲一个你在团队里推动某件事的例子。", "focus": "行动力"},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础"},
]
_REPORT = {
    "overall_score": 62,
    "summary": "有具体动作和结果，但说服别人的部分还可以再细一点。",
    "per_question": [
        {"id": "q1", "score": 68, "comment": "动作、数字、结果都有。", "strengths": ["有数字有结果"], "weaknesses": ["推动过程里的阻力讲得不够"]},
        {"id": "q2", "score": 45, "comment": "只讲了加密。", "strengths": ["方向对"], "weaknesses": ["缺证书/握手细节"]},
    ],
    "expression": "表达清楚。",
    "logic_issues": [],
    "professional_advice": ["运营岗多讲数据指标。"],
    "improvement_plan": ["补数字", "把追问里的细节写进简历"],
}


class ReportLoopTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.sid = "loop-" + str(int(time.time() * 1000000))
        data = {
            "resume_plain": "王小雨 新闻学 本科；实习：公众号运营",
            "jd": "运营实习生",
            "diagnosis": {"score": 60, "summary": "x", "issues": []},
            "match": {"score": 72, "rating": "较匹配", "score_reason": "x", "matched_keywords": [], "missing_keywords": [], "improvements": []},
            "questions": _QUESTIONS,
            "report": _REPORT,
            "interview_state": {"questions": _QUESTIONS, "exchanges": [], "idx": 2, "done": True, "mode": "fast"},
        }
        app_module._SESSIONS[self.sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        with self.client.session_transaction() as s:
            s["sid"] = self.sid

    def test_action_cards_and_anchors_still_work(self):
        html = self.client.get("/interview").get_data(as_text=True)
        self.assertEqual(html.count('class="report-action"'), 3)
        for anchor in ("#qa-1", "#advice"):
            self.assertIn('href="%s"' % anchor, html)
        self.assertIn('id="qa-1"', html)
        self.assertIn('id="advice"', html)

    def test_bottom_exit_row_repeats_the_same_next_steps(self):
        html = self.client.get("/interview").get_data(as_text=True)
        # 下载报告 / 下一步：优化简历 各出现两次：首屏一排 + 折叠区末尾一排
        self.assertEqual(html.count("下载报告 (Word)"), 2)
        self.assertEqual(html.count("下载报告 (PDF)"), 2)
        # 文案还在 base.html 的 JS 注释里出现过一次，所以数按钮本身
        self.assertEqual(html.count(">下一步：优化简历 →</button>"), 2)
        self.assertEqual(html.count("/report/download/docx"), 2)

    def test_action_jump_opens_the_training_box(self):
        html = self.client.get("/interview").get_data(as_text=True)
        self.assertIn("el.querySelector('.train-box')", html)
        self.assertIn("trainBox.open = true", html)
        # 「看示范」不能自动打开（一打开就发一次模型请求）
        self.assertNotIn("answer-demo').open", html)

    def test_css_widens_demo_and_train_blocks(self):
        from pathlib import Path

        css = (Path(__file__).resolve().parents[2] / "static" / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn(
            ".qa-card:has(.answer-demo[open]),\n.qa-card:has(.train-box[open]) { grid-column: 1 / -1; }",
            css,
        )


if __name__ == "__main__":
    unittest.main()
