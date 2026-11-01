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
    @mock.patch("services.interview.generate_followup", return_value="")
    def test_full_sync_flow(self, _gen, _fup):
        """（generate_followup 返回空 → 视为无追问 → 直接下一题，保持原流程断言不变）"""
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

        # play 页应出现回答气泡
        r = self.client.get("/interview/play")
        self.assertIn("A 方案", r.data.decode("utf-8", "replace"))

        # 第 1 题答毕 → 下一题
        r = self.client.post("/interview/next")
        self.assertEqual(r.status_code, 302)
        data = self._session_data()
        self.assertEqual(data["interview_state"]["idx"], 1)
        self.assertFalse(data["interview_state"]["done"])

        # 第 2 题作答 → 再 next → done
        self.client.post("/interview/answer", data={"answer": "HTTPS 有证书加密，HTTP 明文"})
        r = self.client.post("/interview/next")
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
        """首次提交正文 → 触发 AI 追问（assistant turn + followup_prompt），不推进 idx；
        提交追问回答 → 追加 user turn + followup_answered=True → 推进下一题。"""
        self._new_sid()
        self._seed_resume_jd()
        self.client.get("/interview/start")
        data = self._session_data()

        with mock.patch(
            "services.interview.generate_followup",
            return_value="追问：重试机制失败时怎么判定？",
        ) as _fup:
            r = self.client.post("/interview/answer", data={"answer": "我用了重试机制"})
            self.assertEqual(r.status_code, 302)
            # 追问已写入 turns（assistant），且停留在本题不前进
            ex = data["interview_state"]["exchanges"][0]
            self.assertEqual(len(ex["turns"]), 2)
            self.assertEqual(ex["turns"][0]["role"], "user")
            self.assertEqual(ex["turns"][1]["role"], "assistant")
            self.assertEqual(ex["turns"][1]["text"], "追问：重试机制失败时怎么判定？")
            self.assertEqual(ex["followup_prompt"], "追问：重试机制失败时怎么判定？")
            self.assertFalse(ex["followup_answered"])
            self.assertEqual(data["interview_state"]["idx"], 0)

        # 提交追问回答 → 追加 user turn → 推进到第 2 题
        r = self.client.post("/interview/followup_answer", data={"answer": "失败重试 3 次，有指数退避"})
        self.assertEqual(r.status_code, 302)
        ex = data["interview_state"]["exchanges"][0]
        self.assertEqual(len(ex["turns"]), 3)
        self.assertEqual(ex["turns"][2]["role"], "user")
        self.assertEqual(ex["turns"][2]["text"], "失败重试 3 次，有指数退避")
        self.assertTrue(ex["followup_answered"])
        self.assertEqual(data["interview_state"]["idx"], 1)
        self.assertFalse(data["interview_state"]["done"])

        # 末题（第 2 题）同样可追问 → 提交后 done
        with mock.patch("services.interview.generate_followup", return_value="追问2：怎么判断最终成功？") as _fup2:
            r = self.client.post("/interview/answer", data={"answer": "第 2 题回答"})  # idx 已在第 2 题（下标 1）
            ex = data["interview_state"]["exchanges"][1]
            self.assertEqual(ex["turns"][-1]["role"], "assistant")
            self.assertEqual(data["interview_state"]["idx"], 1)  # 追问未推进
        r = self.client.post("/interview/followup_answer", data={"answer": "看返回码"})
        self.assertTrue(data["interview_state"]["done"])

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_followup_fail_falls_back_to_next(self, _gen):
        """LLM 追问失败（抛 LLMError）→ 视为无追问 → 标记本题收尾并停留本题，不卡流程。"""
        self._new_sid()
        self._seed_resume_jd()
        self.client.get("/interview/start")
        data = self._session_data()

        from llm import LLMError
        with mock.patch(
            "services.interview.generate_followup",
            side_effect=LLMError("模型超时", kind="error"),
        ):
            r = self.client.post("/interview/answer", data={"answer": "我用了重试机制"})
            self.assertEqual(r.status_code, 302)
            ex = data["interview_state"]["exchanges"][0]
            # 只有 user 一条，没有 assistant 追问；停留本题（idx 未推进），前端仍有「下一题」出口
            self.assertEqual(len(ex["turns"]), 1)
            self.assertEqual(ex["turns"][0]["role"], "user")
            self.assertTrue(ex.get("followup_answered", False))
            self.assertNotIn("followup_prompt", ex)
            self.assertEqual(data["interview_state"]["idx"], 0)

    @mock.patch("services.interview.generate_questions", return_value=_QUESTIONS)
    def test_followup_never_reattempted(self, _gen):
        """防死循环：每道题至多追问 1 次。追问未收尾前，重复提交同题正文不会二次触发。

        验证：首次正文触发 1 次追问；已有 followup_prompt 的题重复提交时仅记录作答、
        追加零个 assistant 追问，且 generate_followup 只被调用 1 次。
        """
        self._new_sid()
        self._seed_resume_jd()
        self.client.get("/interview/start")
        data = self._session_data()

        calls = {"n": 0}

        def fake_followup(q, text):
            calls["n"] += 1
            return "追问：失败怎么判定？"

        ex = data["interview_state"]["exchanges"][0]
        # 构造：该题已经被追问过（followup_prompt 已写、未收尾）——模拟追问后异常重复提交
        ex["turns"] = [
            {"role": "user", "text": "第一次回答"},
            {"role": "assistant", "text": "追问：失败怎么判定？"},
        ]
        ex["followup_prompt"] = "追问：失败怎么判定？"
        ex["followup_answered"] = False

        with mock.patch("services.interview.generate_followup", side_effect=fake_followup) as _fup:
            # 重复提交正文 → 已有 followup_prompt → 不应再触发追问（calls 仍为 0）
            r = self.client.post("/interview/answer", data={"answer": "再次回答"})
            self.assertEqual(calls["n"], 0)
            # 只追加了一条 user turn，不追加第二个 assistant 追问
            self.assertEqual(len([t for t in ex["turns"] if t["role"] == "assistant"]), 1)
            self.assertEqual(ex["turns"][-1]["role"], "user")
            # 停留本题（idx 未推进），前端仍有「下一题」出口
            self.assertEqual(data["interview_state"]["idx"], 0)

        # 仍是未收尾状态（followup_answered 仍 False），无残留重复追问
        self.assertFalse(ex["followup_answered"])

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
