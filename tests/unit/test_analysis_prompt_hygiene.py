# -*- coding: utf-8 -*-
"""回归：评估报告不能泄漏"这是给比赛做的"。

作者看到报告里写着「容易让评委看不清产品是求职工具」——原因是我在提示词里
写了"正在参加大学生创新创业比赛，评分表……"，模型照着说了。

约束：
1. 提示词里不再出现比赛/评委/评分表，并且显式要求模型不要用这些词；
2. 报告的表头叫「对产品的帮助」，不是「对评分的帮助」；
3. 五个评估维度保留（它们是产品属性，本身不暴露比赛）。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

SRC = (ROOT / "services" / "feedback_analyze.py").read_text(encoding="utf-8")


class PromptHygieneTest(unittest.TestCase):
    def test_prompt_does_not_say_competition(self):
        system = SRC[SRC.index("def _system_for_ideas"):SRC.index("def review_ideas")]
        # 允许出现在"不要使用"的约束句里，但不能出现在人设/背景描述里
        for banned in ("正在参加", "大学生创新创业比赛", "评分表：场景适配"):
            self.assertNotIn(banned, system, f"提示词不该再对模型说：{banned}")

    def test_prompt_forbids_those_words_explicitly(self):
        system = SRC[SRC.index("def _system_for_ideas"):SRC.index("def review_ideas")]
        self.assertIn("不要出现", system, "要明确约束模型用词，而不是指望它自己不提")

    def test_report_header_says_product_not_score(self):
        self.assertIn("对产品的帮助", SRC)
        self.assertNotIn("对评分的帮助", SRC)

    def test_dimensions_still_present(self):
        system = SRC[SRC.index("def _system_for_ideas"):SRC.index("def review_ideas")]
        for dim in ("场景适配", "技术规范", "创新性", "实施成效", "可推广性"):
            self.assertIn(dim, system)


class StoredTextTest(unittest.TestCase):
    """已经写进记录的旧结论不会被自动改写——这条测试只是把现状固定下来，
    提醒以后做迁移时知道存在历史文本。"""

    def test_old_records_may_still_contain_the_word(self):
        from store import feedback

        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_hyg_")
        row = feedback.create("idea", "知识库优化", "首页那一栏就叫知识库吧")
        feedback.mark_reviewed(row["id"], verdict="观望",
                               why="「知识库」这个叫法偏泛，容易让评委看不清产品定位")
        stored = feedback.get(row["id"])
        self.assertIn("评委", stored["verdict_why"],
                      "历史记录的文本不会被改；页面上的旧内容要靠重新评估或人工清理")
