# -*- coding: utf-8 -*-
"""模型返回值结构收敛专项测试。

覆盖三层：
1. services/schema.py 的每个收敛函数（None / 空串 / 数字字符串 / 浮点 / 列表 / 对象）；
2. 各 service 的「合法 JSON、结构错」用例：必须收敛或抛 LLMError，
   绝不能把 AttributeError/TypeError 漏给路由变成 500；
3. 路由级：mock 模型后请求真实路由，确认返回可读错误页（200 + 提示文案/跳回上一步）。

用法：python -m unittest tests.unit.test_schema_coercion
"""
import os
import secrets
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from llm import LLMError
from services.schema import (
    as_dict,
    as_int,
    as_list,
    as_list_of_dict,
    as_list_of_str,
    as_str,
)

# 边界值统一走这张表，保证每个收敛函数都覆盖同一组输入。
_EDGE_VALUES = [None, "", "85", 85.7, [1, 2], [{"a": 1}], {"k": "v"}]


class TestCoercionHelpers(unittest.TestCase):
    def test_as_str(self):
        cases = [
            (None, ""),
            ("", ""),
            ("85", "85"),
            (85.7, "85.7"),
            ([1, 2], "[1, 2]"),
            ([{"a": 1}], "[{'a': 1}]"),
            ({"k": "v"}, "{'k': 'v'}"),
        ]
        for value, expected in cases:
            self.assertEqual(as_str(value), expected, repr(value))
        self.assertEqual(as_str("  a  "), "a")
        self.assertEqual(as_str(None, default="x"), "x")

    def test_as_int(self):
        cases = [
            (None, 0),
            ("", 0),
            ("85", 85),
            ("85.7", 85),
            (85.7, 85),
            ([1, 2], 0),
            ([{"a": 1}], 0),
            ({"k": "v"}, 0),
            ("not-a-number", 0),
        ]
        for value, expected in cases:
            self.assertEqual(as_int(value), expected, repr(value))
        self.assertEqual(as_int(None, default=7), 7)
        # 越界裁剪
        self.assertEqual(as_int(150, lo=0, hi=100), 100)
        self.assertEqual(as_int(-5, lo=0, hi=100), 0)
        self.assertEqual(as_int("85", lo=90, hi=100), 90)
        # NaN / inf 不能抛异常，退回 default
        self.assertEqual(as_int(float("nan"), default=3), 3)
        self.assertEqual(as_int(float("inf"), default=3), 3)

    def test_as_dict(self):
        for value in _EDGE_VALUES:
            self.assertEqual(as_dict(value), value if isinstance(value, dict) else {}, repr(value))

    def test_as_list(self):
        for value in _EDGE_VALUES:
            self.assertEqual(as_list(value), value if isinstance(value, list) else [], repr(value))

    def test_as_list_of_str(self):
        cases = [
            (None, []),
            ("", []),
            ("85", []),
            (85.7, []),
            ([1, 2], ["1", "2"]),
            ([{"a": 1}], ["{'a': 1}"]),
            ({"k": "v"}, []),
        ]
        for value, expected in cases:
            self.assertEqual(as_list_of_str(value), expected, repr(value))
        self.assertEqual(as_list_of_str([" a ", "", None, 2]), ["a", "2"])

    def test_as_list_of_dict(self):
        cases = [
            (None, []),
            ("", []),
            ("85", []),
            (85.7, []),
            ([1, 2], []),
            ([{"a": 1}], [{"a": 1}]),
            ({"k": "v"}, []),
        ]
        for value, expected in cases:
            self.assertEqual(as_list_of_dict(value), expected, repr(value))
        self.assertEqual(as_list_of_dict([1, {"a": 1}, None, {"b": 2}]), [{"a": 1}, {"b": 2}])


class TestExtractShape(unittest.TestCase):
    def _run(self, raw):
        from services.extract import extract_structured

        with mock.patch("services.extract.chat", return_value=raw):
            return extract_structured("张三 计算机 本科")

    def test_basic_wrong_type_raises_llm_error(self):
        with self.assertRaises(LLMError) as ctx:
            self._run('{"basic": [], "education": ["一段字符串"]}')
        self.assertIn("格式不对", str(ctx.exception))

    def test_top_level_array_raises_llm_error(self):
        with self.assertRaises(LLMError) as ctx:
            self._run("[]")
        self.assertIn("格式不对", str(ctx.exception))

    def test_wrong_list_fields_are_coerced(self):
        data = self._run(
            '{"basic": {"name": "张三"}, "education": ["一段字符串"], '
            '"experience": null, "projects": [{"name": "项目A"}, "bad"], '
            '"skills": ["Python", 3, "", null]}'
        )
        self.assertEqual(data["basic"]["name"], "张三")
        self.assertEqual(data["education"], [])
        self.assertEqual(data["experience"], [])
        self.assertEqual(data["projects"], [{"name": "项目A"}])
        self.assertEqual(data["skills"], ["Python", "3"])

    def test_format_plain_survives_coerced_data(self):
        from services.extract import format_plain

        data = self._run(
            '{"basic": {"name": "张三"}, "education": ["一段字符串"], '
            '"projects": [{"name": "项目A"}], "skills": "Python"}'
        )
        text = format_plain(data)
        self.assertIn("姓名：张三", text)
        self.assertIn("项目A", text)


class TestInterviewQuestionShape(unittest.TestCase):
    """出题改为「题库打底」后，模型返回形态异常不再抛错，而是逐条兜底。"""

    def _skeletons(self):
        from services import question_bank

        return question_bank.select_skeletons("张三 计算机 本科", "Python 后端", n=6)

    def _run(self, raw):
        from services.interview import generate_questions

        with mock.patch("services.question_bank.chat", return_value=raw):
            return generate_questions("张三 计算机 本科", "Python 后端")

    def test_questions_not_a_list_falls_back_to_skeletons(self):
        qs = self._run('{"questions": "not-a-list"}')
        skeletons = self._skeletons()
        self.assertEqual([q["id"] for q in qs], [s["id"] for s in skeletons])
        # 兜底用骨架原文，但题库里有骨架带 {keywords} 占位符——兜底时必须把
        # 它换成真实岗位关键词，否则用户会看到字面量（见 test_placeholder.py）。
        expected = [s["q"].replace("{keywords}", "") for s in skeletons]
        got = [q["q"] for q in qs]
        self.assertEqual(len(got), len(expected))
        for g, e in zip(got, expected):
            self.assertNotIn("{", g, f"兜底题面仍含占位符: {g}")
            self.assertTrue(g.startswith(e[:6]), f"兜底题面应以骨架原文开头: {g}")

    def test_top_level_array_of_bad_items_falls_back(self):
        qs = self._run("[]")
        self.assertEqual(len(qs), 6)

    def test_fewer_than_three_valid_questions_still_returns_full_set(self):
        raw = (
            '{"questions": [{"id": "b1", "q": "有效问题一？"}, "字符串", '
            '{"id": "b2", "q": ""}, {"id": 123, "q": 456}, '
            '{"id": "p1", "q": "有效问题二？"}]}'
        )
        self.assertEqual(len(self._run(raw)), 6)

    def test_bad_items_are_ignored_and_skeleton_ids_are_preserved(self):
        skeletons = self._skeletons()
        good = "请结合你的项目经历，讲讲后端接口开发中一次具体的技术取舍？"
        raw = (
            '{"questions": ['
            f'{{"id": "{skeletons[0]["id"]}", "q": "{good}"}}, '
            '{"id": 123, "q": "坏 id"}, '
            '{"q": "没有 id"}, '
            f'{{"id": "{skeletons[1]["id"]}", "q": ""}}'
            "]}"
        )
        qs = self._run(raw)
        self.assertEqual([q["id"] for q in qs], [s["id"] for s in skeletons])
        self.assertEqual(qs[0]["q"], good)
        self.assertEqual(qs[1]["q"], skeletons[1]["q"])  # 不合格 → 骨架兜底

    def test_empty_bank_raises_readable_error(self):
        from services.interview import generate_questions

        with mock.patch("services.question_bank.load_bank", return_value=[]):
            with self.assertRaises(LLMError) as ctx:
                generate_questions("张三 计算机 本科", "Python 后端")
        self.assertIn("题库", str(ctx.exception))


class TestDiagnosisShape(unittest.TestCase):
    def _run(self, raw):
        from services.diagnosis import diagnose

        with mock.patch("services.diagnosis.chat", return_value=raw), mock.patch(
            "services.diagnosis._kb_pitfalls_block", return_value=""
        ):
            return diagnose("张三 计算机 本科")

    def test_top_level_array_raises_llm_error(self):
        with self.assertRaises(LLMError) as ctx:
            self._run("[]")
        self.assertIn("格式不对", str(ctx.exception))

    def test_top_level_string_raises_llm_error(self):
        with self.assertRaises(LLMError) as ctx:
            self._run('"hello"')
        self.assertIn("格式不对", str(ctx.exception))

    def test_score_and_issues_are_coerced(self):
        raw = (
            '{"score": "88.6", "issues": ['
            '{"category": "成果没有量化", "quote": 123, "issue": null, "advice": ["补数字"]},'
            ' "bad", 7]}'
        )
        data = self._run(raw)
        self.assertEqual(data["score"], 88)
        self.assertEqual(len(data["issues"]), 1)
        issue = data["issues"][0]
        self.assertEqual(issue["category"], "缺量化")
        self.assertEqual(issue["quote"], "123")
        self.assertEqual(issue["issue"], "")
        self.assertEqual(issue["advice"], "['补数字']")

    def test_score_is_clamped(self):
        self.assertEqual(self._run('{"score": 150, "issues": []}')["score"], 100)
        self.assertEqual(self._run('{"score": -3, "issues": []}')["score"], 0)
        self.assertEqual(self._run('{"score": "abc", "issues": []}')["score"], 0)


class TestMatchingShape(unittest.TestCase):
    def _run(self, raw):
        from services.matching import match_jd

        with mock.patch("services.matching.chat", return_value=raw), mock.patch(
            "services.matching._kb_jd_block", return_value=""
        ):
            return match_jd("张三 计算机 本科", "Python 后端")

    def test_top_level_array_raises_llm_error(self):
        with self.assertRaises(LLMError) as ctx:
            self._run("[]")
        self.assertIn("格式不对", str(ctx.exception))

    def test_keywords_and_score_are_coerced(self):
        raw = (
            '{"score": "120.9", "matched_keywords": "Python", '
            '"missing_keywords": [1, "", "Go", null], "improvements": "x"}'
        )
        data = self._run(raw)
        self.assertEqual(data["score"], 100)
        self.assertEqual(data["matched_keywords"], [])
        self.assertEqual(data["missing_keywords"], ["1", "Go"])
        self.assertEqual(data["improvements"], [])


class TestEvaluateShape(unittest.TestCase):
    QUESTIONS = [
        {"id": "q1", "q": "问题一？"},
        {"id": "q2", "q": "问题二？"},
        {"id": "q3", "q": "问题三？"},
    ]
    ANSWERS = [
        {"question": "问题一？", "answer": "答一"},
        {"question": "问题二？", "answer": "答二"},
        {"question": "问题三？", "answer": "答三"},
    ]

    def _run(self, raw):
        from services.interview import evaluate_answers

        with mock.patch("services.interview.chat", return_value=raw):
            return evaluate_answers(self.QUESTIONS, self.ANSWERS)

    def test_top_level_array_raises_llm_error(self):
        with self.assertRaises(LLMError) as ctx:
            self._run("[]")
        self.assertIn("格式不对", str(ctx.exception))

    def test_per_question_wrong_type_becomes_zero_score_rows(self):
        data = self._run('{"per_question": "bad"}')
        self.assertEqual(len(data["per_question"]), 3)
        self.assertEqual([p["id"] for p in data["per_question"]], ["q1", "q2", "q3"])
        self.assertEqual([p["score"] for p in data["per_question"]], [0, 0, 0])

    def test_scores_coerced_and_length_aligned(self):
        raw = (
            '{"per_question": ['
            '{"id": "q1", "score": "88.6", "comment": 1, '
            '"strengths": ["a", ""], "weaknesses": "x"},'
            '{"id": "q2", "score": -20}, "bad"]}'
        )
        data = self._run(raw)
        per = data["per_question"]
        self.assertEqual(len(per), 3)  # 多截断/少补齐后与 3 道题对齐
        self.assertEqual([p["score"] for p in per], [88, 0, 0])
        self.assertEqual(per[0]["strengths"], ["a"])
        self.assertEqual(per[0]["weaknesses"], [])
        self.assertEqual(per[2]["id"], "q3")
        self.assertEqual(per[2]["comment"], "（这题这次没作答）")

    def test_extra_per_question_entries_are_truncated(self):
        raw = (
            '{"per_question": ['
            '{"id": "q1", "score": 80}, {"id": "q2", "score": 70}, '
            '{"id": "q3", "score": 60}, {"id": "q4", "score": 50}]}'
        )
        data = self._run(raw)
        self.assertEqual(len(data["per_question"]), 3)
        self.assertEqual([p["id"] for p in data["per_question"]], ["q1", "q2", "q3"])


class TestRouteShapeErrors(unittest.TestCase):
    """路由级：坏结构必须变成 200 的可读错误页，绝不 500。"""

    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    def _seed(self, **values):
        with self.client.session_transaction() as s:
            sid = secrets.token_hex(8)
            s["sid"] = sid
        import app as app_module

        data = app_module._SESSIONS.setdefault(sid, app_module._new_session())["data"]
        data.update(values)
        return data

    def _html(self, resp):
        return resp.data.decode("utf-8", "replace")

    def test_extract_route_shows_readable_error(self):
        self._seed(resume_raw="张三 计算机 本科")
        with mock.patch(
            "services.extract.chat",
            return_value='{"basic": [], "education": ["一段字符串"]}',
        ):
            r = self.client.get("/resume/extract", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("格式不对", self._html(r))

    def test_diagnosis_route_shows_readable_error(self):
        self._seed(resume_plain="张三 计算机 本科")
        with mock.patch("services.diagnosis.chat", return_value="[]"), mock.patch(
            "services.diagnosis._kb_pitfalls_block", return_value=""
        ):
            r = self.client.get("/resume/diagnosis", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("格式不对", self._html(r))

    def test_match_route_shows_readable_error(self):
        self._seed(resume_plain="张三 计算机 本科")
        with mock.patch("services.matching.chat", return_value="[]"), mock.patch(
            "services.matching._kb_jd_block", return_value=""
        ):
            r = self.client.post(
                "/jd/match",
                data={"jd": "岗位：Python 后端开发"},
                follow_redirects=True,
            )
        self.assertEqual(r.status_code, 200)
        self.assertIn("格式不对", self._html(r))

    def test_interview_start_route_shows_readable_error(self):
        self._seed(resume_plain="张三 计算机 本科", jd="岗位：Python 后端开发")
        # 出题失败（题库不可用等）仍走 LLMError → 可读提示，不能 500。
        with mock.patch(
            "services.question_bank.generate",
            side_effect=LLMError("AI 返回的内容格式不对，请重试一次", kind="error"),
        ):
            r = self.client.get("/interview/start", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("格式不对", self._html(r))

    def test_evaluate_route_shows_readable_error(self):
        questions = [
            {"id": "q1", "q": "问题一？"},
            {"id": "q2", "q": "问题二？"},
            {"id": "q3", "q": "问题三？"},
        ]
        state = {
            "idx": 2,
            "done": True,
            "exchanges": [
                {"qid": "q1", "turns": [{"role": "user", "text": "我做了 A 方案"}]},
                {"qid": "q2", "turns": []},
                {"qid": "q3", "turns": []},
            ],
        }
        self._seed(questions=questions, interview_state=state)
        # 评估失败后路由跳 interview_start；把它也 mock 掉，避免二次调模型。
        with mock.patch("services.interview.chat", return_value="[]"), mock.patch(
            "services.interview.generate_questions", return_value=questions
        ):
            r = self.client.post("/interview/submit", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("格式不对", self._html(r))


if __name__ == "__main__":
    unittest.main()
