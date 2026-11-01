# -*- coding: utf-8 -*-
r"""运行账本单元测试。

覆盖：
- 关闭状态零写入（不建目录、不产生 runlog.jsonl）
- 开启状态字段齐全、note 单行化并截断到 60 字
- 超过 MAX_LINES 保留最近一半
- 损坏的 jsonl 行不会让 load() 抛异常
- LLMError.kind / 空响应 / 截断 映射到 error_kind

隔离：每个用例把 ZT_DATA_DIR 指到临时目录，并显式 patch config.DEV_MODE；
绝不写用户真实 %USERPROFILE%\.zhitu_ai\。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config
import services.runlog as runlog
from llm import LLMError


class RunlogTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_runlog_")
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self.tmp}, clear=False)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self):
        return os.path.join(self.tmp, "runlog.jsonl")


class TestDisabled(RunlogTestBase):
    def test_record_does_not_create_file(self):
        with mock.patch.object(config, "DEV_MODE", False):
            runlog.record("diagnose", duration_ms=12, ok=True)
        self.assertEqual(os.listdir(self.tmp), [], "dev 关闭时连目录内容都不该多")
        self.assertFalse(os.path.exists(self.path()))

    def test_clear_does_not_touch_file_when_disabled(self):
        with mock.patch.object(config, "DEV_MODE", False):
            self.assertEqual(runlog.clear(), 0)
        self.assertFalse(os.path.exists(self.path()))


class TestRecord(RunlogTestBase):
    def test_fields_complete_and_note_truncated(self):
        long_note = "骨架 6 · 兜底 1 · " + ("很长的一段备注" * 20)
        with mock.patch.object(config, "DEV_MODE", True):
            runlog.record("diagnose", duration_ms=11400, ok=False,
                          error_kind="timeout", cache_hit=False, note=long_note)

        with open(self.path(), "r", encoding="utf-8") as f:
            row = json.loads(f.readline())

        self.assertEqual(
            set(row),
            {"ts", "action", "duration_ms", "ok", "error_kind", "cache_hit", "note"},
            "字段必须固定：账本没有正文位",
        )
        self.assertEqual(row["action"], "diagnose")
        self.assertEqual(row["duration_ms"], 11400)
        self.assertFalse(row["ok"])
        self.assertEqual(row["error_kind"], "timeout")
        self.assertFalse(row["cache_hit"])
        self.assertEqual(len(row["note"]), 60, "备注必须截断到 60 字")
        self.assertNotIn("\n", row["note"], "备注必须单行，不能撑坏 jsonl")
        self.assertRegex(row["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_cache_hit_row(self):
        with mock.patch.object(config, "DEV_MODE", True):
            runlog.record("match", duration_ms=0, ok=True, cache_hit=True)
            rows = runlog.load()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["cache_hit"])
        self.assertEqual(rows[0]["duration_ms"], 0)

    def test_load_limit_returns_latest(self):
        with mock.patch.object(config, "DEV_MODE", True):
            for i in range(5):
                runlog.record(f"a{i}", duration_ms=i, ok=True)
        rows = runlog.load(limit=2)
        self.assertEqual([r["action"] for r in rows], ["a3", "a4"])


class TestTrim(RunlogTestBase):
    def test_over_max_lines_keeps_recent_half(self):
        with mock.patch.object(config, "DEV_MODE", True), \
                mock.patch.object(runlog, "MAX_LINES", 10):
            for i in range(11):
                runlog.record(f"a{i}", duration_ms=i, ok=True)
            rows = runlog.load(limit=100)

        self.assertEqual(len(rows), 5, "10 行上限、写入 11 条后应只保留最近一半")
        self.assertEqual([r["action"] for r in rows], ["a6", "a7", "a8", "a9", "a10"])


class TestLoadCorrupt(RunlogTestBase):
    def test_corrupt_line_is_skipped(self):
        with mock.patch.object(config, "DEV_MODE", True):
            runlog.record("good1", duration_ms=1, ok=True)
        with open(self.path(), "a", encoding="utf-8") as f:
            f.write("{这不是合法 JSON\n")
        with mock.patch.object(config, "DEV_MODE", True):
            runlog.record("good2", duration_ms=2, ok=True)

        rows = runlog.load()  # 不应抛异常
        self.assertEqual([r["action"] for r in rows], ["good1", "good2"])

    def test_missing_file_returns_empty(self):
        self.assertEqual(runlog.load(), [])

    def test_clear_removes_file_and_returns_count(self):
        with mock.patch.object(config, "DEV_MODE", True):
            runlog.record("a", duration_ms=1, ok=True)
            runlog.record("b", duration_ms=2, ok=True)
            self.assertEqual(runlog.clear(), 2)
        self.assertFalse(os.path.exists(self.path()))


class TestErrorKindMapping(unittest.TestCase):
    def test_no_key_is_other(self):
        self.assertEqual(runlog.error_kind_for(LLMError("没有 Key", kind="no_key")), "other")

    def test_plain_error_is_other(self):
        self.assertEqual(runlog.error_kind_for(LLMError("AI 服务调用失败", kind="error")), "other")

    def test_timeout(self):
        self.assertEqual(runlog.error_kind_for(LLMError("超时", kind="timeout")), "timeout")

    def test_empty_response(self):
        # llm.chat 在空响应路径上打 detail="empty"
        self.assertEqual(
            runlog.error_kind_for(LLMError("AI 没有返回内容", kind="error", detail="empty")),
            "empty",
        )
        # 没有 detail 时也能从文案识别
        self.assertEqual(
            runlog.error_kind_for(LLMError("AI 没有返回内容，请重试。", kind="error")),
            "empty",
        )

    def test_truncated(self):
        self.assertEqual(
            runlog.error_kind_for(LLMError("AI 输出被截断", kind="error", detail="truncated")),
            "truncated",
        )

    def test_shape(self):
        self.assertEqual(
            runlog.error_kind_for(LLMError("AI 返回的内容格式不对，请重试一次", kind="error")),
            "shape",
        )


if __name__ == "__main__":
    unittest.main()
