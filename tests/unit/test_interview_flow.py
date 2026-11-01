# -*- coding: utf-8 -*-
"""面试状态机（services/interview_flow.py）单测：不经过 Flask，直接喂 dict。

这正是搬家的价值：以前这些迁移规则只能起一个 test_client 才能验证，现在
一步作答 / 一轮追问 / 越界夹取都能单独测，失败时也更容易定位。

用法：python tests/unit/test_interview_flow.py
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.interview import init_state
from services.interview_flow import (
    advance,
    current_index,
    ensure_exchange,
    set_mode,
    skip_followup,
    submit_answer,
    submit_followup,
)

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "讲一个你独立解决的难题。", "focus": "问题解决", "followup": ""},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础", "followup": ""},
    {"id": "q3", "category": "压力面", "q": "上线前发现严重 bug 怎么办？", "focus": "优先级", "followup": ""},
]


def _state(n=3):
    return init_state(_QUESTIONS[:n])


def _data(mode=None):
    data = {"questions": list(_QUESTIONS)}
    if mode:
        data["followup_mode"] = mode
    return data


def _ex(state, index=0):
    return state["exchanges"][index]


class SubmitAnswerTest(unittest.TestCase):
    def test_first_answer_with_followup_stays_on_question(self):
        data, state = _data(), _state()
        question = "你说的提升 30% 是怎么算出来的？"
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": question},
        ):
            stayed = submit_answer(data, state, "我做了 A 方案，效果提升 30%", False)

        ex = _ex(state)
        self.assertTrue(stayed)
        self.assertEqual(ex["rounds"], 1)
        self.assertIs(ex["pending"], True)
        self.assertEqual(ex["followup_prompt"], question)
        self.assertEqual(ex["followups"], [question])
        self.assertEqual(ex["turns"][-1], {"role": "assistant", "text": question})
        self.assertEqual(state["idx"], 0)  # 停在本题等追问回答

    def test_first_answer_without_followup_advances(self):
        data, state = _data(), _state()
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": False, "question": ""},
        ):
            stayed = submit_answer(data, state, "我做了 A 方案，效果提升 30%", False)

        ex = _ex(state)
        self.assertFalse(stayed)
        self.assertIs(ex["pending"], False)
        self.assertEqual(ex["rounds"], 0)
        self.assertEqual(state["idx"], 1)  # 不再追问就自动进入下一题


class FollowupLimitTest(unittest.TestCase):
    def _always_need(self, calls):
        def decide(_q, _turns, _asked, _remaining):
            calls.append(_remaining)
            return {"need": True, "question": f"第 {len(calls)} 轮追问？"}

        return decide

    def test_deep_mode_stops_at_five_rounds(self):
        data, state = _data(), _state()
        calls = []
        with mock.patch("services.interview.decide_followup", side_effect=self._always_need(calls)):
            self.assertTrue(submit_answer(data, state, "第一次回答", False))
            # 第 2~5 轮都还能追问
            for _ in range(4):
                self.assertTrue(submit_followup(data, state, "继续补充", False))
            self.assertEqual(_ex(state)["rounds"], 5)
            # 上限已到：不请模型、直接收尾并推进
            self.assertFalse(submit_followup(data, state, "再补充一次", False))

        ex = _ex(state)
        self.assertEqual(ex["rounds"], 5)
        self.assertIs(ex["pending"], False)
        self.assertEqual(len(ex["followups"]), 5)
        self.assertEqual(len(calls), 5)  # 首答 1 次 + 追问 4 次；第 6 次提交不再判定
        self.assertEqual(state["idx"], 1)

    def test_fast_mode_stops_after_one_round(self):
        data, state = _data(mode="fast"), _state()
        calls = []
        with mock.patch("services.interview.decide_followup", side_effect=self._always_need(calls)):
            self.assertTrue(submit_answer(data, state, "第一次回答", False))
            self.assertEqual(_ex(state)["rounds"], 1)
            self.assertIs(_ex(state)["pending"], True)

            self.assertFalse(submit_followup(data, state, "补充回答", False))

        self.assertEqual(_ex(state)["rounds"], 1)
        self.assertIs(_ex(state)["pending"], False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["idx"], 1)


class SkipTest(unittest.TestCase):
    def test_skip_followup_finishes_and_advances(self):
        data, state = _data(), _state()
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "再具体一点？"},
        ):
            submit_answer(data, state, "第一次回答", False)
        self.assertTrue(_ex(state)["pending"])

        skip_followup(state)

        ex = _ex(state)
        self.assertIs(ex["pending"], False)
        self.assertIs(ex["followup_answered"], True)
        self.assertEqual(ex["followup_prompt"], "")
        self.assertEqual(ex["turns"][-1]["text"], "（结束追问，进入下一题）")
        self.assertEqual(state["idx"], 1)

    def test_skip_followup_on_last_question_marks_done(self):
        data, state = _data(), _state(n=1)
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "再具体一点？"},
        ):
            submit_answer(data, state, "第一次回答", False)

        skip_followup(state)

        self.assertIs(state["done"], True)
        self.assertEqual(state["idx"], 0)

    def test_skip_first_answer_does_not_call_model(self):
        data, state = _data(), _state()
        with mock.patch("services.interview.decide_followup") as decide:
            submit_answer(data, state, "", True)
        self.assertEqual(decide.call_count, 0)
        self.assertEqual(_ex(state)["turns"], [{"role": "user", "text": "（这题先跳过）"}])
        self.assertEqual(state["idx"], 1)


class ModeTest(unittest.TestCase):
    def test_set_mode_accepts_only_fast_and_deep(self):
        data = {"followup_mode": "fast"}
        self.assertEqual(set_mode(data, "deep"), "deep")
        self.assertEqual(data["followup_mode"], "deep")

        # 非法值不改变原值，返回当前生效模式
        self.assertEqual(set_mode(data, "turbo"), "deep")
        self.assertEqual(data["followup_mode"], "deep")

        self.assertEqual(set_mode(data, "fast"), "fast")
        self.assertEqual(data["followup_mode"], "fast")

    def test_invalid_mode_without_current_defaults_to_deep(self):
        data = {}
        self.assertEqual(set_mode(data, "turbo"), "deep")
        self.assertNotIn("followup_mode", data)  # 与原路由一致：非法值不写会话


class EnsureExchangeTest(unittest.TestCase):
    def test_legacy_pending_prompt_derives_pending_and_rounds(self):
        ex = {"followup_prompt": "旧版单轮追问？", "followup_answered": False}
        out = ensure_exchange(ex)

        self.assertIs(out, ex)
        self.assertEqual(out["turns"], [])
        self.assertEqual(out["followups"], ["旧版单轮追问？"])
        self.assertEqual(out["rounds"], 1)
        self.assertIs(out["pending"], True)
        self.assertIs(out["followup_answered"], False)

    def test_legacy_answered_prompt_is_not_pending(self):
        ex = {"followup_prompt": "旧版单轮追问？", "followup_answered": True}
        ensure_exchange(ex)

        self.assertIs(ex["pending"], False)
        self.assertEqual(ex["rounds"], 1)  # 问过就算 1 轮，是否待答由 pending 表达

    def test_empty_legacy_exchange_gets_defaults(self):
        ex = {}
        ensure_exchange(ex)

        self.assertEqual(ex["turns"], [])
        self.assertEqual(ex["followups"], [])
        self.assertEqual(ex["rounds"], 0)
        self.assertIs(ex["pending"], False)
        self.assertIs(ex["followup_answered"], True)


class CurrentIndexTest(unittest.TestCase):
    def test_clamps_above_length(self):
        state = _state()
        state["idx"] = 99
        self.assertEqual(current_index(state), 2)

    def test_clamps_negative_to_zero(self):
        state = _state()
        state["idx"] = -5
        self.assertEqual(current_index(state), 0)

    def test_missing_or_empty_state(self):
        self.assertEqual(current_index({}), 0)
        self.assertEqual(current_index({"idx": None}), 0)
        self.assertEqual(current_index(_state()), 0)

    def test_advance_from_last_question_marks_done(self):
        state = _state(n=1)
        advance(state, current_index(state))
        self.assertIs(state["done"], True)
        self.assertEqual(state["idx"], 0)


if __name__ == "__main__":
    unittest.main()
