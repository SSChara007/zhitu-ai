# -*- coding: utf-8 -*-
"""训练场（services/trainer.py + web/trainer.py）单测。

覆盖单题循环的三态（首答 / 待答追问 / 已收尾）、轮数上限、
示范懒加载，以及训练场与模拟面试的状态隔离。

用法：python tests/unit/test_trainer.py
"""
import copy
import os
import secrets
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services import trainer
from services.interview import init_state
from services.trainer import FOLLOWUP_LIMIT

_INTERVIEW_QUESTION = {
    "id": "q1",
    "category": "行为面",
    "q": "讲一个你独立解决的难题。",
    "focus": "问题解决",
    "followup": "",
}


class TrainServiceTest(unittest.TestCase):
    """纯逻辑层：不经过 Flask。"""

    def test_pick_question_by_category_has_all_fields(self):
        q = trainer.pick_question("行为面")
        self.assertEqual(q["category"], "行为面")
        for key in ("id", "q", "category", "focus", "followup"):
            self.assertIn(key, q)
            self.assertIsInstance(q[key], str)
        self.assertTrue(q["q"])

    def test_unknown_category_falls_back_to_whole_bank(self):
        q = trainer.pick_question("不存在的方向")
        self.assertTrue(q["q"])
        self.assertIn(q["category"], trainer.CATEGORIES)

    def test_begin_writes_trainer_not_train(self):
        data = {}
        q = trainer.begin(data, "专业面")
        self.assertIn("trainer", data)
        self.assertNotIn("train", data)   # 报告页深度训练专用键，不能串
        state = data["trainer"]
        self.assertEqual(state["q"]["id"], q["id"])
        self.assertEqual(state["turns"], [])
        self.assertEqual(state["rounds"], 0)
        self.assertIs(state["pending"], False)
        self.assertIs(state["done"], False)

    def test_submit_skip_does_not_call_model(self):
        data = {}
        trainer.begin(data, "压力面")
        with mock.patch("services.interview.decide_followup") as decide:
            pending = trainer.submit(data, "", skip=True)
        self.assertFalse(pending)
        self.assertEqual(decide.call_count, 0)
        self.assertIs(data["trainer"]["done"], True)


class TrainWebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.module = app_module
        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as sess:
            sess["sid"] = secrets.token_hex(8)

    def _data(self):
        """取当前测试客户端对应的会话 dict（不存在则建一条空会话）。"""
        with self.client.session_transaction() as sess:
            sid = sess.get("sid")
        rec = self.module._SESSIONS.get(sid)
        if rec is None:
            rec = {"_created_at": time.time(), "data": {}}
            self.module._SESSIONS[sid] = rec
        return rec["data"]

    def _start(self, category=None):
        payload = {"category": category} if category else {}
        return self.client.post("/train/start", data=payload)

    def _submit(self, text="我的回答", **kwargs):
        return self.client.post("/train/answer", data={"answer": text}, **kwargs)

    # 1. 训练场首页
    def test_home_has_three_directions_and_random(self):
        r = self.client.get("/train")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("行为面", html)
        self.assertIn("专业面", html)
        self.assertIn("压力面", html)
        self.assertIn("随机来一题", html)

    def test_home_cta_is_reachable_without_prerequisites(self):
        """首页「直接练一道面试题」是活链接：点进训练场，不会被弹回去补简历/JD。"""
        r = self.client.get("/")
        html = r.get_data(as_text=True)
        self.assertIn("直接练一道面试题", html)
        self.assertIn('href="/train"', html)

    # 2. 随机开题
    def test_start_without_category_redirects_and_isolates_interview_state(self):
        r = self._start()
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers.get("Location", "").endswith("/train/q"))

        data = self._data()
        self.assertIn("trainer", data)
        self.assertTrue(data["trainer"]["q"]["q"])
        self.assertNotIn("interview_state", data)

    # 3. 首答后追问
    def test_first_answer_with_followup_shows_round_one(self):
        self._start("行为面")
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "能说说具体的数据结果吗？"},
        ):
            r = self._submit("我主导了项目，效果提升 30%")
        self.assertEqual(r.status_code, 302)

        state = self._data()["trainer"]
        self.assertEqual(state["rounds"], 1)
        self.assertIs(state["pending"], True)
        self.assertIs(state["done"], False)

        page = self.client.get("/train/q").get_data(as_text=True)
        self.assertIn(f"第 1/{FOLLOWUP_LIMIT} 轮追问", page)
        self.assertIn("能说说具体的数据结果吗？", page)

    # 4. 五轮上限后收尾
    def test_submissions_stop_after_five_followup_rounds(self):
        self._start("专业面")
        decisions = [
            {"need": True, "question": f"第 {i} 轮追问？"} for i in range(1, 6)
        ]
        with mock.patch("services.interview.decide_followup", side_effect=decisions) as decide:
            # 首答 + 4 次追问回答 → 问出第 5 轮追问
            for i in range(5):
                self._submit(f"第 {i + 1} 次回答")
            state = self._data()["trainer"]
            self.assertEqual(state["rounds"], FOLLOWUP_LIMIT)
            self.assertIs(state["pending"], True)
            self.assertEqual(decide.call_count, FOLLOWUP_LIMIT)

            # 答完第 5 轮追问：已达上限，不再调模型，直接收尾
            self._submit("对第 5 轮追问的补充")
        state = self._data()["trainer"]
        self.assertEqual(decide.call_count, FOLLOWUP_LIMIT)
        self.assertIs(state["pending"], False)
        self.assertIs(state["done"], True)
        self.assertEqual(state["rounds"], FOLLOWUP_LIMIT)

    # 5. 跳过即收尾
    def test_skip_finishes_and_stays_on_question(self):
        self._start()
        r = self.client.post("/train/skip")
        self.assertEqual(r.status_code, 302)

        state = self._data()["trainer"]
        self.assertIs(state["done"], True)
        self.assertIs(state["pending"], False)
        html = self.client.get("/train/q").get_data(as_text=True)
        self.assertIn("这题练完了", html)
        self.assertIn("看示范回答", html)
        self.assertIn("换一题", html)

    # 6. 同题重来
    def test_again_clears_turns_but_keeps_question(self):
        self._start("压力面")
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "再具体一点？"},
        ):
            self._submit("第一次回答")
        state = self._data()["trainer"]
        question = copy.deepcopy(state["q"])
        self.assertTrue(state["turns"])

        r = self.client.post("/train/again")
        self.assertEqual(r.status_code, 302)

        state = self._data()["trainer"]
        self.assertEqual(state["turns"], [])
        self.assertEqual(state["followups"], [])
        self.assertEqual(state["rounds"], 0)
        self.assertIs(state["pending"], False)
        self.assertIs(state["done"], False)
        self.assertEqual(state["q"], question)
        self.assertEqual(state["model_answer"], "")

    # 7. 换一道
    def test_new_picks_a_different_question_in_same_category(self):
        self._start("专业面")
        old = dict(self._data()["trainer"]["q"])

        r = self.client.post("/train/new")
        self.assertEqual(r.status_code, 302)

        new = self._data()["trainer"]["q"]
        self.assertEqual(new["category"], old["category"])
        self.assertTrue(new["id"] != old["id"] or new["q"] != old["q"])

    # 8. 示范懒加载
    def test_model_answer_is_generated_once_then_cached(self):
        self._start()
        with mock.patch(
            "services.interview.generate_model_answer",
            return_value="示范：先说结论，再讲情境、行动和结果。",
        ) as gen:
            r = self.client.post("/train/model")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["answer"], "示范：先说结论，再讲情境、行动和结果。")
            self.assertEqual(gen.call_count, 1)

            r2 = self.client.post("/train/model")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.get_json()["answer"], "示范：先说结论，再讲情境、行动和结果。")
            self.assertEqual(gen.call_count, 1)  # 命中缓存，不再调模型

    # 9. 与面试流程互不干扰（双向）
    def test_trainer_and_interview_state_do_not_cross(self):
        data = self._data()
        data["questions"] = [_INTERVIEW_QUESTION]
        data["interview_state"] = init_state([_INTERVIEW_QUESTION])
        interview_snapshot = copy.deepcopy(data["interview_state"])

        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": False, "question": ""},
        ):
            self._start()
            self._submit("训练场的回答")

        # 训练场提交只改自己那份
        self.assertEqual(data["interview_state"], interview_snapshot)
        self.assertIn("trainer", data)
        self.assertTrue(data["trainer"]["turns"])

        trainer_snapshot = copy.deepcopy(data["trainer"])
        # 面试流程提交（skip 不调模型）也只改 interview_state
        self.client.post("/interview/answer", data={"skip": "1"})
        self.assertEqual(data["trainer"], trainer_snapshot)
        self.assertEqual(
            data["interview_state"]["exchanges"][0]["turns"][-1]["text"],
            "（这题先跳过）",
        )

    # 10. 追问判定异常不 500
    def test_decide_followup_llm_error_finishes_quietly(self):
        self._start()
        from llm import LLMError

        with mock.patch(
            "services.interview.decide_followup",
            side_effect=LLMError("模型超时", kind="timeout"),
        ):
            r = self._submit("我做了 A 方案")
        self.assertEqual(r.status_code, 302)

        state = self._data()["trainer"]
        self.assertIs(state["pending"], False)
        self.assertIs(state["done"], True)
        self.assertEqual(self.client.get("/train/q").status_code, 200)


if __name__ == "__main__":
    unittest.main()
