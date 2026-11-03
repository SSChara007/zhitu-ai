# -*- coding: utf-8 -*-
"""回归：五步走完后必须有出口。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

RESUME = "张三 某大学 计算机 本科；实习：某公司后端；技能：Python / Flask / MySQL"


class ProgressWrapUpTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_prog_")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _page(self, data):
        import app as m

        sid = "prog-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": dict(data)}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c.get("/progress", follow_redirects=True).get_data(as_text=True)

    def _full(self):
        return {
            "resume_plain": RESUME, "resume_raw": RESUME,
            "diagnosis": {"score": 62}, "jd": "后端",
            "match": {"score": 70}, "questions": [{"id": "q1", "q": "题"}],
            "answers": {"q1": "答"}, "report": {"per_question": []},
            "optimized": {"resume_text": "优化稿"},
        }

    def test_finished_shows_downloads_and_restart(self):
        """走完五步，用户要能把成果拿走、或者换个岗位重来。"""
        html = self._page(self._full())
        self.assertIn("把成果带走", html)
        self.assertIn("下载改好的简历", html)
        self.assertIn("下载面试评估报告", html)
        self.assertIn("清空重新开始", html)

    def test_unfinished_does_not_show_it(self):
        data = self._full()
        data.pop("optimized")
        data.pop("report")
        html = self._page(data)
        self.assertNotIn("把成果带走", html)


if __name__ == "__main__":
    unittest.main()
