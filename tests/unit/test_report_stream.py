# -*- coding: utf-8 -*-
"""前端流式接线收尾（2027-01-01）：报告页的「看示范 / 深度训练」改用 SSE 真逐字。

锁住：
- services.interview 里真的有 generate_model_answer_stream（路由一直在 import 它，
  但以前从没定义过——同步时代没暴露，这次接线时一调就 ImportError）；
- /report/answer/<qid>/stream 边吐 delta、结束后缓存范文；缓存命中不调模型；
- /report/train/<qid>/stream 边吐 delta、结束后把 AI 回复落进 data['train'][qid]['turns']；
- 模型报错时发 error 事件并回滚用户这句；
- report.html 用 ZT.streamSSE 调两个 /stream 接口，旧的「同步 + 假打字机」已删；
- 面试答题仍走同步页（/interview/answer_stream 只做整块推送，没有逐字收益，前端不接）。
"""
import time
import unittest
from pathlib import Path
from unittest import mock

import app as app_module
from llm import LLMError

ROOT = Path(__file__).resolve().parents[2]


class StreamHelpersTest(unittest.TestCase):
    def test_model_answer_stream_exists_and_shares_prompt(self):
        from services import interview

        self.assertTrue(callable(getattr(interview, "generate_model_answer_stream", None)))
        q = {"category": "行为面", "q": "请讲一个例子。"}
        user = interview._model_answer_user_prompt(q)
        self.assertIn("面试题（行为面）：请讲一个例子。", user)
        self.assertEqual(interview._model_answer_user_prompt({"q": "  "}), "")
        # 同步与流式共用同一段 user prompt（两边说的话必须一致）
        with mock.patch("services.interview.chat", return_value="同步回答") as fake_chat:
            interview.generate_model_answer(q)
        with mock.patch("services.interview.chat_stream", return_value=iter(["a", "b"])) as fake_stream:
            pieces = list(interview.generate_model_answer_stream(q))
        self.assertEqual(fake_chat.call_args[0][1], fake_stream.call_args[0][1])
        self.assertEqual(pieces, ["a", "b"])

    def test_model_answer_stream_rejects_empty_question(self):
        from services import interview

        with self.assertRaises(LLMError):
            list(interview.generate_model_answer_stream({"q": " "}))


class StreamEndpointsTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.sid = "st-" + str(int(time.time() * 1000000))
        qs = [{"id": "q1", "category": "行为面", "q": "请讲一个你推动某件事的例子。", "focus": "行动力"}]
        data = {
            "resume_plain": "简历",
            "jd": "运营实习生",
            "questions": qs,
            "report": {"overall_score": 60, "summary": "s", "per_question": [{"id": "q1", "score": 60, "comment": "c"}]},
            "answers": [{"id": "q1", "turns": [{"role": "user", "text": "我组织了活动"}]}],
        }
        app_module._SESSIONS[self.sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        with self.client.session_transaction() as s:
            s["sid"] = self.sid

    def _data(self):
        return app_module._SESSIONS[self.sid]["data"]

    def _post(self, url, **kwargs):
        """把消费流体的动作也放在 mock 作用域里（生成器是惰性的）。"""
        r = self.client.post(url, **kwargs)
        return r, r.get_data(as_text=True)

    def test_demo_stream_emits_deltas_and_caches(self):
        def fake_gen(q, turns):
            yield "第一块"
            yield "第二块"

        with mock.patch("services.interview.generate_model_answer_stream", side_effect=fake_gen):
            r, body = self._post("/report/answer/q1/stream")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/event-stream", r.headers.get("Content-Type", ""))
        self.assertIn('"delta": "第一块"', body)
        self.assertIn('"delta": "第二块"', body)
        self.assertIn('"done": true', body)
        self.assertEqual(self._data()["demo_answers"]["q1"], "第一块第二块")

    def test_demo_stream_cache_hit_does_not_call_model(self):
        self._data()["demo_answers"] = {"q1": "已缓存的范文"}
        with mock.patch("services.interview.generate_model_answer_stream") as fake:
            r, body = self._post("/report/answer/q1/stream")
        fake.assert_not_called()
        self.assertIn("已缓存的范文", body)
        self.assertIn('"cached": true', body)

    def test_train_stream_emits_and_persists(self):
        def fake_gen(q, history):
            yield "先讲情境"
            yield "再讲动作"

        with mock.patch("services.interview.generate_train_reply_stream", side_effect=fake_gen):
            r, body = self._post("/report/train/q1/stream", data={"msg": "从哪答起"})
        self.assertEqual(r.status_code, 200)
        self.assertIn('"delta": "先讲情境"', body)
        self.assertIn('"done": true', body)
        turns = self._data()["train"]["q1"]["turns"]
        self.assertEqual(turns[-2], {"role": "user", "text": "从哪答起"})
        self.assertEqual(turns[-1], {"role": "assistant", "text": "先讲情境再讲动作"})

    def test_train_stream_error_rolls_back_user_turn(self):
        def fake_gen(q, history):
            yield "半句"
            raise LLMError("网络断了", kind="network")

        with mock.patch("services.interview.generate_train_reply_stream", side_effect=fake_gen):
            r, body = self._post("/report/train/q1/stream", data={"msg": "从哪答起"})
        self.assertIn('"error"', body)
        self.assertIn("网络断了", body)
        self.assertEqual(self._data()["train"]["q1"]["turns"], [])

    def test_train_stream_requires_message(self):
        r = self.client.post("/report/train/q1/stream", data={"msg": "  "})
        self.assertEqual(r.status_code, 400)


class ReportTemplateWiringTest(unittest.TestCase):
    def test_report_html_uses_streams(self):
        html = (ROOT / "templates" / "report.html").read_text(encoding="utf-8")
        self.assertIn("ZT.streamSSE('/report/train/' + encodeURIComponent(qid) + '/stream'", html)
        self.assertIn("ZT.streamSSE('/report/answer/' + encodeURIComponent(qid) + '/stream'", html)
        self.assertNotIn("fetch('/report/answer/' + encodeURIComponent(qid), {", html)
        self.assertNotIn("fetch('/report/train/' + encodeURIComponent(qid), {", html)
        self.assertNotIn("function typeText", html)   # 假打字机已删（流式真逐字）

    def test_report_html_keeps_thinking_bubble_and_error_paths(self):
        html = (ROOT / "templates" / "report.html").read_text(encoding="utf-8")
        self.assertIn("onDelta", html)
        self.assertIn("onError", html)
        self.assertIn("hideThinking()", html)

    def test_interview_answer_stream_stays_unwired(self):
        """面试答题的流式接口只是整块推送，没有逐字收益：前端继续走同步页。"""
        html = (ROOT / "templates" / "interview.html").read_text(encoding="utf-8")
        self.assertNotIn("fetch('/interview/answer_stream", html)
        self.assertNotIn("streamSSE", html)
        # 那段没人调用的旧流式代码（appendStream）也清掉了
        self.assertNotIn("function appendStream", html)


if __name__ == "__main__":
    unittest.main()
