# -*- coding: utf-8 -*-
"""开发者端门控 + 埋点链路测试。

门控用子进程验证：`import app` 只会执行一次，DEV_MODE 是 import 期常量，
在同一个解释器里没法可靠地「先关再开」。子进程能真实复现两种启动方式：
    ZT_DEV=0 python -c "import app"  → /__dev 404
    ZT_DEV=1 python -c "import app"  → /__dev 200

埋点用真实 Flask 路由 + 假模型客户端：patching llm._client 而不是 mock chat，
这样 llm.chat 内部的 runlog.record 真的会执行，验证的是生产链路。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import config  # noqa: E402
import llm  # noqa: E402
import services.runlog as runlog  # noqa: E402
from services import cache_util, preflight  # noqa: E402


def _run_isolated(code: str, *, dev: bool, data_dir: str):
    """在干净子进程里跑一段代码，返回 (returncode, stdout, stderr)。"""
    env = os.environ.copy()
    env.pop("ZT_DEV", None)
    env["ZT_DEV"] = "1" if dev else "0"
    env["ZT_HEADLESS"] = "1"
    # 单测禁止真实外网：显式关掉开发者端启动时的情报抓取。
    env["ZT_INTEL_AUTOFETCH"] = "0"
    env["ZT_DATA_DIR"] = data_dir
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )


class TestOpcGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_gate_")

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dev_off_returns_404(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "print(c.get('/__dev').status_code)\n"
            "print(c.get('/__dev/kb').status_code)\n"
        )
        out = _run_isolated(code, dev=False, data_dir=self.tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["404", "404"])

    def test_dev_on_returns_page(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "r = c.get('/__dev')\n"
            "print(r.status_code)\n"
            "html = r.get_data(as_text=True)\n"
            "print('开发者端' in html)\n"
            "print('调用记录' in html)\n"
        )
        out = _run_isolated(code, dev=True, data_dir=self.tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["200", "True", "True"])

    def test_dev_off_writes_no_runlog(self):
        code = (
            "import app\n"
            "import services.runlog as runlog\n"
            "runlog.record('diagnose', duration_ms=1, ok=True)\n"
            "c = app.app.test_client()\n"
            "c.get('/')\n"
        )
        out = _run_isolated(code, dev=False, data_dir=self.tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "runlog.jsonl")))


_DIAGNOSIS_JSON = json.dumps(
    {
        "summary": "内容完整度尚可，缺少量化结果。",
        "score": 68,
        "issues": [
            {
                "category": "缺量化",
                "quote": "负责订单系统",
                "issue": "没有结果数字",
                "advice": "补上 P99 与吞吐量",
            }
        ],
    },
    ensure_ascii=False,
)


class _FakeCompletions:
    def create(self, **_kwargs):
        message = SimpleNamespace(content=_DIAGNOSIS_JSON, refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class TestDiagnoseInstrumented(unittest.TestCase):
    def setUp(self):
        import app as app_module

        self.app_module = app_module
        self.tmp = tempfile.mkdtemp(prefix="zhitu_opc_diag_")
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self.tmp}, clear=False)
        self._env.start()
        self._saved_client = (llm._client, llm._client_version)
        llm._client = SimpleNamespace(
            chat=SimpleNamespace(completions=_FakeCompletions())
        )
        llm._client_version = "test"

        self.sid = "opc-" + uuid.uuid4().hex[:8]
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()
        self.client = app_module.app.test_client()
        with self.client.session_transaction() as sess:
            sess["sid"] = self.sid
        resume = "张三 计算机本科，做过订单系统性能优化。"
        app_module._SESSIONS[self.sid] = {
            "_created_at": time.time(),
            "data": {"resume_plain": resume, "resume_raw": resume},
        }

    def tearDown(self):
        self.app_module._SESSIONS.clear()
        cache_util._CACHE.clear()
        llm._client, llm._client_version = self._saved_client
        self._env.stop()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_diagnosis_writes_diagnose_row(self):
        with mock.patch.object(config, "DEV_MODE", True), \
                mock.patch("web.flow.safe_append_trail"):
            resp = self.client.get("/resume/diagnosis")
        self.assertEqual(resp.status_code, 200)

        rows = runlog.load()
        diagnose = [r for r in rows if r.get("action") == "diagnose"]
        self.assertEqual(len(diagnose), 1, f"应恰好记一条 diagnose，实际：{rows}")
        row = diagnose[0]
        self.assertTrue(row["ok"])
        self.assertGreaterEqual(row["duration_ms"], 0)
        self.assertFalse(row["cache_hit"])

    def test_second_visit_records_cache_hit(self):
        with mock.patch.object(config, "DEV_MODE", True), \
                mock.patch("web.flow.safe_append_trail"):
            self.client.get("/resume/diagnosis")
            self.client.get("/resume/diagnosis")

        rows = runlog.load()
        diagnose = [r for r in rows if r.get("action") == "diagnose"]
        self.assertEqual(len(diagnose), 2)
        self.assertFalse(diagnose[0]["cache_hit"])
        self.assertTrue(diagnose[1]["cache_hit"], "第二次同简历应命中缓存并补记一行")
        self.assertEqual(diagnose[1]["duration_ms"], 0)

    def test_dev_off_still_serves_and_writes_nothing(self):
        with mock.patch.object(config, "DEV_MODE", False), \
                mock.patch("web.flow.safe_append_trail"):
            resp = self.client.get("/resume/diagnosis")
        self.assertEqual(resp.status_code, 200, "埋点关闭不能影响主流程")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "runlog.jsonl")))


class TestPreflightPure(unittest.TestCase):
    """预检判定是纯函数：直接喂边界值，不碰网络/模型。"""

    def test_api_key_levels(self):
        self.assertEqual(preflight.api_key_status(True, "deepseek")["level"], "green")
        self.assertEqual(preflight.api_key_status(False)["level"], "red")

    def test_kb_schema_levels(self):
        good = {
            "seed_resume_pitfalls.json": {"pitfalls": [{}]},
            "seed_jd_keywords.json": {"categories": [{}]},
            "seed_interview_questions.json": {"questions": [{}]},
        }
        self.assertEqual(preflight.kb_schema_status(good)["level"], "green")

        partial = dict(good)
        partial["seed_jd_keywords.json"] = {"categories": "not-a-list"}
        self.assertEqual(preflight.kb_schema_status(partial)["level"], "amber")

        self.assertEqual(preflight.kb_schema_status({})["level"], "red")

    def test_cache_levels(self):
        self.assertEqual(preflight.cache_status(False, 3, 1)["level"], "red")
        self.assertEqual(preflight.cache_status(True, 0, 0)["level"], "amber")
        self.assertEqual(preflight.cache_status(True, 3, 1)["level"], "green")

    def test_disk_levels(self):
        self.assertEqual(preflight.disk_status(True, "D:/tmp")["level"], "green")
        self.assertEqual(preflight.disk_status(False)["level"], "red")

    def test_unit_tests_levels(self):
        self.assertEqual(preflight.unit_tests_status(["test_a.py"])["level"], "green")
        self.assertEqual(preflight.unit_tests_status([])["level"], "red")

    def test_reports_dir_levels(self):
        self.assertEqual(preflight.reports_dir_status(True, "D:/tmp")["level"], "green")
        red = preflight.reports_dir_status(False)
        self.assertEqual(red["level"], "red")
        self.assertIn("工单", red["message"])

    def test_summary_excludes_cache_hits_from_latency(self):
        rows = [
            {"ts": "2026-11-01T10:00:00", "action": "diagnose", "duration_ms": 100, "ok": True},
            {"ts": "2026-11-01T10:00:01", "action": "match", "duration_ms": 300, "ok": False},
            {"ts": "2026-11-01T10:00:02", "action": "match", "duration_ms": 0, "ok": True, "cache_hit": True},
            {"ts": "2026-10-31T23:59:59", "action": "old", "duration_ms": 999, "ok": True},
        ]
        stats = preflight.summary(rows, today="2026-11-01")
        self.assertEqual(stats["calls"], 2, "缓存命中不算模型调用")
        self.assertEqual(stats["success"], 1)
        self.assertEqual(stats["failed"], 1)
        self.assertEqual(stats["hits"], 1)
        self.assertEqual(stats["hit_rate"], 33)
        self.assertEqual(stats["avg_ms"], 200, "0ms 的缓存行不能拉低平均响应")
        self.assertEqual(stats["max_ms"], 300)


if __name__ == "__main__":
    unittest.main()
