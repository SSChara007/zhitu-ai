# -*- coding: utf-8 -*-
"""T3（2027-01-01）：报告页逐题补「这题的追问过程」。

锁住：
- 报告逐题卡片里能展开这题的完整追问对话（你的回答 → 追问 → 补充 …），
  追问下面带 T1 的「为什么问这个」，标题带收尾理由；
- 没被追问过的题不出现这个块；
- `_turns_by_qid` 只取有 turns 的题，并带上 closing_reason。
"""
import time
import unittest

import app as app_module
from services.interview import init_state
from web.interview import _turns_by_qid

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "请讲一个你推动某件事的例子。", "focus": "行动力", "followup": "团队协作"},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础", "followup": ""},
]


class TurnsHelperTest(unittest.TestCase):
    def test_only_questions_with_turns_and_keeps_closing_reason(self):
        exchanges = [
            {
                "qid": "q1",
                "turns": [
                    {"role": "user", "text": "我组织了活动"},
                    {"role": "assistant", "text": "具体做了什么？", "why": "没说你自己做了什么"},
                ],
                "closing_reason": "你补上了动作和结果，够具体了",
            },
            {"qid": "q2", "turns": [], "closing_reason": ""},
        ]
        out = _turns_by_qid(exchanges)
        self.assertEqual(list(out), ["q1"])
        self.assertEqual(out["q1"]["turns"][1]["why"], "没说你自己做了什么")
        self.assertEqual(out["q1"]["closing_reason"], "你补上了动作和结果，够具体了")
        self.assertEqual(_turns_by_qid(None), {})


class ReportThreadPageTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        sid = "t3-" + str(int(time.time() * 1000000))
        questions = list(_QUESTIONS)
        state = init_state(questions)
        ex = state["exchanges"][0]
        ex["turns"] = [
            {"role": "user", "text": "我在社团里负责组织活动"},
            {"role": "assistant", "text": "具体做了什么？", "why": "没说你自己做了什么"},
            {"role": "user", "text": "我提议发海报到学院群，报名从 60 涨到 140"},
        ]
        ex["rounds"] = 1
        ex["closing_reason"] = "你补上了动作和结果，够具体了"
        data = {
            "resume_plain": "张三 某大学 计算机 本科；实习：某后端；技能：Python",
            "jd": "后端",
            "questions": questions,
            "report": {
                "overall_score": 60,
                "summary": "还行",
                "per_question": [
                    {"id": "q1", "score": 60, "comment": "可以", "strengths": ["有数字"], "weaknesses": ["细节"]},
                    {"id": "q2", "score": 50, "comment": "一般", "strengths": [], "weaknesses": []},
                ],
                "expression": "清楚",
                "improvement_plan": ["补数字"],
            },
            "interview_state": state,
        }
        app_module._SESSIONS[sid] = {
            "_created_at": time.time(),
            "_last_seen": time.time(),
            "data": data,
        }
        with self.client.session_transaction() as s:
            s["sid"] = sid

    def test_report_card_shows_full_thread(self):
        html = self.client.get("/interview").get_data(as_text=True)
        self.assertIn("这题的追问过程（追问 1 轮）", html)
        self.assertIn("你补上了动作和结果，够具体了", html)
        self.assertIn("具体做了什么？", html)
        self.assertIn("为什么问这个：没说你自己做了什么", html)
        self.assertIn("我提议发海报到学院群，报名从 60 涨到 140", html)
        self.assertEqual(html.count("这题的追问过程"), 1, "没被追问的 q2 不该出现这个块")

    def test_expanded_card_layout_css(self):
        """展开追问卡时：旁边没展开的卡不再被拉高、展开的那张横跨整行（不挤在 340px 里）。"""
        from pathlib import Path

        css = (Path(__file__).resolve().parents[2] / "static" / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn(
            ".qa-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; margin: 14px 0;\n"
            "  /* 每张卡按自己的内容长：展开一张时，旁边没展开的不能被拉成同样高 */ align-items: start; }",
            css,
        )
        self.assertIn(".qa-card:has(.qa-turns[open]) { grid-column: 1 / -1; }", css)


if __name__ == "__main__":
    unittest.main()
