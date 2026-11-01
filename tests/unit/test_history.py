# -*- coding: utf-8 -*-
"""store/history.py 的单元测试：本地 JSON 的读写与红线（绝不存简历正文）。

所有用例都把 USERPROFILE 指到临时目录，不会污染真实的 ~/.zhitu_ai。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from store import history  # noqa: E402


def _record(i=1, **extra):
    rec = {
        "job_title": f"Python 开发实习生 {i}",
        "questions": [f"问题 {i}"],
        "answers": [f"回答 {i}"],
        "report": {
            "overall_score": 80,
            "per_question": [{"score": 80, "comment": "结构清楚"}],
            "expression": "表达流畅",
        },
    }
    rec.update(extra)
    return rec


class TestHistory(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, ".zhitu_ai", "history.json")
        # 清空全局测试隔离用的 ZT_DATA_DIR，让本用例继续验证 USERPROFILE 约定。
        self._env = mock.patch.dict(
            os.environ, {"USERPROFILE": self._tmp.name, "ZT_DATA_DIR": ""}
        )
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_append_generates_id_and_time_ignoring_caller_values(self):
        saved = history.append_record(
            _record(id="caller-id", created_at="1999-01-01T00:00:00")
        )
        self.assertTrue(saved["id"])
        self.assertNotEqual(saved["id"], "caller-id")
        self.assertNotEqual(saved["created_at"], "1999-01-01T00:00:00")
        # ISO 字符串可解析，且年份对得上（存储层用本机时间生成）
        parsed = time.strptime(saved["created_at"], "%Y-%m-%dT%H:%M:%S")
        self.assertEqual(parsed.tm_year, time.localtime().tm_year)

        stored = history.load_all()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["id"], saved["id"])
        self.assertEqual(stored[0]["created_at"], saved["created_at"])
        self.assertEqual(history.history_path(), self.path)
        self.assertTrue(os.path.isdir(os.path.dirname(self.path)))

    def test_keeps_only_latest_twenty(self):
        for i in range(history.MAX_RECORDS + 5):
            history.append_record(_record(i))
        stored = history.load_all()
        self.assertEqual(len(stored), history.MAX_RECORDS)
        self.assertEqual(stored[0]["job_title"], "Python 开发实习生 5")
        self.assertEqual(stored[-1]["job_title"], "Python 开发实习生 24")

    def test_load_all_returns_empty_on_corrupt_file(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{这不是合法 JSON")
        self.assertEqual(history.load_all(), [])
        # 损坏文件不影响后续追加：读失败按空历史处理，重新写一份合法文件
        saved = history.append_record(_record(1))
        self.assertEqual([r["id"] for r in history.load_all()], [saved["id"]])

    def test_delete_one_and_delete_all_return_values(self):
        first = history.append_record(_record(1))
        history.append_record(_record(2))

        self.assertTrue(history.delete_one(first["id"]))
        self.assertFalse(history.delete_one("missing-id"))
        self.assertEqual(len(history.load_all()), 1)

        self.assertEqual(history.delete_all(), 1)
        self.assertEqual(history.load_all(), [])
        self.assertEqual(history.delete_all(), 0)

    def test_persisted_json_has_no_resume_fields(self):
        history.append_record(
            _record(
                resume="张三的简历正文",
                resume_raw="非常私密的简历原文",
                resume_plain="简历纯文本",
                report={
                    "overall_score": 88,
                    "per_question": [
                        {"score": 90, "comment": "好", "resume": "不许存"}
                    ],
                    "expression": "清楚",
                    "resume": "也不许存",
                },
            )
        )
        with open(self.path, "r", encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("resume", raw)
        self.assertNotIn("张三的简历正文", raw)

        record = history.load_all()[0]
        self.assertEqual(
            set(record.keys()),
            {"id", "created_at", "job_title", "questions", "answers", "report"},
        )
        self.assertEqual(
            set(record["report"].keys()),
            {"overall_score", "per_question", "expression"},
        )
        self.assertEqual(
            set(record["report"]["per_question"][0].keys()), {"score", "comment"}
        )


if __name__ == "__main__":
    unittest.main()
