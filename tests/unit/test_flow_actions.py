# -*- coding: utf-8 -*-
"""同步/异步合并（2027-01-01 审核 P2-5）：动作实现收到 services/flow_actions.py。

锁住：
- 两条路径（web/*.py 与 routes_analyze._run_*）都调同一个 flow_actions.* 函数；
- questions 保留「回来继续答」的状态、换新题才重置；
- match 的守卫（空 JD / 超长 / 改 JD 作废下游）与缓存口径；
- evaluate 的空答案守卫；build 的作废与来源标记。
"""
import time
import unittest
from pathlib import Path
from unittest import mock

from llm import LLMError
from services import cache_util, flow_actions

ROOT = Path(__file__).resolve().parents[2]


def _bypass_cache(calc_result=None, hit=False):
    """让 cache_util.cached 直接执行计算、不读不写缓存（隔离每个用例）。"""

    def fake_cached(sid, action, inputs, calculate):
        return (calc_result if calc_result is not None else calculate()), hit

    return mock.patch("services.flow_actions.cache_util.cached", side_effect=fake_cached)


class QuestionsTest(unittest.TestCase):
    def setUp(self):
        cache_util._CACHE.clear()

    def tearDown(self):
        cache_util._CACHE.clear()

    def _data(self, questions, state=True, **extra):
        data = {"resume_plain": "简历正文", "jd": "运营实习生", "questions": questions}
        if state:
            data["interview_state"] = {"idx": 1, "exchanges": [{"qid": "q1", "turns": [{"role": "user", "text": "答"}]}]}
        data.update(extra)
        return data

    def test_same_questions_keep_in_progress_state(self):
        qs = [{"id": "q1", "q": "旧题"}]
        data = self._data(qs)
        old_state = data["interview_state"]
        with mock.patch("services.interview.generate_questions", return_value=list(qs)), _bypass_cache():
            flow_actions.questions(data, "sid-q1")
        self.assertIs(data["interview_state"], old_state, "同题重用把答题状态清掉了（回来继续答变重新开始）")

    def test_new_questions_reset_state(self):
        qs = [{"id": "q1", "q": "旧题"}]
        data = self._data(qs, answers=[{"id": "q1"}], report={"overall_score": 60}, train={"q1": {}})
        new_qs = [{"id": "q1", "q": "新题"}]
        with mock.patch("services.interview.generate_questions", return_value=list(new_qs)), _bypass_cache():
            flow_actions.questions(data, "sid-q2")
        self.assertEqual([q["q"] for q in data["questions"]], ["新题"])
        self.assertNotIn("report", data)
        self.assertNotIn("answers", data)
        self.assertNotIn("train", data)
        self.assertEqual(data["interview_state"]["exchanges"][0]["qid"], "q1")

    def test_missing_resume_or_jd(self):
        with self.assertRaises(LLMError):
            flow_actions.questions({"jd": "x"}, "s")
        with self.assertRaises(LLMError):
            flow_actions.questions({"resume_plain": "x"}, "s")


class MatchTest(unittest.TestCase):
    def test_empty_and_too_long_jd(self):
        data = {"resume_plain": "简历"}
        with self.assertRaises(LLMError):
            flow_actions.match(data, "s", "  ")
        with self.assertRaises(LLMError) as ctx:
            flow_actions.match(data, "s", "长" * 100000)
        self.assertIn("JD 文本过长", str(ctx.exception))

    def test_jd_change_invalidates_downstream(self):
        data = {
            "resume_plain": "简历",
            "jd": "旧 JD",
            "match": {"score": 1},
            "questions": [{"id": "q1"}],
            "report": {"overall_score": 1},
            "job_reco": {"directions": []},
        }
        with mock.patch("services.matching.match_jd", return_value={"score": 88}), _bypass_cache({"score": 88}):
            result, _hit = flow_actions.match(data, "sid-m1", "新 JD 内容")
        self.assertEqual(data["jd"], "新 JD 内容")
        self.assertEqual(data["match"], {"score": 88})
        self.assertNotIn("questions", data)
        self.assertNotIn("report", data)
        self.assertIn("job_reco", data, "推荐只依赖简历，换 JD 不该清掉")

    def test_same_jd_keeps_downstream(self):
        data = {"resume_plain": "简历", "jd": "同一个 JD", "report": {"overall_score": 60}}
        with mock.patch("services.matching.match_jd", return_value={"score": 70}), _bypass_cache({"score": 70}):
            flow_actions.match(data, "sid-m2", "同一个 JD")
        self.assertIn("report", data, "同一个 JD 重跑不应把报告清掉")


class EvaluateTest(unittest.TestCase):
    def test_no_answers_raises(self):
        data = {"questions": [{"id": "q1", "q": "题"}], "interview_state": {"exchanges": []}}
        with self.assertRaises(LLMError) as ctx:
            flow_actions.evaluate(data, "s", {})
        self.assertIn("还没有任何作答内容", str(ctx.exception))

    def test_evaluate_sets_report_and_clears_train(self):
        data = {"questions": [{"id": "q1", "q": "题"}], "interview_state": {"exchanges": []}, "train": {"q1": {}}}
        answers = [{"id": "q1", "turns": [{"role": "user", "text": "我做了 A，提升 30%"}]}]
        report = {"overall_score": 77, "per_question": [{"id": "q1", "score": 77}]}
        with mock.patch("services.interview.collect_answers", return_value=answers), \
                mock.patch("services.interview.evaluate_answers", return_value=report):
            out = flow_actions.evaluate(data, "s", {})
        self.assertEqual(out["overall_score"], 77)
        self.assertEqual(data["report"]["overall_score"], 77)
        self.assertNotIn("train", data)


class BuildTest(unittest.TestCase):
    def test_empty_form_raises(self):
        with self.assertRaises(LLMError):
            flow_actions.build({}, "s", {})

    def test_build_writes_resume_and_invalidates(self):
        data = {"diagnosis": {"score": 50}, "resume_plain": "旧简历"}
        form = {"basic": "张三 本科", "skills": "Python"}
        with mock.patch("services.build_resume.build_resume", return_value="新简历正文"):
            text = flow_actions.build(data, "sid-b", form)
        self.assertEqual(text, "新简历正文")
        self.assertEqual(data["resume_plain"], "新简历正文")
        self.assertEqual(data["resume_origin"], "build")
        self.assertNotIn("diagnosis", data)


class SharedByBothPathsTest(unittest.TestCase):
    def test_sync_and_async_call_the_same_core(self):
        pairs = {
            "web/flow.py": ("flow_actions.match", "flow_actions.diagnose"),
            "web/interview.py": ("flow_actions.questions", "flow_actions.evaluate"),
            "web/resume.py": ("flow_actions.extract", "flow_actions.optimize", "flow_actions.build",
                              "flow_actions.apply_resume_edit"),
            "routes_analyze.py": ("flow_actions.match", "flow_actions.diagnose", "flow_actions.questions",
                                  "flow_actions.evaluate", "flow_actions.optimize", "flow_actions.extract",
                                  "flow_actions.build", "flow_actions.apply_resume_edit"),
        }
        for name, needles in pairs.items():
            src = (ROOT / name).read_text(encoding="utf-8")
            for needle in needles:
                self.assertIn(needle, src, f"{name} 没走共用的 {needle}")

    def test_async_runners_no_longer_reimplement_cache(self):
        src = (ROOT / "routes_analyze.py").read_text(encoding="utf-8")
        # 旧的两份 cached(...) 调用（diagnose / match / questions）都没了
        self.assertNotIn('cache_util.cached(sid, "match"', src)
        self.assertNotIn('cache_util.cached(sid, "questions"', src)
        self.assertNotIn('cache_util.cached(sid, "diagnose"', src)


if __name__ == "__main__":
    unittest.main()
