# -*- coding: utf-8 -*-
"""cache_util 单元测试：会话级 LLM 缓存（判定型 4 action 白名单）。

覆盖：
- is_cached_action 白名单（optimize/build 排除）
- normalize 折叠空白（换行/全角空格/大小写不 miss）
- make_key 键构成（含模型名：换模型自动 miss）
- cached() 命中/未命中、compute 是否执行
- 会话隔离（不同 sid 不相通）
- drop_sid 清缓存

隔离：setUp/tearDown 清空 cache_util._CACHE，不污染真实缓存（不碰 app）。

用法：python tests/unit/test_cache_util.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config
from services import cache_util


class TestIsCachedAction(unittest.TestCase):
    def test_judgment_actions_are_cached(self):
        for a in ("extract", "diagnose", "match", "questions"):
            self.assertTrue(cache_util.is_cached_action(a), a)

    def test_rewrite_actions_excluded(self):
        # 改写类绝不缓存：用户改一个字必须重算（文档里的刻意红线）
        for a in ("optimize", "build"):
            self.assertFalse(cache_util.is_cached_action(a), a)

    def test_unknown_action_excluded(self):
        self.assertFalse(cache_util.is_cached_action("whatever"))


class TestNormalize(unittest.TestCase):
    def test_empty_outputs_empty(self):
        self.assertEqual(cache_util.normalize(""), "")
        self.assertEqual(cache_util.normalize(None), "")

    def test_folds_whitespace(self):
        self.assertEqual(cache_util.normalize("a\n  b\tc"), "a b c")

    def test_strips_and_lowercases(self):
        self.assertEqual(cache_util.normalize("   Hello   World  "), "hello world")
        # 全角空格（"　"）与普通空格都被折叠
        self.assertEqual(cache_util.normalize("Ａ   Ｂ"), "ａ ｂ")


class TestMakeKey(unittest.TestCase):
    def test_key_is_deterministic(self):
        k1 = cache_util.make_key("extract", "简历文本")
        k2 = cache_util.make_key("extract", "简历文本")
        self.assertEqual(k1, k2)
        self.assertEqual(len(k1), 64)  # sha256 hex

    def test_action_part_of_key(self):
        k1 = cache_util.make_key("extract", "x")
        k2 = cache_util.make_key("diagnose", "x")
        self.assertNotEqual(k1, k2)

    def test_whitespace_only_diff_no_miss(self):
        k1 = cache_util.make_key("match", "python", "flask")
        k2 = cache_util.make_key("match", "python",
                                 "  flask  ")  # 仅格式差异 -> 同一键
        self.assertEqual(k1, k2)

    def test_model_switch_auto_miss(self):
        k_old = cache_util.make_key("extract", "x")
        saved = config.MODEL_NAME
        try:
            config.MODEL_NAME = "another-model"
            k_new = cache_util.make_key("extract", "x")
        finally:
            config.MODEL_NAME = saved
        self.assertNotEqual(k_old, k_new)


class TestCached(unittest.TestCase):
    def setUp(self):
        cache_util._CACHE.clear()

    def tearDown(self):
        cache_util._CACHE.clear()

    def test_miss_calls_compute_and_returns_not_hit(self):
        calls = []

        def compute():
            calls.append(1)
            return "llm-result"

        result, is_hit = cache_util.cached("sidA", "extract", ("raw",), compute)
        self.assertEqual(result, "llm-result")
        self.assertFalse(is_hit)
        self.assertEqual(len(calls), 1)

    def test_hit_skips_compute(self):
        calls = []

        def compute():
            calls.append(1)
            return "llm-result"

        cache_util.cached("sidA", "extract", ("raw",), compute)
        result, is_hit = cache_util.cached("sidA", "extract", ("raw",), compute)
        self.assertEqual(result, "llm-result")
        self.assertTrue(is_hit)
        self.assertEqual(len(calls), 1)  # compute 只跑过一次

    def test_sid_isolation(self):
        calls = []
        calls_sid = []

        def compute():
            calls.append(1)
            calls_sid.append("?")
            return "llm-result"

        cache_util.cached("sidA", "extract", ("raw",), compute)
        # 不同 sid 相同输入 -> 不共享缓存，必须重跑
        result, is_hit = cache_util.cached("sidB", "extract", ("raw",), compute)
        self.assertFalse(is_hit)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, "llm-result")

    def test_drop_sid_clears_that_session(self):
        calls = []

        def compute():
            calls.append(1)
            return "llm-result"

        cache_util.cached("sidA", "extract", ("raw",), compute)
        cache_util.drop_sid("sidA")
        result, is_hit = cache_util.cached("sidA", "extract", ("raw",), compute)
        self.assertFalse(is_hit)
        self.assertEqual(len(calls), 2)

    def test_drop_sid_unknown_sid_is_noop(self):
        cache_util.put("sidA", "k", 1)
        cache_util.drop_sid("nope")  # 不应抛异常
        self.assertEqual(cache_util.get("sidA", "k"), 1)

    def test_non_cached_action_always_passthrough(self):
        calls = []

        def compute():
            calls.append(1)
            return "rewrite"

        # optimize/build 白名单外 -> 直通，永远 miss，且不写缓存
        r1, h1 = cache_util.cached("sidA", "optimize", ("x",), compute)
        r2, h2 = cache_util.cached("sidA", "optimize", ("x",), compute)
        self.assertEqual(r1, "rewrite")
        self.assertEqual(r2, "rewrite")
        self.assertFalse(h1)
        self.assertFalse(h2)
        self.assertEqual(len(calls), 2)  # 每次重算，绝不命中

    def test_cache_field_getter_on_hit(self):
        def compute():
            return {"text": "llm-result"}

        # 首次 miss 写入原始结果；getter 只在命中分支调用，miss 分支返回原值
        result, is_hit = cache_util.cached("sidA", "extract", ("raw",), compute,
                                           cache_field_getter=lambda v: v["text"])
        self.assertEqual(result, {"text": "llm-result"})
        self.assertFalse(is_hit)

        # 命中时调用 getter 取出字段
        result, is_hit = cache_util.cached("sidA", "extract", ("raw",), compute,
                                           cache_field_getter=lambda v: v["text"])
        self.assertEqual(result, "llm-result")
        self.assertTrue(is_hit)


if __name__ == "__main__":
    unittest.main()
