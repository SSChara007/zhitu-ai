# -*- coding: utf-8 -*-
"""回归：面试答到一半要有出口。

后端 interview_submit 一直支持"有几题答了几题就出报告"，
但页面上没有入口：答到第 3 题想走，只能答完全部或关掉页面。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

RESUME = "张三 某大学 计算机 本科；实习：某公司后端；技能：Python / Flask / MySQL"
QUESTIONS = [{"id": "q1", "q": "介绍自己"}, {"id": "q2", "q": "讲项目"}, {"id": "q3", "q": "为什么选我们"}]


class EarlyFinishTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_iv_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _page(self, answered):
        import app as m

        exchanges = [
            {"qid": q["id"],
             "turns": [{"role": "user", "text": "答"}] if i < answered else [],
             "answer": "答" if i < answered else ""}
            for i, q in enumerate(QUESTIONS)
        ]
        data = {"resume_plain": RESUME, "jd": "后端", "questions": QUESTIONS,
                "interview_state": {"idx": answered, "exchanges": exchanges}}
        sid = "ef-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c.get("/interview/play", follow_redirects=True).get_data(as_text=True)

    def test_link_appears_after_first_answer(self):
        self.assertIn("用已答的 1 题生成报告", self._page(1))
        self.assertIn("用已答的 2 题生成报告", self._page(2))

    def test_no_link_before_answering(self):
        self.assertNotIn("用已答的", self._page(0))


if __name__ == "__main__":
    unittest.main()
