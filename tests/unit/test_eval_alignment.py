# -*- coding: utf-8 -*-
"""评估报告「按 id 对齐」的回归测试。

背景：per_question 曾经按位置和题目配对。模型只要打乱顺序，分数就会挂到别的题上
——报告页看不出来，但结论全错。改成按 id 对齐后，还要覆盖模型编造 id / 完全不带 id
这两种情况（第一版实现就在"编造 id"上翻过车：假 id 被当成未对齐项填进了真实题目）。
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.interview as iv  # noqa: E402

QUESTIONS = [
    {"id": "q1", "q": "题一", "category": "行为面"},
    {"id": "q2", "q": "题二", "category": "专业面"},
    {"id": "q3", "q": "题三", "category": "压力面"},
]
ANSWERS = [{"id": q["id"], "turns": [{"role": "user", "text": "答"}]} for q in QUESTIONS]


def _run(per_question: list[dict]) -> list[dict]:
    payload = {"overall_score": 60, "summary": "x", "per_question": per_question}
    with mock.patch.object(iv, "chat", return_value=json.dumps(payload, ensure_ascii=False)):
        return iv.evaluate_answers(QUESTIONS, ANSWERS)["per_question"]


class EvalAlignmentTest(unittest.TestCase):
    def test_scrambled_order_is_realigned_by_id(self):
        per = _run([
            {"id": "q2", "score": 72, "comment": "二的"},
            {"id": "q1", "score": 31, "comment": "一的"},
        ])
        self.assertEqual([p["score"] for p in per], [31, 72, 0])
        self.assertEqual(per[0]["comment"], "一的")
        self.assertEqual(per[2]["comment"], "（这题这次没作答）")

    def test_unknown_id_is_dropped_not_attached_to_a_question(self):
        """模型编造的 id 不能占用真实题目的位置（否则 99 分会挂到没作答的题上）。"""
        per = _run([
            {"id": "q9", "score": 99, "comment": "不存在的题"},
            {"id": "q1", "score": 31, "comment": "一的"},
        ])
        self.assertEqual([p["score"] for p in per], [31, 0, 0])
        self.assertNotIn("不存在的题", [p.get("comment") for p in per])

    def test_missing_ids_fall_back_to_position(self):
        per = _run([
            {"score": 11, "comment": "a"},
            {"score": 22, "comment": "b"},
        ])
        self.assertEqual([p["score"] for p in per], [11, 22, 0])

    def test_duplicate_id_keeps_first(self):
        per = _run([
            {"id": "q1", "score": 31},
            {"id": "q1", "score": 99},
        ])
        self.assertEqual([p["score"] for p in per], [31, 0, 0])

    def test_length_always_matches_question_count(self):
        """多给、少给、乱给，长度都必须等于题目数——报告页与图表都按它取数。"""
        for payload in (
            [{"id": "q1", "score": 1}] * 7,
            [],
            [{"id": "q2", "score": 5}, {"id": "q1", "score": 6}, {"id": "q3", "score": 7}],
        ):
            per = _run(payload)
            self.assertEqual(len(per), len(QUESTIONS))
            for p in per:
                self.assertIn("score", p)
                self.assertIsInstance(p["score"], int)


if __name__ == "__main__":
    unittest.main()
