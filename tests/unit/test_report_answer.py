# -*- coding: utf-8 -*-
"""报告页「满分示范回答」按需生成：服务函数 + 接口行为。

背景：评估报告把 6 题范文一起生成时，一次要吐 2000+ token，实测 41 秒。
改成懒加载后，报告 10-15 秒出，点开某题再单独请求。这里锁住新接口的契约。
"""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app as app_module  # noqa: E402
import services.interview as interview_service  # noqa: E402
from llm import LLMError  # noqa: E402


class TestGenerateModelAnswerService(unittest.TestCase):
    def setUp(self):
        self._orig = interview_service.chat
        self.calls = []

    def tearDown(self):
        interview_service.chat = self._orig

    def _fake_chat(self, reply):
        def fake(system, user, **kwargs):
            self.calls.append({"user": user, "max_tokens": kwargs.get("max_tokens")})
            return reply

        interview_service.chat = fake

    def test_returns_stripped_answer(self):
        self._fake_chat("  先给结论，再分点展开。  ")
        out = interview_service.generate_model_answer({"id": "q1", "q": "你如何做索引优化？", "category": "专业面"})
        self.assertEqual(out, "先给结论，再分点展开。")
        self.assertIn("你如何做索引优化？", self.calls[0]["user"])

    def test_includes_user_turns_when_given(self):
        self._fake_chat("示范正文")
        interview_service.generate_model_answer(
            {"id": "q1", "q": "题目", "category": "行为面"},
            [{"role": "user", "text": "我负责订单系统"}, {"role": "assistant", "text": "具体怎么做的？"}],
        )
        user = self.calls[0]["user"]
        self.assertIn("我负责订单系统", user)
        self.assertIn("具体怎么做的？", user)

    def test_empty_question_raises(self):
        with self.assertRaises(LLMError):
            interview_service.generate_model_answer({"id": "q1", "q": "   "})


class TestReportAnswerRoute(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.app.config["TESTING"] = True
        app_module._SESSIONS.clear()
        self.sid = "test-report-answer"
        app_module._SESSIONS[self.sid] = {
            "_created_at": time.time(),
            "data": {
                "report": {"overall_score": 70},
                "questions": [{"id": "q1", "q": "讲一下你的项目", "category": "行为面"}],
                "answers": [{"id": "q1", "turns": [{"role": "user", "text": "我做了订单系统"}]}],
            },
        }
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["sid"] = self.sid
        self._orig = interview_service.chat

    def tearDown(self):
        interview_service.chat = self._orig
        app_module._SESSIONS.clear()

    def _data(self):
        return app_module._SESSIONS[self.sid]["data"]

    def test_requires_report(self):
        self._data().pop("report")
        resp = self.client.post("/report/answer/q1")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("error", resp.get_json())

    def test_unknown_question(self):
        resp = self.client.post("/report/answer/q999")
        self.assertEqual(resp.status_code, 400)

    def test_success_then_cached(self):
        calls = []

        def fake(system, user, **kwargs):
            calls.append(user)
            return "示范：先结论，再讲取舍。"

        interview_service.chat = fake
        first = self.client.post("/report/answer/q1")
        self.assertEqual(first.status_code, 200)
        self.assertIn("示范", first.get_json()["answer"])
        self.assertEqual(len(calls), 1)

        second = self.client.post("/report/answer/q1")
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.get_json().get("cached"))
        self.assertEqual(len(calls), 1, "第二次应该命中会话缓存，不再调模型")

    def test_llm_error_becomes_502(self):
        def boom(system, user, **kwargs):
            raise LLMError("模型超时", kind="timeout")

        interview_service.chat = boom
        resp = self.client.post("/report/answer/q1")
        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())


if __name__ == "__main__":
    unittest.main()
