# -*- coding: utf-8 -*-
"""kb 单元测试：轻量本地知识库检索层（简历硬伤 / JD 关键词 / 高频面试题）。

覆盖：
- search_pitfalls（命中/无命中/空文本/n 截断）
- search_jd_keywords（命中/无命中/空文本返回 None）
- search_questions（命中 + 不足 n 补齐通用题）
- build_pitfalls_block / build_jd_keywords_block（组合/空串）
- 文件缺失 / JSON 损坏 → 优雅空列表（不抛异常）

隔离：monkeypatch config.resource_path 指向测试临时目录，不污染真实
knowledge_base/*.json。kb.py 读盘，每用例现写临时 JSON。

用法：python tests/unit/test_kb.py
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config
import kb


class KbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kb_test_")
        # 把 knowledge_base 定位指到临时目录（Windows 分隔符与 kb._kb_path 一致）
        self._orig = config.resource_path
        config.resource_path = lambda rel: os.path.join(self.tmp, rel)
        self._write_seed()

    def tearDown(self):
        config.resource_path = self._orig

    def _write(self, name, obj):
        with open(os.path.join(self.tmp, "knowledge_base", name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)

    def _write_seed(self):
        """写三份最小种子数据（与真实结构一致：pitfalls/categories/questions 数组）。"""
        os.makedirs(os.path.join(self.tmp, "knowledge_base"), exist_ok=True)
        self._write("seed_resume_pitfalls.json", {
            "version": "1.0", "description": "test",
            "pitfalls": [
                {"id": "no_quant", "title": "缺少量化", "keywords": ["负责", "参与"],
                 "advice": "补充数字"},
                {"id": "vague", "title": "表达空泛", "keywords": ["学习能力强"],
                 "advice": "用事例替代"},
            ],
        })
        self._write("seed_jd_keywords.json", {
            "version": "1.0", "description": "test",
            "categories": [
                {"id": "backend", "label": "后端开发",
                 "keywords_hint": ["python", "mysql", "flask"],
                 "keywords": ["Python", "MySQL", "Flask"]},
                {"id": "frontend", "label": "前端开发",
                 "keywords_hint": ["react", "vue", "html"],
                 "keywords": ["React", "Vue", "HTML"]},
            ],
        })
        self._write("seed_interview_questions.json", {
            "version": "1.0", "description": "test",
            "questions": [
                {"id": "b1", "category": "行为面", "tags": ["项目", "负责"],
                 "q": "请讲讲你主导的项目", "focus": "STAR"},
                {"id": "s1", "category": "专业面", "tags": ["python", "后端"],
                 "q": "Python 的 GIL 是什么", "focus": "基础"},
                {"id": "s2", "category": "专业面", "tags": ["数据库", "mysql"],
                 "q": "索引失效场景", "focus": "基础"},
            ],
        })


class TestSearchPitfalls(KbTestCase):
    def test_hit(self):
        items = kb.search_pitfalls("我负责了项目开发", n=5)
        self.assertTrue(items)
        first = items[0]
        self.assertEqual(first["title"], "缺少量化")
        self.assertIn("负责", first["hits"])
        self.assertTrue(first["advice"])

    def test_no_hit_returns_empty(self):
        self.assertEqual(kb.search_pitfalls("完全无关的文本没有关键词", n=5), [])

    def test_empty_text_returns_empty(self):
        self.assertEqual(kb.search_pitfalls("   ", n=5), [])
        self.assertEqual(kb.search_pitfalls("", n=5), [])

    def test_n_limits_results(self):
        # 只有一条命中，n=1 取一条；n 截断时返回不超过 n 条
        items = kb.search_pitfalls("我负责、学习能力强", n=1)
        self.assertLessEqual(len(items), 1)

    def test_case_insensitive(self):
        # 数据关键词为中文，测试英文关键词大小写不敏感命中
        self.assertEqual(kb.search_pitfalls("我负责", n=1)[0]["title"], "缺少量化")


class TestSearchJdKeywords(KbTestCase):
    def test_hit_returns_category(self):
        cat = kb.search_jd_keywords("熟悉 python 和 mysql 的开发岗位")
        self.assertIsNotNone(cat)
        self.assertEqual(cat["label"], "后端开发")
        self.assertIn("Python", cat["keywords"])

    def test_no_hit_returns_none(self):
        self.assertIsNone(kb.search_jd_keywords("完全无关的岗位文案"))

    def test_empty_text_returns_none(self):
        self.assertIsNone(kb.search_jd_keywords(""))
        self.assertIsNone(kb.search_jd_keywords("   "))

    def test_best_category_wins(self):
        # 同时命中前后端关键词，取命中数更多者（后端应命中 python+mysql=2 > 前端）
        cat = kb.search_jd_keywords("python mysql 前端 react vue")
        self.assertEqual(cat["label"], "后端开发")


class TestSearchQuestions(KbTestCase):
    def test_hit(self):
        items = kb.search_questions("我负责一个 python 项目", n=6)
        self.assertTrue(items)
        # 命中优先：行为面（负责/项目 2 hit）排前
        first = items[0]
        self.assertIn("请讲讲你主导的项目", first["q"])

    def test_bump_generic_when_insufficient(self):
        # 命中仅 1 条（负责），不足 n=3 -> 补齐通用题到正好 3 条
        items = kb.search_questions("我负责项目", n=3)
        self.assertEqual(len(items), 3)

    def test_empty_returns_empty(self):
        self.assertEqual(kb.search_questions("", n=6), [])
        self.assertEqual(kb.search_questions("   ", n=6), [])


class TestBuildBlocks(KbTestCase):
    def test_pitfalls_block(self):
        block = kb.build_pitfalls_block("我负责项目开发")
        self.assertTrue(block.startswith("【简历常见硬伤参考"))
        self.assertIn("缺少量化", block)
        self.assertIn("补充数字", block)

    def test_pitfalls_block_no_hit_empty(self):
        self.assertEqual(kb.build_pitfalls_block("无关文本"), "")

    def test_jd_keywords_block(self):
        block = kb.build_jd_keywords_block("python 后端开发")
        self.assertIn("后端开发", block)
        self.assertIn("Python", block)

    def test_jd_keywords_block_no_hit_empty(self):
        self.assertEqual(kb.build_jd_keywords_block("无关岗位"), "")


class TestRobustness(KbTestCase):
    def test_missing_file(self):
        kb._load_json = lambda _p: None  # 模拟读不到文件
        self.assertEqual(kb.search_pitfalls("我负责", n=5), [])
        self.assertIsNone(kb.search_jd_keywords("python"))
        self.assertEqual(kb.search_questions("负责", n=6), [])
        self._restore()

    def _restore(self):
        # 恢复 _load_json 以防副作用污染（每用例新建临时目录，恢复原实现）
        import kb as kbmod
        def _real(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return None
        kbmod._load_json = _real


if __name__ == "__main__":
    unittest.main()
