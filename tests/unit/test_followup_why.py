# -*- coding: utf-8 -*-
"""T1/T2（2027-01-01）：追问的「为什么」与收尾理由。

- decide_followup 多返回可选的 why（need=True）与 reason（need=False）；
  模型没给就不带这两个键，旧的两键调用方（含 mock）照常工作；
- 追问气泡下面显示「为什么问这个：…」；
- 本题收尾时把原因写进 exchanges[*].closing_reason，页面显示「上一题：…」/「最后一题：…」。
"""
import secrets
import unittest
from unittest import mock

from services import interview_flow
from services.interview import decide_followup, init_state

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "请讲一个你推动某件事的例子。", "focus": "行动力", "followup": "团队协作"},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础", "followup": ""},
    {"id": "q3", "category": "压力面", "q": "上线前发现严重 bug 怎么办？", "focus": "优先级", "followup": ""},
]


class DecideParseTest(unittest.TestCase):
    def _decide(self, raw):
        with mock.patch("services.interview.chat", return_value=raw):
            return decide_followup(_QUESTIONS[0], [{"role": "user", "text": "我组织了活动"}], [], 5)

    def test_why_kept_when_present(self):
        r = self._decide('{"need": true, "question": "具体做了什么？", "why": "你没说你自己做了什么"}')
        self.assertTrue(r["need"])
        self.assertEqual(r["why"], "你没说你自己做了什么")

    def test_old_two_key_output_still_exact(self):
        r = self._decide('{"need": true, "question": "再具体一点？"}')
        self.assertEqual(r, {"need": True, "question": "再具体一点？"})

    def test_reason_kept_when_stopping(self):
        r = self._decide('{"need": false, "question": "", "reason": "你补上了动作和结果，够具体了"}')
        self.assertEqual(r, {"need": False, "question": "", "reason": "你补上了动作和结果，够具体了"})

    def test_no_reason_no_extra_key(self):
        r = self._decide('{"need": false, "question": ""}')
        self.assertEqual(r, {"need": False, "question": ""})

    def test_exception_still_two_key_shape(self):
        with mock.patch("services.interview.chat", side_effect=RuntimeError("boom")):
            r = decide_followup(_QUESTIONS[0], [], [], 5)
        self.assertEqual(r, {"need": False, "question": ""})


class FlowClosingTest(unittest.TestCase):
    def _fresh(self):
        data = {"followup_mode": "deep", "questions": list(_QUESTIONS)}
        state = init_state(list(_QUESTIONS))
        return data, state, state["exchanges"][0]

    def test_turn_keeps_why_and_model_reason_is_saved(self):
        data, _state, ex = self._fresh()
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "具体做了什么？", "why": "你没说你自己做了什么"},
        ):
            self.assertTrue(interview_flow.maybe_followup(data, ex, _QUESTIONS[0]))
        self.assertEqual(ex["turns"][-1]["why"], "你没说你自己做了什么")
        self.assertTrue(ex["pending"])
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": False, "question": "", "reason": "你补上了动作和结果，够具体了"},
        ):
            self.assertFalse(interview_flow.maybe_followup(data, ex, _QUESTIONS[0]))
        self.assertFalse(ex["pending"])
        self.assertEqual(ex["closing_reason"], "你补上了动作和结果，够具体了")

    def test_old_shape_decision_does_not_add_why_key(self):
        data, _state, ex = self._fresh()
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "再具体一点？"},
        ):
            self.assertTrue(interview_flow.maybe_followup(data, ex, _QUESTIONS[0]))
        self.assertEqual(ex["turns"][-1], {"role": "assistant", "text": "再具体一点？"})

    def test_limit_writes_its_own_reason_without_model_call(self):
        data, _state, ex = self._fresh()
        ex["rounds"] = interview_flow.limit_for("deep")
        with mock.patch("services.interview.decide_followup") as decide:
            self.assertFalse(interview_flow.maybe_followup(data, ex, _QUESTIONS[0]))
        decide.assert_not_called()
        self.assertIn("上限", ex["closing_reason"])

    def test_skip_sets_its_own_reason_and_advances(self):
        data, state, ex = self._fresh()
        ex["turns"].append({"role": "user", "text": "首次回答"})
        ex["pending"] = True
        ex["followup_prompt"] = "再具体一点？"
        ex["rounds"] = 1
        interview_flow.skip_followup(state)
        self.assertIn("够了", ex["closing_reason"])
        self.assertEqual(state["idx"], 1)

    def test_no_decision_failure_does_not_claim_too_specific(self):
        data, _state, ex = self._fresh()
        with mock.patch("services.interview.decide_followup", return_value={"need": False, "question": ""}):
            self.assertFalse(interview_flow.maybe_followup(data, ex, _QUESTIONS[0]))
        self.assertEqual(ex["closing_reason"], "面试官没有再追问")


class RenderedPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as s:
            s["sid"] = secrets.token_hex(8)
        self._seed()

    def _seed(self, mode=None):
        import app as app_module

        with self.client.session_transaction() as s:
            sid = s["sid"]
        data = app_module._SESSIONS.setdefault(sid, app_module._new_session())["data"]
        data["questions"] = list(_QUESTIONS)
        data["interview_state"] = init_state(list(_QUESTIONS))
        if mode:
            data["followup_mode"] = mode

    def test_why_rendered_under_followup_bubble(self):
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "具体做了什么？", "why": "你没说你自己做了什么"},
        ):
            self.client.post("/interview/answer", data={"answer": "我组织了活动"})
        html = self.client.get("/interview/play").get_data(as_text=True)
        self.assertIn("为什么问这个：你没说你自己做了什么", html)

    def test_previous_question_reason_rendered(self):
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": False, "question": "", "reason": "你补上了动作和结果，够具体了"},
        ):
            self.client.post("/interview/answer", data={"answer": "我组织了活动"})
        html = self.client.get("/interview/play").get_data(as_text=True)
        self.assertIn("上一题：你补上了动作和结果，够具体了", html)
        self.assertIn("HTTP 与 HTTPS", html, "已经推进到下一题")

    def test_template_has_hooks(self):
        text = (__import__("pathlib").Path(__file__).resolve().parents[2] / "templates" / "interview.html").read_text(encoding="utf-8")
        self.assertIn("为什么问这个：{{ t.why }}", text)
        self.assertIn("上一题：", text)
        self.assertIn("最后一题：", text)
        self.assertNotIn("这条回答已经足够具体", text)


if __name__ == "__main__":
    unittest.main()
