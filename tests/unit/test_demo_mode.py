# -*- coding: utf-8 -*-
"""演示模式（--demo）的离线测试。

覆盖需求里的 7 条：
1. --demo 隐含 --dev；
2. 演示模式下 intel 不发起任何网络请求，返回快照条数；
3. 流水线只等两个模拟 sleep，总耗时可控；
4. 非演示模式行为不变（run_all 结果一致、intel 仍走真实路径）；
5. 演示工单带 demo_ 前缀，且不覆盖真实工单；
6. 快照不含 resume/answer/jd 等个人字段；
7. 横幅只出现在演示模式的 /__dev 页面，<title> 带 [演示] 前缀。

全部离线：网络层被 mock，流水线写盘指向临时目录。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import services.demo as demo_service  # noqa: E402
import services.intel as intel  # noqa: E402
import services.pipeline_run as pipeline_run  # noqa: E402
import services.workplan as workplan  # noqa: E402
import web.opc  # noqa: E402


def _ensure_dev_routes():
    """测试进程通常以 DEV_MODE=0 导入 app；补注册一次开发者路由。

    和 test_opc_gate / test_intel 用同一个检查：Flask 处理过请求后不能再加路由，
    必须在模块 import 期完成（discover 收齐模块、尚未跑用例时）。
    """
    if "dev_opc_home" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_ensure_dev_routes()


def _run_config(code: str, env_extra: dict | None = None):
    """在干净子进程里读 config；DEMO_MODE/DEV_MODE 是 import 期常量。"""
    env = os.environ.copy()
    env.pop("ZT_DEV", None)
    env.pop("ZT_DEMO", None)
    env["ZT_HEADLESS"] = "1"
    env["ZT_INTEL_AUTOFETCH"] = "0"
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestDemoConfig(unittest.TestCase):
    def test_demo_flag_implies_dev(self):
        code = (
            "import sys\n"
            "sys.argv = ['app.py', '--demo']\n"
            "import config\n"
            "print(int(config.DEMO_MODE), int(config.DEV_MODE))\n"
        )
        out = _run_config(code)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["1", "1"])

    def test_demo_env_implies_dev(self):
        code = "import config\nprint(int(config.DEMO_MODE), int(config.DEV_MODE))\n"
        out = _run_config(code, {"ZT_DEMO": "1"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["1", "1"])

    def test_dev_flag_does_not_imply_demo(self):
        # 反向不能成立：正常开发模式仍要真实抓取/模型，不能被当成演示。
        code = (
            "import sys\n"
            "sys.argv = ['app.py', '--dev']\n"
            "import config\n"
            "print(int(config.DEMO_MODE), int(config.DEV_MODE))\n"
        )
        out = _run_config(code)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["0", "1"])


class TestDemoIntel(unittest.TestCase):
    def test_demo_intel_never_touches_network(self):
        with mock.patch.object(config, "DEMO_MODE", True), mock.patch.object(
            demo_service, "pause", return_value=None
        ) as pause, mock.patch(
            "urllib.request.urlopen"
        ) as urlopen, mock.patch(
            "urllib.request.build_opener"
        ) as build_opener, mock.patch.object(
            intel, "_read_url", side_effect=AssertionError("演示模式不应联网")
        ) as read_url:
            payload = intel.refresh(force=True)

        urlopen.assert_not_called()
        build_opener.assert_not_called()
        read_url.assert_not_called()
        self.assertEqual(len(payload["items"]), 6)
        self.assertEqual(len(payload["source_stats"]), 4)
        self.assertEqual(payload["raw_count"], 34)
        self.assertEqual(payload["mode"], "demo")
        # 采集 1.2 秒 + 筛选 2.2 秒，两个节奏都走到了。
        self.assertEqual([call.args[0] for call in pause.call_args_list], [1.2, 2.2])

    def test_snapshot_counts_are_the_promised_ones(self):
        with mock.patch.object(config, "DEMO_MODE", True), mock.patch.object(
            demo_service, "pause", return_value=None
        ):
            fetched = intel.fetch_all()
        self.assertEqual(len(fetched["sources"]), 4)
        self.assertEqual(fetched["raw_count"], 34)
        self.assertEqual(fetched["mode"], "snapshot")


class TestDemoPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_demo_")
        self.reports = os.path.join(self.tmp, "reports")
        os.makedirs(self.reports, exist_ok=True)
        self._env = mock.patch.dict(
            os.environ,
            {
                "ZT_DATA_DIR": self.tmp,
                "ZT_OPC_REPORTS_DIR": self.reports,
                "ZT_INTEL_AUTOFETCH": "0",
            },
            clear=False,
        )
        self._env.start()
        pipeline_run.reset()

    def tearDown(self):
        pipeline_run.wait_idle(5)
        pipeline_run.reset()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_demo_pipeline_is_time_bounded_and_uses_snapshot(self):
        with mock.patch.object(config, "DEMO_MODE", True), mock.patch.object(
            config, "DEV_MODE", True
        ), mock.patch.object(demo_service, "pause") as pause:
            started = time.time()
            run_id = pipeline_run.start_run(force=True)
            self.assertTrue(run_id)
            self.assertTrue(pipeline_run.wait_idle(10), "演示流水线应当很快结束")
            elapsed = time.time() - started

        status = pipeline_run.status()
        self.assertLess(elapsed, 6, f"演示流水线耗时 {elapsed:.1f}s，超过 6 秒")
        self.assertEqual(
            [call.args[0] for call in pause.call_args_list], [1.2, 2.2]
        )
        self.assertEqual(
            {key: stage["state"] for key, stage in status["stages"].items()},
            {
                "collect": "done",
                "filter": "done",
                "selfcheck": "done",
                "ticket": "done",
            },
        )
        self.assertEqual(
            status["stages"]["collect"]["detail"],
            "快照数据（4 个源 · 34 条）",
        )
        self.assertEqual(status["stages"]["filter"]["headline"], "最终 6 条")
        self.assertEqual(status["stages"]["filter"]["detail"], "快照数据 · 候选 34 → 最终 6")
        self.assertTrue(status["ticket"]["file"].startswith("demo_workplan_"))
        # 自查在演示模式下也要真实跑出四个检查器的结果，而不是空工单。
        self.assertEqual(status["ticket"]["intel"], 6)


class TestNonDemoUnchanged(unittest.TestCase):
    def test_run_all_is_identical_and_selfcheck_still_real(self):
        baseline = workplan.run_all()
        with mock.patch.object(config, "DEMO_MODE", True):
            demo = workplan.run_all()
        self.assertEqual(
            sorted(baseline["results"]), sorted(demo["results"])
        )
        self.assertEqual(
            [item["title"] for item in baseline["merged"]],
            [item["title"] for item in demo["merged"]],
        )
        # 演示模式没有换掉检查器：五个真实检查器（含反馈池那个）都要有结果。
        self.assertEqual(len(demo["results"]), 5)

    def test_intel_still_uses_live_path_when_not_demo(self):
        fetched = {
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "live",
            "sources": [{"name": "Local", "ok": True, "count": 2, "error": ""}],
            "items": [
                {"title": "求职 面试", "link": "https://example.com/1", "source": "Local"},
                {"title": "简历 技巧", "link": "https://example.com/2", "source": "Local"},
            ],
        }
        summaries = [
            {"title": "求职 面试", "link": "https://example.com/1", "source": "Local", "why": ""}
        ]
        with mock.patch.object(config, "DEMO_MODE", False), mock.patch.object(
            config, "DEV_MODE", True
        ), mock.patch.object(
            intel, "fetch_all", return_value=fetched
        ) as fetch_all, mock.patch.object(
            intel, "summarize", return_value=(summaries, "", "")
        ) as summarize, mock.patch.object(
            intel, "save_cache"
        ) as save_cache, mock.patch.object(
            demo_service, "pause"
        ) as pause:
            payload = intel.refresh(force=True)

        fetch_all.assert_called_once()
        summarize.assert_called_once()
        save_cache.assert_called_once()
        pause.assert_not_called()
        self.assertEqual(payload["mode"], "live")
        self.assertEqual(len(payload["items"]), 1)


class TestDemoTicket(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_demo_reports_")
        self._env = mock.patch.dict(
            os.environ, {"ZT_OPC_REPORTS_DIR": self.tmp}, clear=False
        )
        self._env.start()

    def tearDown(self):
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_demo_ticket_has_prefix_and_does_not_overwrite_real(self):
        real_name = f"workplan_{time.strftime('%Y%m%d')}.md"
        real_path = os.path.join(self.tmp, real_name)
        with open(real_path, "w", encoding="utf-8") as handle:
            handle.write("真实工单，不能被演示覆盖")

        run = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": {},
            "merged": [],
            "intel": None,
        }
        with mock.patch.object(config, "DEMO_MODE", True):
            name = pipeline_run.write_workplan(run)

        self.assertTrue(name.startswith("demo_workplan_"), name)
        self.assertNotEqual(name, real_name)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, name)))
        with open(real_path, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "真实工单，不能被演示覆盖")


class TestSnapshotPrivacy(unittest.TestCase):
    def test_intel_snapshot_has_no_personal_fields(self):
        path = os.path.join(ROOT, "demo", "snapshot", "intel_cache.json")
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)

        keys = set()

        def walk(value):
            if isinstance(value, dict):
                for key, inner in value.items():
                    keys.add(str(key).lower())
                    walk(inner)
            elif isinstance(value, list):
                for inner in value:
                    walk(inner)

        walk(data)
        for banned in ("resume", "answer", "jd", "resume_text", "jd_text", "answers"):
            self.assertNotIn(banned, keys, f"快照里不应出现 {banned} 字段")

        # 需求里承诺的形状：4 个源、34 条候选、6 条摘要。
        self.assertEqual(len(data["source_stats"]), 4)
        self.assertEqual(data["raw_count"], 34)
        self.assertEqual(len(data["items"]), 6)

    def test_runlog_snapshot_covers_actions_and_has_one_failure(self):
        path = os.path.join(ROOT, "demo", "snapshot", "runlog.jsonl")
        with open(path, "r", encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]

        actions = {row["action"] for row in rows}
        self.assertTrue({"diagnose", "match", "questions", "evaluate"} <= actions)
        self.assertEqual(sum(1 for row in rows if not row["ok"]), 1)
        self.assertEqual(sum(1 for row in rows if row["cache_hit"]), 1)
        self.assertTrue(8 <= len(rows) <= 10)


class TestDemoBanner(unittest.TestCase):
    BANNER = "演示模式：抓取和筛选用的是预先存好的样例；自查与工单是真跑"

    def test_banner_and_title_only_in_demo_mode(self):
        client = app_module.app.test_client()

        with mock.patch.object(config, "DEMO_MODE", True):
            html = client.get("/__dev").get_data(as_text=True)
        self.assertIn(self.BANNER, html)
        self.assertIn("[演示]", html)

        with mock.patch.object(config, "DEMO_MODE", False):
            html = client.get("/__dev").get_data(as_text=True)
        self.assertNotIn(self.BANNER, html)
        self.assertNotIn("[演示]", html)

    def test_demo_script_page_only_in_demo_mode(self):
        client = app_module.app.test_client()
        with mock.patch.object(config, "DEMO_MODE", True):
            response = client.get("/__dev/demo")
            html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("第 1 步（0:00）", html)
        self.assertIn("第 4 步（2:00）", html)

        with mock.patch.object(config, "DEMO_MODE", False):
            self.assertEqual(client.get("/__dev/demo").status_code, 404)


if __name__ == "__main__":
    unittest.main()
