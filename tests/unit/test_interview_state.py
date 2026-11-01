# -*- coding: utf-8 -*-
"""面试逐题对话 + 报告页深度训练专项测试。

覆盖：
- init_state：由题目初始化对话状态
- material_for_eval：多轮 turns → evaluate 输入
- 同步链路：/interview/start 生成 → /interview/play 展示当前题 → /interview/answer 存答
  → /interview/next 前进 / 末题 done → /interview/submit 评估（mock）
- 报告页深度训练：/report/train/<qid> 同步聊天气泡追加（有报告可用 / 无报告拒绝 / LLM 失败报错）
- 回溯：/interview 无报告时引导到 interview_play

用法：python tests/unit/test_interview_state.py
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.interview import init_state, material_for_eval

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "讲一个你独立解决的难题。", "focus": "问题解决", "followup": ""},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础", "followup": ""},
]


class TestStateHelpers(unittest.TestCase):
    def test_init_state(self):
        s = init_state(_QUESTIONS)
        self.assertEqual(len(s["exchanges"]), 2)
        self.assertEqual(s["idx"], 0)
        self.assertFalse(s["done"])
        self.assertEqual(s["exchanges"][0]["turns"], [])

    def test_material_for_eval_merges_turns(self):
        s = init_state(_QUESTIONS)
        s["exchanges"][0]["turns"] = [
            {"role": "user", "text": "我用了重试机制"},
            {"role": "assistant", "text": "重试几次？怎么判断失败？"},
        ]
        mat = material_for_eval(_QUESTIONS, s)
        self.assertEqual(len(mat), 2)
        self.assertEqual(mat[0]["turns"][1]["text"], "重试几次？怎么判断失败？")
        # 未回答的题给空 answer 兜底
        self.assertEqual(mat[1]["answer"], "")


class TestInterviewFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False
        cls.client = cls.app.test_client()

    def _new_sid(self):
        with self.client.session_transaction() as s:
            import secrets

            s["sid"] = secrets.token_hex(8)

    def _seed_resume_jd(self):
        import app as app_module

        with self.client.session_transaction() as s:
            sid = s["sid"]
        # _get_session 才惰性创建会话；直接取时用 setdefault 兜底
        data = app_module._SESSIONS.setdefault(sid, {"data": {}})["data"]
        data["resume_plain"] = "姓名：张三\n教育背景\n某大学 计算机 本科"
        data["jd"] = "岗位：Python 开发实习生\n职责：后端接口开发"
        return app_module._SESSIONS[sid]["data"]

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    @mock.patch("services.interview.decide_followup", return_value={"need": False, "question": ""})
    def test_full_sync_flow(self, _gen, _fup):
        """（decide_followup 返回 need=False → 视为无追问 → 自动进入下一题）"""
        self._new_sid()
        self._seed_resume_jd()

        # 生成题目
        r = self.client.get("/interview/start")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/interview/play", r.headers.get("Location", ""))
        data = self._session_data()
        self.assertIn("interview_state", data)

        # play 页展示第 1 题
        r = self.client.get("/interview/play")
        self.assertEqual(r.status_code, 200)
        html = r.data.decode("utf-8", "replace")
        self.assertIn("讲一个你独立解决的难题", html)
        self.assertIn("第 1 / 2 题", html)

        # 第 1 题作答
        r = self.client.post("/interview/answer", data={"answer": "我做了 A 方案，效果提升 30%"})
        self.assertEqual(r.status_code, 302)
        data = self._session_data()
        self.assertEqual(data["interview_state"]["exchanges"][0]["turns"][-1]["role"], "user")
        self.assertIn("A 方案", data["interview_state"]["exchanges"][0]["turns"][-1]["text"])

        # 无追问 → 自动进入第 2 题（用户不必再点「下一题」）
        data = self._session_data()
        self.assertEqual(data["interview_state"]["idx"], 1)
        self.assertFalse(data["interview_state"]["done"])

        # 第 2 题作答 → 同样无追问 → 末题收尾，直接 done
        self.client.post("/interview/answer", data={"answer": "HTTPS 有证书加密，HTTP 明文"})
        data = self._session_data()
        self.assertTrue(data["interview_state"]["done"])

        # submit → mock 评估 → 报告 + 跳转 report
        with mock.patch(
            "services.interview.evaluate_answers",
            return_value={"overall_score": 85, "summary": "不错", "per_question": []},
        ):
            r = self.client.post("/interview/submit", follow_redirects=True)
        html = r.data.decode("utf-8", "replace")
        self.assertIn("不错", html)

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_answer_triggers_one_followup_then_advance(self, _gen):
        """首次提交正文 → AI 追问（assistant turn + pending），不推进 idx；
        追问回答后若 AI 判断收尾 → 仍停留本题，由「下一题」推进。"""
        self._new_sid()
        self._seed_resume_jd()
        self.client.get("/interview/start")
        data = self._session_data()

        decisions = [
            {"need": True, "question": "重试机制失败时怎么判定？"},
            {"need": False, "question": ""},
            {"need": True, "question": "怎么判断最终成功？"},
            {"need": False, "question": ""},
        ]
        with mock.patch("services.interview.decide_followup", side_effect=decisions) as _fup:
            self.client.post("/interview/answer", data={"answer": "我用了重试机制"})
            # 追问已写入 turns（assistant），且停留在本题不前进
            ex = data["interview_state"]["exchanges"][0]
            self.assertEqual(len(ex["turns"]), 2)
            self.assertEqual(ex["turns"][0]["role"], "user")
            self.assertEqual(ex["turns"][1]["role"], "assistant")
            self.assertEqual(ex["turns"][1]["text"], "重试机制失败时怎么判定？")
            self.assertEqual(ex["followup_prompt"], "重试机制失败时怎么判定？")
            self.assertTrue(ex["pending"])
            self.assertFalse(ex["followup_answered"])
            self.assertEqual(ex["rounds"], 1)
            self.assertEqual(data["interview_state"]["idx"], 0)

            # 提交追问回答 → AI 判断无需再追 → 本题收尾，但停在本题等用户点下一题
            self.client.post("/interview/followup_answer", data={"answer": "失败重试 3 次，有指数退避"})
            ex = data["interview_state"]["exchanges"][0]
            self.assertEqual(len(ex["turns"]), 3)
            self.assertEqual(ex["turns"][2]["role"], "user")
            self.assertEqual(ex["turns"][2]["text"], "失败重试 3 次，有指数退避")
            self.assertTrue(ex["followup_answered"])
            self.assertFalse(ex["pending"])
            # 不再追问 → 自动进入第 2 题
            self.assertEqual(data["interview_state"]["idx"], 1)
            self.assertFalse(data["interview_state"]["done"])

            # 末题（第 2 题）同样可追问 → 收尾后 done
            self.client.post("/interview/answer", data={"answer": "第 2 题回答"})
            ex = data["interview_state"]["exchanges"][1]
            self.assertEqual(ex["turns"][-1]["role"], "assistant")
            self.assertEqual(data["interview_state"]["idx"], 1)  # 有追问时停本题
            self.client.post("/interview/followup_answer", data={"answer": "看返回码"})
            self.assertTrue(data["interview_state"]["done"])
            self.assertEqual(_fup.call_count, 4)

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_followup_fail_falls_back_to_next(self, _gen):
        """判定异常 → 视为无追问 → 标记本题收尾并自动进入下一题，不卡流程。"""
        self._new_sid()
        self._seed_resume_jd()
        self.client.get("/interview/start")
        data = self._session_data()

        from llm import LLMError
        with mock.patch(
            "services.interview.decide_followup",
            side_effect=LLMError("模型超时", kind="error"),
        ):
            r = self.client.post("/interview/answer", data={"answer": "我用了重试机制"})
            self.assertEqual(r.status_code, 302)
            ex = data["interview_state"]["exchanges"][0]
            # 只有 user 一条，没有 assistant 追问；停留本题（idx 未推进），前端仍有「下一题」出口
            self.assertEqual(len(ex["turns"]), 1)
            self.assertEqual(ex["turns"][0]["role"], "user")
            self.assertTrue(ex.get("followup_answered", False))
            self.assertFalse(ex.get("pending"))
            self.assertEqual(ex.get("followup_prompt"), "")
            # 判定失败按"无追问"处理 → 自动进入下一题，流程不卡
            self.assertEqual(data["interview_state"]["idx"], 1)

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_followup_can_continue_for_multiple_rounds(self, _gen):
        """多轮追问：追问回答提交后 AI 仍判断 need=true → 追加下一条追问，继续停在本题。"""
        self._new_sid()
        self._seed_resume_jd()
        self.client.get("/interview/start")
        data = self._session_data()

        decisions = [
            {"need": True, "question": "失败怎么判定？"},
            {"need": True, "question": "几次失败才触发熔断？"},
        ]
        with mock.patch("services.interview.decide_followup", side_effect=decisions) as _fup:
            self.client.post("/interview/answer", data={"answer": "我用了重试机制"})
            self.client.post("/interview/followup_answer", data={"answer": "看返回码和超时"})

        ex = data["interview_state"]["exchanges"][0]
        self.assertEqual(ex["rounds"], 2)
        self.assertEqual(ex["followups"], ["失败怎么判定？", "几次失败才触发熔断？"])
        self.assertTrue(ex["pending"])
        self.assertEqual(ex["followup_prompt"], "几次失败才触发熔断？")
        self.assertEqual(ex["turns"][-1], {"role": "assistant", "text": "几次失败才触发熔断？"})
        self.assertEqual(data["interview_state"]["idx"], 0)
        self.assertEqual(_fup.call_count, 2)

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_answer_skip_marks_dont_know(self, _gen):
        """点「这题先跳过」：interview_answer 收到 skip=1 → 记（这题先跳过）且直接推进到下一题。"""
        self._new_sid()
        self._seed_resume_jd()

        r = self.client.get("/interview/start")
        self.assertEqual(r.status_code, 302)
        data = self._session_data()
        self.assertIn("interview_state", data)

        # 第 1 题点「这题先跳过」→ 记特殊标记 + 直接进下一题
        r = self.client.post("/interview/answer", data={"skip": "1"})
        self.assertEqual(r.status_code, 302)
        data = self._session_data()
        st = data["interview_state"]
        turns = st["exchanges"][0]["turns"]
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["role"], "user")
        self.assertEqual(turns[0]["text"], "（这题先跳过）")
        self.assertEqual(st["idx"], 1)  # skip 本身推进，无需再点「下一题」
        self.assertFalse(st["done"])

        # 末题再 skip → 直接 done（进入生成报告状态）
        r = self.client.post("/interview/answer", data={"skip": "1"})
        self.assertEqual(r.status_code, 302)
        data = self._session_data()
        st = data["interview_state"]
        self.assertEqual(st["exchanges"][1]["turns"][0]["text"], "（这题先跳过）")
        self.assertTrue(st["done"])

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_train_route_appends_turn(self, _gen):
        """报告页深度训练：POST /report/train/<qid> 追加用户+AI 双气泡，写回 session。"""
        self._new_sid()
        self._seed_resume_jd()
        # 造出一份 report（训练依赖报告存在）+ questions
        data = self._session_data()
        data["questions"] = _QUESTIONS
        data["report"] = {"overall_score": 85, "summary": "不错", "per_question": [
            {"id": "q1", "score": 80, "comment": "ok", "strengths": [], "weaknesses": [], "model_answer": ""}
        ]}

        with mock.patch("services.interview.generate_train_reply", return_value="追问：重试几次？怎么判断失败？"):
            r = self.client.post("/report/train/q1", data={"msg": "我用了重试机制"})
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual(r.get_json()["reply"], "追问：重试几次？怎么判断失败？")

        train = data.get("train", {}).get("q1", {}).get("turns", [])
        self.assertEqual(len(train), 2)
        self.assertEqual(train[0]["role"], "user")
        self.assertEqual(train[0]["text"], "我用了重试机制")
        self.assertEqual(train[1]["role"], "assistant")
        self.assertEqual(data["questions"], _QUESTIONS)  # 训练不破坏 questions

    def test_train_rejected_without_report(self):
        """无评估报告时训练应报错（400，不落 session）。"""
        self._new_sid()
        self._seed_resume_jd()
        r = self.client.post("/report/train/q1", data={"msg": "随便答"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("error", r.get_json())

    def test_train_llm_error_returns_json(self):
        """LLM 失败：路由返回 error JSON 而非 500 崩掉，且不写入 turn。"""
        self._new_sid()
        self._seed_resume_jd()
        data = self._session_data()
        data["questions"] = _QUESTIONS
        data["report"] = {"overall_score": 85, "summary": "不错", "per_question": []}

        from llm import LLMError
        with mock.patch(
            "services.interview.generate_train_reply",
            side_effect=LLMError("模型超时", kind="error"),
        ):
            r = self.client.post("/report/train/q1", data={"msg": "我在测试网络"})
            self.assertEqual(r.status_code, 500)
            self.assertIn("error", r.get_json())
        # 失败的 user turn 不应残留（回滚）
        self.assertNotIn("q1", data.get("train", {}))

    def _session_data(self):
        import app as app_module

        with self.client.session_transaction() as s:
            sid = s["sid"]
        return app_module._SESSIONS[sid]["data"]


if __name__ == "__main__":
    unittest.main()
