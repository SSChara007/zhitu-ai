# -*- coding: utf-8 -*-
"""评估报告失败重试：第一次拿到坏输出时应自动再试一次，而不是把错误抛给用户。

背景：整条 e2e 里偶发（约 1/4 轮次）评估返回无法解析的输出，用户看到的是
"解析失败，请重试"——等于白跑一遍面试。评估路径现在自己重试一次，并抬高预算。
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.interview as iv  # noqa: E402
from llm import LLMError  # noqa: E402

QUESTIONS = [{"id": "q1", "q": "题一"}, {"id": "q2", "q": "题二"}]
ANSWERS = [{"id": q["id"], "turns": [{"role": "user", "text": "答"}]} for q in QUESTIONS]

GOOD = '{"overall_score": 60, "summary": "ok", "per_question": [{"id":"q1","score":50},{"id":"q2","score":70}]}'


class EvalRetryTest(unittest.TestCase):
    def test_retries_once_after_unparseable_output(self):
        with mock.patch.object(iv, "chat", side_effect=["这不是 JSON", GOOD]) as chat:
            rep = iv.evaluate_answers(QUESTIONS, ANSWERS)
        self.assertEqual(chat.call_count, 2, "第一次解析失败应再试一次")
        self.assertEqual([p["score"] for p in rep["per_question"]], [50, 70])

    def test_retry_raises_budget(self):
        """第二次尝试的 max_tokens 必须更大——截断是这份提示词最常见的死因。"""
        budgets = []

        def fake_chat(*_a, **kw):
            budgets.append(kw.get("max_tokens"))
            return "坏" if len(budgets) == 1 else GOOD

        with mock.patch.object(iv, "chat", side_effect=fake_chat):
            iv.evaluate_answers(QUESTIONS, ANSWERS)
        self.assertEqual(len(budgets), 2)
        self.assertGreater(budgets[1], budgets[0])

    def test_gives_up_after_two_attempts(self):
        with mock.patch.object(iv, "chat", return_value="还是坏") as chat:
            with self.assertRaises(LLMError):
                iv.evaluate_answers(QUESTIONS, ANSWERS)
        self.assertEqual(chat.call_count, 2, "最多重试一次，不能无限循环")

    def test_success_first_time_makes_one_call(self):
        with mock.patch.object(iv, "chat", return_value=GOOD) as chat:
            iv.evaluate_answers(QUESTIONS, ANSWERS)
        self.assertEqual(chat.call_count, 1, "正常情况不应多打一次模型")


if __name__ == "__main__":
    unittest.main()
