# -*- coding: utf-8 -*-
"""评估答案收集统一函数 collect_answers 专项测试。

覆盖三种输入形态：
- 多轮对话优先（state.exchanges 非空 → material_for_eval 的 turns 输入）
- 旧单轮表单兜底（form.answer_{qid}）
- 空 state 且空表单 → 空 answer

用法：python tests/unit/test_evaluate_answers.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.interview import collect_answers


class TestCollectAnswers(unittest.TestCase):
    def test_prefers_multiturn_turns(self):
        questions = [{"id": "q1", "q": "自我介绍？"}]
        state = {"exchanges": [{"qid": "q1", "turns": [{"role": "user", "text": "我是张三"}]}]}
        answers = collect_answers(questions, state, form={})
        self.assertEqual(answers[0]["turns"][0]["text"], "我是张三")
        self.assertNotIn("answer", answers[0])

    def test_falls_back_to_legacy_form(self):
        questions = [{"id": "q1", "q": "自我介绍？"}]
        answers = collect_answers(questions, {}, form={"answer_q1": " 我是李四 "})
        self.assertEqual(answers[0]["answer"], "我是李四")

    def test_empty_state_and_form_yields_empty(self):
        questions = [{"id": "q1", "q": "自我介绍？"}]
        answers = collect_answers(questions, {}, form={})
        self.assertEqual(answers[0]["answer"], "")

    def test_multiturn_with_assistant_followup_passthrough(self):
        """含 assistant 追问的 turn 应原样透传给评估（防空防御据此判定有作答）。"""
        questions = [{"id": "q1", "q": "自我介绍？"}, {"id": "q2", "q": "讲一个难题？"}]
        state = {
            "exchanges": [
                {"qid": "q1", "turns": [{"role": "user", "text": "我做了 A"}, {"role": "assistant", "text": "追问：效果如何？"}]},
                {"qid": "q2", "turns": []},
            ]
        }
        answers = collect_answers(questions, state, form={})
        # 有追问的题：保留 turns（含 assistant），不含 answer 兜底
        self.assertIn("turns", answers[0])
        self.assertNotIn("answer", answers[0])
        self.assertEqual(answers[0]["turns"][-1]["role"], "assistant")
        # 未作答的题：空 answer 兜底
        self.assertEqual(answers[1]["answer"], "")
        # 防空防御：任一 answering 判定为“有作答”（assistant 追问也算对话内容）
        self.assertTrue(any((a.get("turns") or (a.get("answer") or "").strip()) for a in answers))


if __name__ == "__main__":
    unittest.main()
