# -*- coding: utf-8 -*-
"""换简历 / 换 JD 后旧结果串台的回归测试。

复现路径：走完「上传 → 诊断 → 匹配 → 面试 → 报告」，再上传一份新简历。
期望：report / interview_state / train 被清空，/interview 不再展示上一份简历的报告。

同时覆盖 services.session_keys.invalidate 的依赖表本身。

用法：python tests/unit/test_session_invalidation.py
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.session_keys import DEPENDS_ON_JD, DEPENDS_ON_RESUME, invalidate

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "讲一个你独立解决的难题。", "focus": "问题解决", "followup": ""},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础", "followup": ""},
]
_DIAGNOSIS = {
    "score": 68,
    "summary": "有待提升",
    "issues": [{"category": "缺少数据量化", "issue": "没有数字成果"}],
}
_MATCH = {
    "score": 72,
    "rating": "较匹配",
    "score_reason": "技能方向一致",
    "matched_keywords": ["Python"],
    "missing_keywords": ["SQL"],
    "improvements": ["补充项目量化结果"],
}
_REPORT = {"overall_score": 85, "summary": "不错", "per_question": []}


class TestInvalidateHelper(unittest.TestCase):
    def test_resume_clears_report_and_interview_state(self):
        data = {
            "resume_raw": "新简历",
            "structured": {},
            "diagnosis": {},
            "jd": "JD",
            "match": {},
            "questions": [],
            "answers": [],
            "report": {},
            "interview_state": {},
            "train": {},
            "demo_answers": {},
            "optimized": "旧稿",
            # 步骤 3（2027-01-01）：推荐/选择/草稿都依赖简历
            "job_reco": {},
            "job_choice": {},
            "jd_draft": "draft",
            # 与简历无关的键不能被误删
            "followup_mode": "deep",
        }
        removed = invalidate(data, "resume")
        for key in DEPENDS_ON_RESUME:
            self.assertNotIn(key, data, key)
        self.assertEqual(set(removed), set(DEPENDS_ON_RESUME))
        self.assertEqual(data["resume_raw"], "新简历")
        self.assertEqual(data["followup_mode"], "deep")

    def test_jd_keeps_resume_dependent_results(self):
        data = {
            "structured": {},
            "diagnosis": {},
            "jd": "new",
            "match": {},
            "questions": [],
            "answers": [],
            "report": {},
            "interview_state": {},
            "train": {},
            "demo_answers": {},
            "optimized": "旧稿",
            # 步骤 3（2027-01-01）：换 JD 清掉选择/草稿，但推荐（只依赖简历）保留
            "job_reco": {"directions": []},
            "job_choice": {"position": "x"},
            "jd_draft": "draft",
        }
        removed = invalidate(data, "jd")
        self.assertEqual(set(removed), set(DEPENDS_ON_JD))
        # 诊断只依赖简历，换 JD 不应把它清掉
        self.assertIn("diagnosis", data)
        self.assertIn("structured", data)
        # 推荐方向只依赖简历 → 换 JD 不清
        self.assertIn("job_reco", data)
        self.assertEqual(data["jd"], "new")

    def test_unknown_source_raises(self):
        """来源拼错必须显式报错，避免又回到「漏清理但没人发现」。"""
        with self.assertRaises(ValueError):
            invalidate({}, "resum")


class TestNewResumeClearsInterviewReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False
        cls.client = cls.app.test_client()

    def setUp(self):
        import app as app_module

        app_module._SESSIONS.clear()
        self.client = self.app.test_client()
        with self.client.session_transaction() as s:
            import secrets

            s["sid"] = "t" + secrets.token_hex(4)

    def _data(self):
        import app as app_module

        with self.client.session_transaction() as s:
            sid = s["sid"]
        return app_module._SESSIONS[sid]["data"]

    @mock.patch("services.interview.evaluate_answers", return_value=_REPORT)
    @mock.patch("services.interview.decide_followup", return_value={"need": False, "question": ""})
    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    @mock.patch("services.matching.match_jd", return_value=_MATCH)
    @mock.patch("services.diagnosis.diagnose", return_value=_DIAGNOSIS)
    def test_new_resume_clears_downstream_report(
        self, _diagnose, _match, _questions, _followup, _evaluate
    ):
        # 1) 上传简历（同步入口；只存正文，不调模型）
        r = self.client.post("/resume/process", data={"resume_text": "张三 计算机 本科；某大学；实习：后端开发；技能：Python"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/resume/extract", r.headers.get("Location", ""))

        # 2) 诊断 → 3) JD 匹配 → 4) 生成题目 / 作答 / 生成报告
        self.assertEqual(self.client.get("/resume/diagnosis").status_code, 200)
        self.assertEqual(
            self.client.post("/jd/match", data={"jd": "Python 开发实习生"}).status_code,
            200,
        )
        self.assertEqual(self.client.get("/interview/start").status_code, 302)
        self.client.post("/interview/answer", data={"answer": "我做了 A 方案，提升 30%"})
        self.client.post("/interview/answer", data={"answer": "HTTPS 有证书加密"})
        self.assertEqual(self.client.post("/interview/submit").status_code, 200)

        data = self._data()
        self.assertTrue(data.get("report"))
        self.assertTrue(data.get("interview_state"))
        # 模拟用户在报告页做过深度训练（train 也必须随新简历失效）
        data["train"] = {"q1": [{"role": "user", "text": "这题怎么答？"}]}

        # 4) 换一份新简历：旧报告/访谈态/训练全部作废
        r = self.client.post("/resume/process", data={"resume_text": "李四 软件工程 硕士；某大学；实习：算法岗；技能：Python"})
        self.assertEqual(r.status_code, 302)

        data = self._data()
        for key in ("report", "interview_state", "train"):
            self.assertNotIn(key, data, key)

        # 步骤条第 4 步不再指向旧报告；直接访问也只会被引导回前置步骤
        r = self.client.get("/interview")
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("/interview", r.headers.get("Location", ""))


if __name__ == "__main__":
    unittest.main()
