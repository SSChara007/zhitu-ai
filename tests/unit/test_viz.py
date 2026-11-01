# -*- coding: utf-8 -*-
"""结果页 SVG 可视化专项测试（不调模型、不依赖 Flask）。

覆盖：
- score_strip：逐题分数文本、平均/最高/最低、平均分虚线
- health_card：条宽 = 该类条数 / 总问题数
- followup_timeline：有追问 / 无追问两套文案
- 转义：题干/关键词/追问里的 HTML 不能原样进 SVG
- 空数据：返回空串且不抛异常
- normalize_category：提示词 5 类 + 未知值
"""
import os
import sys
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.diagnosis as diagnosis_module
from services.diagnosis import normalize_category
from services.viz import followup_timeline, health_card, norm_category, score_strip

_QUESTIONS = [
    {"id": "q1", "q": "请介绍一下你最有成就感的项目，以及你在其中的具体贡献。"},
    {"id": "q2", "q": "讲一个你与团队意见不一致的经历，你最后怎么处理的？"},
    {"id": "q3", "q": "如果上线前发现一个影响转化的严重 bug，你会怎么排优先级？"},
]

_REPORT = {
    "overall_score": 62,
    "per_question": [
        {"id": "q1", "score": 80},
        {"id": "q2", "score": 45},
        {"id": "q3", "score": 60},
    ],
}


def _parse(svg):
    """能解析成 XML，说明没有未转义的标签把结构破坏掉。"""
    return ElementTree.fromstring(svg)


class TestScoreStrip(unittest.TestCase):
    def test_renders_each_score_and_summary(self):
        svg = score_strip(_REPORT, _QUESTIONS)
        root = _parse(svg)
        self.assertEqual(root.tag.endswith("svg"), True)
        self.assertIn('viewBox="0 0 1120 ', svg)
        self.assertIn('width="100%"', svg)
        self.assertIn('preserveAspectRatio="xMidYMid meet"', svg)

        # 三道题的分数各自出现在 SVG 文本里
        for score in (80, 45, 60):
            self.assertIn(f">{score}</text>", svg)
        # 平均 61.67 → 61.7；最高 q1 / 最低 q2
        self.assertIn("平均 61.7 分", svg)
        self.assertIn("最高第 1 题（80）", svg)
        self.assertIn("最低第 2 题（45）", svg)
        # 平均分虚线
        self.assertIn('stroke-dasharray="3 4"', svg)
        self.assertIn("低于 50 分的题", svg)

    def test_question_stem_truncated(self):
        svg = score_strip(_REPORT, _QUESTIONS)
        self.assertIn("请介绍一下你最有成就感的项目，以及你在其中的…", svg)

    def test_score_colors_follow_thresholds(self):
        svg = score_strip(_REPORT, _QUESTIONS)
        # 80 → 绿；45 → 红；60 → 琥珀
        self.assertIn("#34d399", svg)
        self.assertIn("#f87171", svg)
        self.assertIn("#fbbf24", svg)


class TestHealthCard(unittest.TestCase):
    def _data(self):
        diagnosis = {
            "score": 68,
            "issues": [
                {"category": "缺少数据量化", "issue": "a"},
                {"category": "成果没有结果", "issue": "b"},
                {"category": "岗位关键词不足", "issue": "c"},
                {"category": "排版混乱", "issue": "d"},
                {"category": "表达空泛", "issue": "e"},
            ],
        }
        match = {
            "score": 72,
            "matched_keywords": ["Python", "SQL"],
            "missing_keywords": ["数据可视化", "A/B 测试", "跨团队协作"],
        }
        return diagnosis, match

    def test_bar_width_is_share_of_total(self):
        diagnosis, match = self._data()
        svg = health_card(diagnosis, match)
        _parse(svg)

        self.assertIn("问题分布 · 诊断 68 分 · 共 5 条", svg)
        root = ElementTree.fromstring(svg)
        bars = [el for el in root.iter() if el.get("class") == "hc-bar"]
        self.assertEqual(len(bars), 4)  # 5 条里 4 个类别有数据（缺量化/关键词/排版/表达）

        # 固定顺序：缺量化第一条；5 条里 2 条缺量化 → 300px 轨道的 40%
        qty_width = float(bars[0].get("width"))
        self.assertAlmostEqual(qty_width / 300.0, 0.4, places=3)

    def test_right_column_and_footnote(self):
        diagnosis, match = self._data()
        svg = health_card(diagnosis, match)
        self.assertIn("岗位要求 · 匹配 72 分", svg)
        self.assertIn("已命中 2 项", svg)
        self.assertIn("还缺 3 项", svg)
        self.assertIn("数据可视化", svg)
        self.assertIn("还缺 3 项", svg)
        self.assertIn("口径：左边按诊断结果的问题类别计数", svg)

    def test_more_than_nine_missing_keywords(self):
        diagnosis, match = self._data()
        match["missing_keywords"] = [f"关键词{i}" for i in range(12)]
        svg = health_card(diagnosis, match)
        self.assertIn("…另有 3 项，见匹配页完整表", svg)


class TestFollowupTimeline(unittest.TestCase):
    def _exchanges(self):
        return [
            {
                "qid": "q1",
                "q": "请介绍一下你最有成就感的项目，以及你在其中的具体贡献。",
                "category": "行为面",
                "turns": [{"role": "user", "text": "我负责了一个项目。"}],
                "followup_prompt": "你说的「负责」具体包含哪些动作？",
            },
            {
                "qid": "q2",
                "q": "讲一个你与团队意见不一致的经历，你最后怎么处理的？",
                "category": "行为面",
                "turns": [{"role": "user", "text": "我今天不想回答这个问题。"}],
                "followup_prompt": "",
            },
        ]

    def test_followup_and_no_followup_copy(self):
        svg = followup_timeline(self._exchanges())
        _parse(svg)
        self.assertIn('viewBox="0 0 1120 ', svg)
        self.assertIn("面试追问记录", svg)
        self.assertIn("2 道题里有 1 道触发了 AI 追问", svg)
        self.assertIn("追问最多的是「行为面」（1 道）", svg)
        self.assertIn("「你说的「负责」具体包含哪些动作？」", svg)
        self.assertIn("—— 面试官针对你这句话追问", svg)
        self.assertIn("未追问", svg)
        self.assertIn("—— 这题的回答没有可深挖的具体点", svg)
        self.assertIn("快速模式每题最多追问 1 轮", svg)
        for label in ("问", "答", "追问×1", "补答"):
            self.assertIn(f">{label}</text>", svg)

    def test_timeline_nodes_use_cyan_for_followup(self):
        svg = followup_timeline(self._exchanges())
        self.assertIn('fill="#22d3ee"', svg)
        self.assertIn('fill="rgba(255,255,255,.18)"', svg)


class TestEscaping(unittest.TestCase):
    def test_score_strip_escapes_question(self):
        questions = [{"id": "q1", "q": "<script>alert(1)</script> 项目经历"}]
        report = {"per_question": [{"id": "q1", "score": 80}]}
        svg = score_strip(report, questions)
        _parse(svg)
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)

    def test_health_card_escapes_keyword(self):
        diagnosis = {"score": 60, "issues": [{"category": "缺量化"}]}
        match = {
            "score": 50,
            "matched_keywords": [],
            "missing_keywords": ["<img src=x onerror=alert(1)>"],
        }
        svg = health_card(diagnosis, match)
        _parse(svg)
        self.assertNotIn("<img", svg)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", svg)

    def test_followup_timeline_escapes_followup(self):
        exchanges = [
            {
                "q": "题目",
                "category": "专业面",
                "followup_prompt": "<script>alert(1)</script>",
            }
        ]
        svg = followup_timeline(exchanges)
        _parse(svg)
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", svg)


class TestEmptyData(unittest.TestCase):
    def test_empty_inputs_return_empty_string(self):
        self.assertEqual(score_strip({}, []), "")
        self.assertEqual(score_strip({}, [{"id": "q1", "q": "题目"}]), "")
        self.assertEqual(health_card({}, {}), "")
        self.assertEqual(health_card({"issues": [{"category": "缺量化"}]}, {}), "")
        self.assertEqual(health_card({}, {"score": 70}), "")
        self.assertEqual(followup_timeline([]), "")
        self.assertEqual(followup_timeline(None), "")

    def test_malformed_inputs_do_not_raise(self):
        self.assertEqual(score_strip(None, None), "")
        self.assertEqual(health_card(None, None), "")
        self.assertEqual(followup_timeline([None, "x", 1]), "")


class TestNormalizeCategory(unittest.TestCase):
    def test_every_keyword_maps_to_expected_category(self):
        cases = {
            "缺量化": ("量化", "数字", "成果", "结果"),
            "关键词": ("关键词", "匹配", "岗位"),
            "排版": ("排版", "结构", "格式", "顺序", "逻辑"),
            "表达": ("表达", "空泛", "空话", "模糊", "口头", "措辞"),
        }
        for expected, keywords in cases.items():
            for kw in keywords:
                self.assertEqual(normalize_category(f"问题：{kw}"), expected, kw)

    def test_model_variants(self):
        self.assertEqual(normalize_category("表达空泛"), "表达")
        self.assertEqual(normalize_category("技能模糊"), "表达")
        self.assertEqual(normalize_category("自我评价空话"), "表达")
        self.assertEqual(normalize_category("缺少岗位匹配"), "关键词")

    def test_unknown_and_empty(self):
        for raw in ("其他", "", None, "乱七八糟", "   "):
            self.assertEqual(normalize_category(raw), "其他")

    def test_viz_uses_the_same_function(self):
        self.assertIs(norm_category, normalize_category)

    def test_diagnose_normalizes_before_return(self):
        payload = {
            "issues": [
                {"category": "表达空泛"},
                {"category": "成果没有结果"},
                {"category": "奇怪的类别"},
            ]
        }
        with patch.object(diagnosis_module, "_kb_pitfalls_block", return_value=""), \
                patch.object(diagnosis_module, "chat", return_value="{}"), \
                patch.object(diagnosis_module, "extract_json", return_value=payload):
            data = diagnosis_module.diagnose("简历正文")
        self.assertEqual(
            [issue["category"] for issue in data["issues"]],
            ["表达", "缺量化", "其他"],
        )


if __name__ == "__main__":
    unittest.main()
