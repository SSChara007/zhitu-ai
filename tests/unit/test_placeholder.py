# -*- coding: utf-8 -*-
"""题干占位符填充：题库里有骨架带 {keywords}，兜底时不能把字面量吐给用户。

真实触发路径：模型整次失败 → 全部退回骨架原文 → 用户看到
「请用你自己的话解释以下岗位关键词的真实含义与应用场景：{keywords}」。
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import services.question_bank as qb  # noqa: E402

JD = "岗位：后端开发实习生\n要求：Python Flask MySQL 索引优化 慢查询排查 单元测试 RESTful API"


class PlaceholderTest(unittest.TestCase):
    def test_jd_keywords_are_real_terms_not_meta_words(self):
        got = qb.jd_keywords(JD)
        self.assertTrue(got, "JD 里应该能挑出关键词")
        # 骨架自己的 tags 是「关键词/技能/岗位」这类元词，绝不能出现在填充结果里
        for meta in ("关键词", "技能", "术语"):
            self.assertNotIn(meta, got)

    def test_fill_replaces_placeholder(self):
        skeleton = {"id": "p2", "q": "解释以下岗位关键词：{keywords}", "tags": ["关键词", "技能"]}
        out = qb.fill_placeholders(skeleton["q"], skeleton, JD)
        self.assertNotIn("{keywords}", out)
        self.assertIn("Python", out)

    def test_fill_without_jd_falls_back_to_tags(self):
        skeleton = {"id": "p2", "q": "解释：{keywords}", "tags": ["索引优化"]}
        out = qb.fill_placeholders(skeleton["q"], skeleton, "")
        self.assertNotIn("{keywords}", out)
        self.assertIn("索引优化", out)

    def test_fill_with_nothing_usable(self):
        skeleton = {"id": "p2", "q": "解释：{keywords}", "tags": []}
        out = qb.fill_placeholders(skeleton["q"], skeleton, "")
        self.assertNotIn("{keywords}", out)
        self.assertIn("相关技术", out)

    def test_text_without_placeholder_is_untouched(self):
        self.assertEqual(qb.fill_placeholders("讲讲你的项目", {}, JD), "讲讲你的项目")

    def test_model_total_failure_never_leaks_placeholder(self):
        """模型挂掉 → 全量兜底，结果里不能有任何 {…} 字面量。"""
        with mock.patch.object(qb, "chat", side_effect=RuntimeError("down")):
            qs = qb.generate("张三 后端实习", JD, n=6)
        self.assertEqual(len(qs), 6)
        leaked = [q["q"] for q in qs if "{" in q["q"] or "}" in q["q"]]
        self.assertEqual(leaked, [], f"兜底题面里还有占位符: {leaked}")


if __name__ == "__main__":
    unittest.main()
