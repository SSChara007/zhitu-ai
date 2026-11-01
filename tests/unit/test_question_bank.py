# -*- coding: utf-8 -*-
"""题库出题（services/question_bank.py）单元测试。

覆盖出题链路的每一环：
- load_bank：读真实题库、坏文件、坏条目逐条过滤
- select_skeletons：关键词命中优先、结果稳定、题型均衡、题库不足时重复
- validate：短/长/照抄骨架/空话题/重复
- generate：正常改写、补生成、补生成仍失败兜底、模型整次失败兜底
- 回归：services.interview.generate_questions 仍返回 5-8 道结构完整的题

隔离：全部 mock services.question_bank.chat，不打真实 API。

用法：python tests/unit/test_question_bank.py
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from llm import LLMError
from services import question_bank

RESUME = (
    "张三，北京大学计算机本科。校园二手交易平台后端负责人，"
    "使用 Flask + MySQL 编写接口，做过数据库表设计与索引优化。"
)
JD = "后端开发实习生：熟悉 Python、MySQL，负责接口开发与索引优化，需要良好的团队协作能力。"


def _skeletons(n=6):
    return question_bank.select_skeletons(RESUME, JD, n=n)


def _json_questions(pairs):
    return json.dumps(
        {"questions": [{"id": qid, "q": q} for qid, q in pairs]},
        ensure_ascii=False,
    )


class LoadBankTest(unittest.TestCase):
    def test_real_bank_has_twelve_complete_questions(self):
        bank = question_bank.load_bank()
        self.assertEqual(len(bank), 12)
        for item in bank:
            for key in ("id", "category", "tags", "q", "focus", "followup"):
                self.assertIn(key, item)
            self.assertIsInstance(item["tags"], list)
            self.assertIn(item["category"], question_bank.CATEGORIES)

    def test_corrupt_file_returns_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "broken.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{ this is not json ")
            with mock.patch.object(question_bank, "_bank_path", return_value=path):
                self.assertEqual(question_bank.load_bank(), [])

    def test_bad_entries_are_filtered_one_by_one(self):
        data = {
            "questions": [
                {"id": "ok", "category": "行为面", "tags": ["项目"], "q": "请讲讲你的项目？"},
                {"id": "", "category": "行为面", "q": "没有 id"},
                {"id": "noq", "category": "行为面", "q": "   "},
                {"id": "nocat", "q": "没有题型"},
                "字符串条目",
                {"id": "tags", "category": "专业面", "tags": "不是列表", "q": "标签坏了还能用？"},
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bank.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            with mock.patch.object(question_bank, "_bank_path", return_value=path):
                bank = question_bank.load_bank()
        self.assertEqual([item["id"] for item in bank], ["ok", "tags"])
        self.assertEqual(bank[1]["tags"], [])


class SelectSkeletonsTest(unittest.TestCase):
    def test_tag_hit_ranks_the_matching_skeleton_first(self):
        skeletons = question_bank.select_skeletons(
            "张三 计算机 本科",
            "我们提供有竞争力的薪资，也想了解你的目标与期望",
            n=6,
        )
        self.assertEqual(skeletons[0]["id"], "s2")

    def test_same_input_gives_same_order(self):
        first = [s["id"] for s in question_bank.select_skeletons(RESUME, JD, n=6)]
        second = [s["id"] for s in question_bank.select_skeletons(RESUME, JD, n=6)]
        self.assertEqual(first, second)
        self.assertEqual(len(first), 6)
        self.assertEqual(len(set(first)), 6)

    def test_all_three_categories_are_covered(self):
        for n in (3, 6):
            skeletons = _skeletons(n)
            self.assertEqual({s["category"] for s in skeletons}, set(question_bank.CATEGORIES))
        counts = {c: sum(1 for s in _skeletons(6) if s["category"] == c) for c in question_bank.CATEGORIES}
        self.assertEqual(set(counts.values()), {2})

    def test_bank_shortage_repeats_skeletons_to_reach_n(self):
        skeletons = question_bank.select_skeletons(RESUME, JD, n=15)
        self.assertEqual(len(skeletons), 15)
        self.assertGreater(len({s["id"] for s in skeletons}), 0)


class ValidateTest(unittest.TestCase):
    def setUp(self):
        self.skeleton = next(s for s in question_bank.load_bank() if s["id"] == "b1")

    def test_too_short(self):
        ok, reason = question_bank.validate("讲讲项目？", self.skeleton, [])
        self.assertFalse(ok)
        self.assertIn("短", reason)

    def test_too_long(self):
        ok, reason = question_bank.validate("请" + "很" * 90 + "？", self.skeleton, [])
        self.assertFalse(ok)
        self.assertIn("长", reason)

    def test_same_as_skeleton_is_rejected(self):
        ok, reason = question_bank.validate(self.skeleton["q"], self.skeleton, [])
        self.assertFalse(ok)
        self.assertIn("个性化", reason)

    def test_blacklist_generic_question(self):
        ok, reason = question_bank.validate("请简单介绍一下你自己", self.skeleton, [])
        self.assertFalse(ok)
        self.assertTrue(reason)

    def test_duplicate_of_seen_question(self):
        text = "请讲讲你在校园二手交易平台项目中如何解决数据库慢查询问题？"
        ok, reason = question_bank.validate(text, self.skeleton, [text])
        self.assertFalse(ok)
        self.assertIn("重复", reason)

    def test_valid_personalized_question_passes(self):
        text = "请结合你在校园二手交易平台的后端经历，讲讲那次索引优化的取舍？"
        ok, reason = question_bank.validate(text, self.skeleton, [])
        self.assertTrue(ok)
        self.assertEqual(reason, "")


GOOD_QUESTIONS = [
    "请结合校园二手平台的某次后端故障，说明你当时如何定位并修复？",
    "你提到负责数据库表设计，能不能讲一个索引取舍的具体例子？",
    "团队协作中你与前端联调遇到分歧时，最后是怎么解决的？",
    "这次实习里你做的接口，哪个设计事后觉得可以更好，为什么？",
    "如果上线前发现关键接口性能不达标，你会先做什么取舍？",
    "你为什么选择后端方向而不是其他技术方向，做过哪些准备？",
]


class GenerateTest(unittest.TestCase):
    def test_good_rewrites_keep_skeleton_shape(self):
        skeletons = _skeletons(6)
        raw = _json_questions(
            [(s["id"], GOOD_QUESTIONS[i]) for i, s in enumerate(skeletons)]
        )
        with mock.patch.object(question_bank, "chat", return_value=raw):
            questions = question_bank.generate(RESUME, JD, n=6)

        self.assertEqual(len(questions), len(skeletons))
        self.assertEqual([q["id"] for q in questions], [s["id"] for s in skeletons])
        for question in questions:
            self.assertTrue(question["id"])
            self.assertTrue(question["category"])
            self.assertTrue(question["focus"])
            self.assertTrue(question["followup"])
            self.assertIn(question["q"], GOOD_QUESTIONS)

    def test_bad_rewrite_retries_then_falls_back_to_skeleton(self):
        skeletons = _skeletons(6)
        # 两次都原样照抄骨架：第一次不合格 → 补生成 → 仍不合格 → 骨架兜底
        bad = _json_questions([(s["id"], s["q"]) for s in skeletons])
        with mock.patch.object(question_bank, "chat", side_effect=[bad, bad]) as chat:
            questions = question_bank.generate(RESUME, JD, n=6)

        self.assertEqual(chat.call_count, 2)
        self.assertEqual([q["q"] for q in questions], [s["q"] for s in skeletons])

    def test_retry_can_rescue_a_bad_rewrite(self):
        skeletons = _skeletons(6)
        first = _json_questions([(s["id"], s["q"]) for s in skeletons])
        second = _json_questions(
            [(s["id"], GOOD_QUESTIONS[i]) for i, s in enumerate(skeletons)]
        )
        with mock.patch.object(question_bank, "chat", side_effect=[first, second]):
            questions = question_bank.generate(RESUME, JD, n=6)
        self.assertEqual([q["q"] for q in questions], GOOD_QUESTIONS)

    def test_model_failure_falls_back_to_all_skeletons(self):
        skeletons = _skeletons(6)
        with mock.patch.object(
            question_bank, "chat", side_effect=LLMError("模型超时", kind="timeout")
        ) as chat:
            questions = question_bank.generate(RESUME, JD, n=6)

        # 整次调用失败不再补生成：直接全量兜底。
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(len(questions), len(skeletons))
        self.assertEqual([q["q"] for q in questions], [s["q"] for s in skeletons])

    def test_unparseable_response_falls_back_without_crashing(self):
        skeletons = _skeletons(6)
        with mock.patch.object(question_bank, "chat", return_value="不是 JSON"):
            questions = question_bank.generate(RESUME, JD, n=6)
        self.assertEqual(len(questions), len(skeletons))
        self.assertEqual([q["q"] for q in questions], [s["q"] for s in skeletons])


class RegressionTest(unittest.TestCase):
    def test_generate_questions_still_returns_five_to_eight_questions(self):
        from services.interview import generate_questions

        skeletons = _skeletons(6)
        raw = _json_questions(
            [(s["id"], GOOD_QUESTIONS[i]) for i, s in enumerate(skeletons)]
        )
        with mock.patch("services.question_bank.chat", return_value=raw):
            questions = generate_questions(RESUME, JD)

        self.assertGreaterEqual(len(questions), 5)
        self.assertLessEqual(len(questions), 8)
        for question in questions:
            for key in ("id", "q", "category", "focus", "followup"):
                self.assertIn(key, question)
                self.assertIsInstance(question[key], str)
            self.assertTrue(question["q"])


if __name__ == "__main__":
    unittest.main()
