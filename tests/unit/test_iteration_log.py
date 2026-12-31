# -*- coding: utf-8 -*-
"""回归：自迭代记录（每日工单页的「最近 7 天」）。

锁住三条：
1. 每次生成工单追加一行；演示模式不记（否则 7 天趋势里混进样例数据）；
2. 汇总按天取最后一次，「消失/新增」和窗口边界算对；
3. 工单保存（每日页「立即重跑」和流水线 ④ 工单）两条路径都真的会记。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _item(title, priority="P1"):
    return {"title": title, "priority": priority}


def _ts(days_ago=0, hour=12):
    """本地时间某天中午的 epoch（避免跨午夜导致的偶发失败）。"""
    parts = time.localtime(time.time() - days_ago * 86400)
    return time.mktime((parts[0], parts[1], parts[2], hour, 0, 0, 0, 0, -1))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_data = os.environ.get("ZT_DATA_DIR")
        self._old_reports = os.environ.get("ZT_OPC_REPORTS_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_iterlog_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ["ZT_OPC_REPORTS_DIR"] = self.tmp

    def tearDown(self):
        for key, old in (
            ("ZT_DATA_DIR", self._old_data),
            ("ZT_OPC_REPORTS_DIR", self._old_reports),
        ):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(self.tmp, ignore_errors=True)


class RecordTest(_Base):
    def test_record_appends_one_line_with_counts(self):
        from services import iteration_log

        run = {
            "run_id": "r-1",
            "merged": [_item("甲", "P0"), _item("乙", "P2")],
            "intel": {"items": [{"title": "情报一"}, {"title": "情报二"}]},
        }
        entry = iteration_log.record(run, source="pipeline")
        self.assertEqual(entry["total"], 2)
        self.assertEqual((entry["p0"], entry["p1"], entry["p2"]), (1, 0, 1))
        self.assertEqual(entry["items"], ["甲", "乙"])
        self.assertEqual(entry["intel"], 2)
        self.assertEqual(entry["run_id"], "r-1")

        with open(iteration_log.history_path(), encoding="utf-8") as handle:
            lines = [line for line in handle if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["total"], 2)

    def test_demo_mode_does_not_record(self):
        from services import iteration_log

        with mock.patch.object(
            __import__("config"), "DEMO_MODE", True
        ):
            self.assertIsNone(iteration_log.record({"merged": [_item("甲")]}))
        self.assertFalse(os.path.exists(iteration_log.history_path()))


class SummaryTest(_Base):
    def test_empty_history(self):
        from services import iteration_log

        result = iteration_log.summary()
        self.assertFalse(result["has_data"])
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["verdict"], "")

    def test_detects_gone_and_added(self):
        from services import iteration_log

        iteration_log.record({"merged": [_item("甲", "P0"), _item("乙", "P1")]}, at=_ts(2))
        iteration_log.record({"merged": [_item("甲", "P0")]}, at=_ts(1))
        iteration_log.record({"merged": [_item("丙", "P2")]}, at=_ts(0))

        result = iteration_log.summary()
        rows = result["rows"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0]["first"])
        self.assertEqual(rows[1]["gone"], ["乙"])
        self.assertEqual(rows[1]["added"], [])
        self.assertEqual(rows[2]["gone"], ["甲"])
        self.assertEqual(rows[2]["added"], ["丙"])
        self.assertEqual(result["intel_total"], 0)

    def test_same_day_uses_last_record(self):
        from services import iteration_log

        start = _ts(0, 9)
        iteration_log.record({"merged": [_item("甲", "P0")]}, at=start)
        iteration_log.record(
            {"merged": [_item("甲", "P0"), _item("乙", "P1")]}, at=start + 3600
        )
        result = iteration_log.summary()
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["rows"][0]["total"], 2)
        self.assertEqual(result["rows"][0]["runs"], 2)

    def test_old_record_outside_window(self):
        from services import iteration_log

        iteration_log.record({"merged": [_item("旧", "P1")]}, at=_ts(10))
        iteration_log.record({"merged": []}, at=_ts(0))
        result = iteration_log.summary(days=7)
        self.assertEqual(len(result["rows"]), 1)
        self.assertTrue(result["rows"][0]["first"], "窗口外的不该被当作「上一次」")

    def test_intel_unique_across_days(self):
        from services import iteration_log

        iteration_log.record(
            {"merged": [], "intel": {"items": [{"title": "同一条"}, {"title": "第二条"}]}},
            at=_ts(1),
        )
        iteration_log.record(
            {"merged": [], "intel": {"items": [{"title": "同一条"}]}}, at=_ts(0)
        )
        result = iteration_log.summary()
        self.assertEqual(result["intel_total"], 3)
        self.assertEqual(result["intel_unique"], 2)


class HookTest(_Base):
    def test_daily_save_records_history(self):
        from services import iteration_log
        from web import opc

        run = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": {},
            "merged": [_item("甲", "P1")],
            "intel": {"items": [{"title": "情报"}]},
        }
        with mock.patch.object(__import__("config"), "DEMO_MODE", False):
            name = opc._save_daily_report(run)
        self.assertTrue(name.startswith("workplan_"), name)
        result = iteration_log.summary()
        self.assertTrue(result["has_data"], "每日页保存工单后应该记下一条")
        self.assertEqual(result["rows"][-1]["total"], 1)
        self.assertEqual(result["rows"][-1]["intel"], 1)

    def test_pipeline_write_records_history(self):
        from services import iteration_log, pipeline_run

        run = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": {},
            "merged": [_item("甲", "P1")],
            "intel": None,
        }
        with mock.patch.object(__import__("config"), "DEMO_MODE", False):
            name = pipeline_run.write_workplan(run)
        self.assertTrue(name.startswith("workplan_"), name)
        result = iteration_log.summary()
        self.assertTrue(result["has_data"], "流水线 ④ 工单也应该记下一条")


class DailyPageTest(unittest.TestCase):
    def test_daily_page_renders_the_table(self):
        code = (
            "import sys, time\n"
            "sys.path.insert(0, %r)\n"
            "import app as m\n"
            "from services import iteration_log\n"
            "now = time.time()\n"
            "iteration_log.record({'merged': [{'title': '甲', 'priority': 'P1'}]}, at=now - 86400)\n"
            "iteration_log.record({'merged': [], 'intel': None}, at=now)\n"
            "html = m.app.test_client().get('/__dev/daily').get_data(as_text=True)\n"
            "print('HAS_BLOCK', '最近 7 天（自迭代记录）' in html)\n"
            "print('HAS_DELTA', '消失 1' in html)\n"
            "print('HAS_HEADER', '比上一次' in html)\n"
        ) % str(ROOT)
        env = dict(os.environ)
        env.pop("ZT_DEMO", None)
        env.update(
            {
                "ZT_DEV": "1",
                "ZT_HEADLESS": "1",
                "PYTHONIOENCODING": "utf-8",
                "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_iterpage_"),
            }
        )
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        env.pop("ZT_OPC_REPORTS_DIR", None)
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        self.assertIn("HAS_BLOCK True", proc.stdout)
        self.assertIn("HAS_DELTA True", proc.stdout, proc.stdout[-400:])
        self.assertIn("HAS_HEADER True", proc.stdout)

    def test_template_has_empty_state_text(self):
        html = (ROOT / "templates" / "opc_daily.html").read_text(encoding="utf-8")
        self.assertIn("最近 7 天（自迭代记录）", html)
        self.assertIn("还没有记录", html)


if __name__ == "__main__":
    unittest.main()
