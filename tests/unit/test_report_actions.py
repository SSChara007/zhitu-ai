# -*- coding: utf-8 -*-
"""报告首屏「三个动作」的规则推导与路由渲染测试。

这一步刻意不调模型：动作完全由已有报告确定性推出。这里锁住四类契约：
- 优先级顺序（最低分题 → 共性短板 → 提升方向/逻辑漏洞 → 兜底）；
- 兜底永不缺席（空报告也恰好 3 条）；
- 文案长度上限（title ≤20、detail ≤60）与重复调用完全一致；
- /interview/submit 真实渲染出的 HTML 里恰好三张动作卡。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app as app_module  # noqa: E402
from services.report_actions import derive  # noqa: E402

_QUESTIONS = [
    {"id": f"q{i}", "q": f"第 {i} 题", "category": "行为面"} for i in range(1, 7)
]


def _report(per_question, **extra):
    report = {"overall_score": 65, "summary": "整体不错。", "per_question": per_question}
    report.update(extra)
    return report


class TestDeriveActions(unittest.TestCase):
    def test_lowest_question_points_to_its_card(self):
        per = [{"id": f"q{i}", "score": 72} for i in range(1, 7)]
        per[2]["score"] = 20
        actions = derive(_report(per), _QUESTIONS)

        self.assertEqual(actions[0]["anchor"], "#qa-2")
        self.assertIn("第 3 题", actions[0]["title"])
        self.assertIn("20", actions[0]["detail"])

    def test_common_weakness_is_second_action(self):
        per = [
            {"id": "q1", "score": 75, "weaknesses": ["缺少量化数据"]},
            {"id": "q2", "score": 78, "weaknesses": ["回答结构松散", "缺少量化数据"]},
            {"id": "q3", "score": 80, "weaknesses": ["缺少量化数据"]},
            {"id": "q4", "score": 82, "weaknesses": ["回答结构松散"]},
        ]
        actions = derive(_report(per), _QUESTIONS[:4])

        self.assertEqual(len(actions), 3)
        # 没有低分题 → 共性短板就是第一张牌（不再被兜底挤到第二位）
        self.assertEqual(actions[0]["anchor"], "#qa-0")
        self.assertIn("缺少量化数据", actions[0]["title"])
        self.assertIn("3 道题", actions[0]["detail"])

    def test_improvement_plan_is_used_when_no_low_score_or_weakness(self):
        per = [{"id": "q1", "score": 80}, {"id": "q2", "score": 85}]
        report = _report(per, improvement_plan=["先把项目经历改成 STAR 结构", "补充量化结果"])
        actions = derive(report, _QUESTIONS[:2])

        self.assertEqual(len(actions), 3)
        # 没有前两类问题时，提升方向排第一；兜底只在后面补位
        self.assertIn("STAR", actions[0]["title"])
        self.assertEqual(actions[0]["anchor"], "#advice")

    def test_logic_issues_used_when_no_plan(self):
        per = [{"id": "q1", "score": 80}]
        report = _report(per, logic_issues=["你说提升很多但没给数字", "时间线对不上"])
        actions = derive(report, _QUESTIONS[:1])

        self.assertEqual(actions[0]["title"], "核对逻辑漏洞")
        self.assertIn("2 处", actions[0]["detail"])
        self.assertEqual(actions[0]["anchor"], "#analysis")

    def test_empty_report_still_returns_three_fallbacks(self):
        actions = derive({"per_question": []}, [])

        self.assertEqual(len(actions), 3)
        for action in actions:
            self.assertTrue(action["title"])
            self.assertTrue(action["detail"])
            self.assertTrue(action["anchor"])
        # 报告几乎为空：先引导做简历诊断
        self.assertEqual(actions[0]["anchor"], "/resume")
        self.assertIn("简历诊断", actions[0]["title"])

    def test_derive_is_deterministic(self):
        per = [
            {"id": "q1", "score": 55, "weaknesses": ["缺少量化数据"]},
            {"id": "q2", "score": 58, "weaknesses": ["缺少量化数据"]},
        ]
        report = _report(
            per,
            improvement_plan=["先练 STAR"],
            logic_issues=["结论没有论据"],
        )
        first = derive(report, _QUESTIONS[:2])
        second = derive(report, _QUESTIONS[:2])
        self.assertEqual(first, second)
        self.assertEqual(len(first), 3)

    def test_action_copy_obeys_length_limits(self):
        cases = [
            _report([]),
            _report([{"id": "q1", "score": 20, "weaknesses": ["这是一个特别特别特别特别特别特别长的短板描述用来测试截断"]}]),
            _report(
                [{"id": "q1", "score": 80}],
                improvement_plan=["这是一条非常非常非常非常非常非常非常非常非常长的提升方向文案"],
            ),
            _report([{"id": "q1", "score": 80}], logic_issues=["一处"]),
        ]
        for report in cases:
            for action in derive(report, _QUESTIONS):
                self.assertLessEqual(len(action["title"]), 20, action)
                self.assertLessEqual(len(action["detail"]), 60, action)


class TestReportActionsRoute(unittest.TestCase):
    """路由级：/interview/submit（mock 评估）必须把三张动作卡渲染出来。"""

    def setUp(self):
        self.app = app_module.app
        self.app.config["TESTING"] = True
        app_module._SESSIONS.clear()
        self.sid = "test-report-actions"
        self.client = self.app.test_client()

    def tearDown(self):
        app_module._SESSIONS.clear()

    def _seed(self):
        questions = _QUESTIONS[:3]
        state = {
            "idx": 2,
            "done": True,
            "exchanges": [
                {"qid": "q1", "turns": [{"role": "user", "text": "我做了订单系统"}]},
                {"qid": "q2", "turns": [{"role": "user", "text": "我用了缓存"}]},
                {"qid": "q3", "turns": [{"role": "user", "text": "我先对齐目标"}]},
            ],
        }
        with self.client.session_transaction() as sess:
            sess["sid"] = self.sid
        app_module._SESSIONS[self.sid] = app_module._new_session()
        app_module._SESSIONS[self.sid]["data"].update(
            {
                "questions": questions,
                "interview_state": state,
                "resume_plain": "张三 计算机 本科",
                "jd": "岗位：后端开发实习生",
            }
        )

    def test_submit_renders_exactly_three_action_cards(self):
        self._seed()
        report = _report(
            [
                {"id": "q1", "score": 75, "weaknesses": ["缺少量化数据"]},
                {"id": "q2", "score": 20, "weaknesses": ["缺少量化数据"]},
                {"id": "q3", "score": 80, "weaknesses": []},
            ],
            improvement_plan=["先练 STAR 结构"],
        )
        with mock.patch("services.interview.evaluate_answers", return_value=report), \
             mock.patch("web.interview.safe_append_trail"):
            resp = self.client.post("/interview/submit")

        self.assertEqual(resp.status_code, 200)
        html = resp.data.decode("utf-8", "replace")
        self.assertIn("report-actions", html)
        self.assertEqual(html.count('class="report-action"'), 3)
        # 折叠区与锚点都在，点击动作卡能定位到对应题
        self.assertIn('id="qa-1"', html)
        self.assertIn('id="analysis"', html)
        self.assertIn('id="advice"', html)

    def test_backtrack_page_also_renders_action_cards(self):
        """/interview 回溯同一份报告时也要走同一套动作推导。"""
        self._seed()
        app_module._SESSIONS[self.sid]["data"]["report"] = _report(
            [
                {"id": "q1", "score": 75},
                {"id": "q2", "score": 20},
                {"id": "q3", "score": 80},
            ],
            improvement_plan=["先练 STAR 结构"],
        )
        resp = self.client.get("/interview")

        self.assertEqual(resp.status_code, 200)
        html = resp.data.decode("utf-8", "replace")
        self.assertEqual(html.count('class="report-action"'), 3)


if __name__ == "__main__":
    unittest.main()
