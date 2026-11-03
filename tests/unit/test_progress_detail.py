# -*- coding: utf-8 -*-
"""回归：进度页要显示"我做到哪了、得了多少分"。

以前只有"已完成/待完成"两个词。分数和答题进度都在会话里，页面不说，
用户就没有任何"我比刚来时好多少"的证据。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

RESUME = "张三 某大学 计算机 本科；实习：某公司后端；技能：Python / Flask / MySQL"


class ProgressDetailTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_pd_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _page(self, data):
        import app as m

        sid = "pd-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c.get("/progress", follow_redirects=True).get_data(as_text=True)

    def test_scores_are_shown(self):
        html = self._page({
            "resume_plain": RESUME, "resume_raw": RESUME,
            "diagnosis": {"score": 62}, "jd": "后端", "match": {"score": 70},
        })
        self.assertIn("62 分", html)
        self.assertIn("匹配 70", html)

    def test_partial_interview_shows_progress_and_continue(self):
        questions = [{"id": f"q{i}", "q": f"题{i}"} for i in range(1, 7)]
        exchanges = [
            {"qid": "q1", "turns": [{"role": "user", "text": "答"}], "answer": "答"},
            {"qid": "q2", "turns": [{"role": "user", "text": "答"}], "answer": "答"},
        ] + [{"qid": f"q{i}", "turns": [], "answer": ""} for i in range(3, 7)]
        html = self._page({
            "resume_plain": RESUME, "resume_raw": RESUME, "jd": "后端",
            "questions": questions,
            "interview_state": {"idx": 2, "exchanges": exchanges},
        })
        self.assertIn("已答 2/6 题", html)
        self.assertIn("继续模拟面试", html)


if __name__ == "__main__":
    unittest.main()
