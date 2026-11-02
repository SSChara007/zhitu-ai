# -*- coding: utf-8 -*-
"""迭代流水线运行状态机的测试。

重点：
- start_run 不阻塞请求；后台线程里 ①② 与 ③ 真并行，④ 等两边都结束；
- 采集失败/模型降级/检查器出错/工单写盘失败 四类失败语义不能互相污染；
- 页面首屏 SVG 有 data-stage / data-role，且「两条线汇入工单」的结构不回退。

全部离线：抓取、模型、检查器、工单落盘全部 mock 或写临时目录。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from xml.etree import ElementTree

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import web.opc  # noqa: E402
from services import intel as intel_service  # noqa: E402
from services import pipeline_run  # noqa: E402
from services import viz as viz_service  # noqa: E402


def _ensure_dev_routes():
    """补注册开发者路由；Flask 处理过请求后不能再加，必须在 import 期做。"""
    if "dev_pipeline_home" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_ensure_dev_routes()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ok_stage(headline: str = "完成", detail: str = "", **extra) -> dict:
    return {"headline": headline, "detail": detail, **extra}


class PipelineRunTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_pipeline_run_")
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
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()
        pipeline_run.reset()
        self.client = app_module.app.test_client()

    def tearDown(self):
        pipeline_run.wait_idle(5)
        pipeline_run.reset()
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 小工具 ----------

    @staticmethod
    def _patches(*names):
        """给四个阶段套默认成功桩，测试只覆盖自己关心的那一个。"""
        defaults = {
            "_stage_collect": mock.Mock(return_value=_ok_stage("4 个源 · 34 条")),
            "_stage_filter": mock.Mock(return_value=_ok_stage("最终 6 条")),
            "_stage_selfcheck": mock.Mock(
                return_value=_ok_stage(
                    "四个检查器 · 问题 0 条",
                    "四个检查器正常",
                    run={"generated_at": _now(), "results": {}, "merged": []},
                )
            ),
            "_stage_ticket": mock.Mock(
                return_value={
                    "headline": "行动 0 条 + 情报 0 条",
                    "detail": "workplan_test.md",
                    "file": "workplan_test.md",
                    "actions": 0,
                    "intel": 0,
                    "generated_at": _now(),
                }
            ),
        }
        return {
            name: mock.patch.object(pipeline_run, name, defaults[name])
            for name in defaults
        }

    def _run_with(self, real=(), **overrides):
        """按名字覆盖阶段实现并跑完一次，返回最终 status。

        real 里的阶段不套默认成功桩，用来验证真实实现（采集/筛选/工单落盘）。
        """
        force = overrides.pop("force", True)
        patches = self._patches()
        for name in real:
            patches.pop(name, None)
        for name, value in overrides.items():
            patches[name] = mock.patch.object(pipeline_run, name, value)
        for patch in patches.values():
            patch.start()
        try:
            run_id = pipeline_run.start_run(force=force)
            self.assertTrue(run_id)
            self.assertTrue(pipeline_run.wait_idle(8), "后台运行应当结束")
        finally:
            for patch in patches.values():
                patch.stop()
        return pipeline_run.status()

    # ---------- 1. 立即返回 ----------

    def test_start_run_returns_without_waiting_for_pipeline(self):
        entered = threading.Event()

        def slow_collect(force):
            entered.set()
            time.sleep(0.6)
            return _ok_stage("完成")

        patches = self._patches()
        patches["_stage_collect"] = mock.patch.object(
            pipeline_run, "_stage_collect", side_effect=slow_collect
        )
        for patch in patches.values():
            patch.start()
        try:
            started = time.perf_counter()
            run_id = pipeline_run.start_run(force=True)
            elapsed = time.perf_counter() - started
            self.assertTrue(run_id)
            self.assertLess(elapsed, 0.2, "start_run 不能在请求线程里等流水线跑完")
            self.assertTrue(entered.wait(1), "后台线程应已开始执行")
            self.assertTrue(pipeline_run.status()["running"])
            self.assertTrue(pipeline_run.wait_idle(5))
        finally:
            for patch in patches.values():
                patch.stop()

    # ---------- 2. 顺序与并行 ----------

    def test_collect_then_filter_and_selfcheck_runs_in_parallel(self):
        def collect(force):
            time.sleep(0.08)
            return _ok_stage("4 个源 · 34 条", "4 个源")

        def filter_stage(collected):
            time.sleep(0.25)
            return _ok_stage("最终 6 条", "候选 8 → 送模型 8 → 最终 6")

        def selfcheck():
            time.sleep(0.15)
            return _ok_stage(
                "四个检查器 · 问题 0 条",
                "四个检查器正常",
                run={"generated_at": _now(), "results": {}, "merged": []},
            )

        status = self._run_with(
            _stage_collect=collect,
            _stage_filter=filter_stage,
            _stage_selfcheck=selfcheck,
        )

        self.assertEqual(
            {key: stage["state"] for key, stage in status["stages"].items()},
            {key: "done" for key in pipeline_run.STAGES},
        )
        history = status["history"]
        order = {
            (event["stage"], event["state"]): index
            for index, event in enumerate(history)
        }
        # ① 必须先 done，② 才允许 running。
        self.assertLess(
            order[("collect", "done")], order[("filter", "running")]
        )
        # ③ 在 ② 结束前已经开跑：这是「两条分支真并行」的直接证据。
        self.assertLess(order[("selfcheck", "running")], order[("filter", "done")])
        self.assertLess(
            status["stages"]["selfcheck"]["started_ts"],
            status["stages"]["filter"]["finished_ts"],
        )
        # ④ 必须等两条分支都 done 之后才开始。
        self.assertGreater(order[("ticket", "running")], order[("filter", "done")])
        self.assertGreater(order[("ticket", "running")], order[("selfcheck", "done")])

    # ---------- 3. 分支 A 失败，另一条与工单继续 ----------

    def test_collect_failure_does_not_stop_selfcheck_or_ticket(self):
        def collect(force):
            raise RuntimeError("模拟断网")

        def filter_stage(collected):
            raise RuntimeError("上游采集失败")

        def selfcheck():
            return _ok_stage(
                "四个检查器 · 问题 0 条",
                "四个检查器正常",
                run={"generated_at": _now(), "results": {}, "merged": []},
            )

        # ticket 用真实实现：验证「缺一条来源也照样写出一张工单」。
        status = self._run_with(
            real=("_stage_ticket",),
            _stage_collect=collect,
            _stage_filter=filter_stage,
            _stage_selfcheck=selfcheck,
        )

        self.assertEqual(status["stages"]["collect"]["state"], "failed")
        self.assertEqual(status["stages"]["selfcheck"]["state"], "done")
        self.assertEqual(status["stages"]["ticket"]["state"], "done")
        self.assertTrue(status["ticket"]["file"])
        self.assertTrue(
            os.path.isfile(os.path.join(self.reports, status["ticket"]["file"]))
        )

    # ---------- 4. 全部源失败 ----------

    def test_all_sources_failed_marks_collect_failed_with_zero_source_detail(self):
        fetched = {
            "fetched_at": _now(),
            "mode": "live",
            "sources": [
                {"name": "A", "url": "https://a.example/feed", "ok": False, "count": 0, "error": "timeout"},
                {"name": "B", "url": "https://b.example/feed", "ok": False, "count": 0, "error": "404"},
            ],
            "items": [],
        }

        with mock.patch.object(intel_service, "fetch_all", return_value=fetched):
            status = self._run_with(real=("_stage_collect", "_stage_filter"))

        self.assertEqual(status["stages"]["collect"]["state"], "failed")
        self.assertEqual(status["stages"]["filter"]["state"], "failed", "上游没产出时不能假装筛选成功")
        self.assertIn("0 个源", status["stages"]["collect"]["detail"])
        self.assertEqual(status["stages"]["selfcheck"]["state"], "done")
        self.assertEqual(status["stages"]["ticket"]["state"], "done")
        # 失败节点还要保留具体原因，页面才能说清是断网还是源坏了。
        self.assertIn("timeout", status["stages"]["collect"]["error"])

    # ---------- 5. 模型失败但规则降级 ----------

    def test_model_failure_keeps_filter_done_with_rule_fallback(self):
        fetched = {
            "fetched_at": _now(),
            "mode": "live",
            "sources": [{"name": "A", "ok": True, "count": 1, "error": ""}],
            "items": [
                {
                    "title": "面试 简历 求职 技巧",
                    "link": "https://example.com/intel/1",
                    "source": "A",
                    "summary": "实习 招聘",
                }
            ],
        }

        with mock.patch.object(intel_service, "fetch_all", return_value=fetched), \
                mock.patch.object(intel_service, "summarize", return_value=([], "模型超时")):
            status = self._run_with(real=("_stage_collect", "_stage_filter"))

        self.assertEqual(status["stages"]["filter"]["state"], "done")
        self.assertIn("规则", status["stages"]["filter"]["detail"])
        self.assertEqual(status["stages"]["filter"]["headline"], "最终 1 条")

        cache_path = os.path.join(self.tmp, "intel_cache.json")
        with open(cache_path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        self.assertEqual(payload["mode"], "fallback")
        self.assertEqual(len(payload["items"]), 1)
        self.assertEqual(payload["items"][0]["why"], "")

    # ---------- 6. 只有工单写盘失败 ----------

    def test_ticket_write_failure_does_not_corrupt_other_nodes(self):
        def explode(run):
            raise OSError("disk full")

        with mock.patch.object(pipeline_run, "write_workplan", side_effect=explode):
            status = self._run_with(real=("_stage_ticket",))

        self.assertEqual(status["stages"]["ticket"]["state"], "failed")
        self.assertIn("OSError", status["stages"]["ticket"]["error"])
        self.assertEqual(status["stages"]["collect"]["state"], "done")
        self.assertEqual(status["stages"]["filter"]["state"], "done")
        self.assertEqual(status["stages"]["selfcheck"]["state"], "done")
        self.assertEqual(status["stages"]["selfcheck"]["detail"], "四个检查器正常")

    # ---------- 7. 轮询接口 ----------

    def test_status_endpoint_returns_four_stages_and_ticket(self):
        response = self.client.get("/__dev/pipeline/status")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(set(payload["stages"]), set(pipeline_run.STAGES))
        for key in pipeline_run.STAGES:
            stage = payload["stages"][key]
            for field in ("state", "elapsed_s", "detail", "error"):
                self.assertIn(field, stage)
        self.assertIn("ticket", payload)
        for field in ("state", "file", "actions", "intel", "generated_at"):
            self.assertIn(field, payload["ticket"])

    # ---------- 8. dev 关闭 ----------

    def test_all_pipeline_routes_are_404_when_dev_is_off(self):
        tmp = tempfile.mkdtemp(prefix="zhitu_pipeline_run_off_")
        try:
            code = (
                "import app\n"
                "c = app.app.test_client()\n"
                "print(c.get('/__dev/pipeline').status_code)\n"
                "print(c.get('/__dev/pipeline/status').status_code)\n"
                "print(c.post('/__dev/pipeline/run').status_code)\n"
            )
            env = os.environ.copy()
            env["ZT_DEV"] = "0"
            env["ZT_HEADLESS"] = "1"
            env["ZT_INTEL_AUTOFETCH"] = "0"
            env["ZT_DATA_DIR"] = tmp
            out = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            lines = [line for line in out.stdout.splitlines() if line.strip()]
            self.assertEqual(lines, ["404", "404", "404"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------- 9/10. SVG 结构 ----------

    @staticmethod
    def _svg_root(html: str) -> ElementTree.Element:
        match = re.search(r"<svg\b.*?</svg>", html, re.S)
        assert match, "页面里应有内联 SVG"
        return ElementTree.fromstring(match.group(0))

    def test_svg_nodes_expose_stage_state_and_roles(self):
        graph = viz_service.pipeline_graph(web.opc._pipeline_overview())
        root = ElementTree.fromstring(graph)
        nodes = [element for element in root.iter() if element.get("data-stage")]
        self.assertEqual(
            {element.get("data-stage") for element in nodes},
            set(pipeline_run.STAGES),
        )
        for node in nodes:
            self.assertTrue(node.get("class", "").startswith("pipe-node"))
            self.assertRegex(node.get("class", ""), r"\bst-(idle|running|done|failed)\b")

        ticket = next(
            element for element in nodes if element.get("data-stage") == "ticket"
        )
        for role in ("state-dot", "headline", "detail", "elapsed"):
            self.assertTrue(
                any(child.get("data-role") == role for child in ticket.iter()),
                f"工单节点缺少 data-role={role}",
            )

        # 活状态：running 节点必须是 st-running，并带耗时。
        fake_status = {
            "run_id": "20261102-120000-01",
            "stages": {
                "collect": {
                    "state": "running",
                    "headline": "运行中…",
                    "detail": "正在抓取信息源…",
                    "elapsed_s": 1.2,
                    "error": "",
                },
                "filter": {"state": "idle", "headline": "", "detail": "", "elapsed_s": 0, "error": ""},
                "selfcheck": {"state": "done", "headline": "四个检查器 · 问题 0 条", "detail": "正常", "elapsed_s": 0.3, "error": ""},
                "ticket": {"state": "idle", "headline": "", "detail": "", "elapsed_s": 0, "error": ""},
            },
        }
        live = viz_service.pipeline_graph(web.opc._pipeline_overview(), fake_status)
        self.assertIn("st-running", live)
        self.assertIn("1.2s", live)
        self.assertIn('data-stage="ticket"', live)

    def test_two_independent_edges_still_merge_into_ticket(self):
        root = self._svg_root(
            viz_service.pipeline_graph(web.opc._pipeline_overview())
        )
        to_ticket = [
            element for element in root.iter() if element.get("data-to") == "ticket"
        ]
        self.assertEqual(
            {element.get("data-from") for element in to_ticket},
            {"filter", "selfcheck"},
        )
        to_filter = [
            element for element in root.iter() if element.get("data-to") == "filter"
        ]
        self.assertEqual(
            [(element.get("data-from"), element.get("data-to")) for element in to_filter],
            [("collect", "filter")],
        )

    # ---------- 额外：force=False 走当天缓存 ----------

    def test_force_false_uses_today_cache_without_fetching(self):
        payload = {
            "ok": True,
            "fetched_at": _now(),
            "source_stats": [
                {"name": "A", "ok": True, "count": 3, "error": ""},
            ],
            "items": [{"title": "缓存条目", "link": "https://example.com/1", "source": "A", "why": ""}],
            "error": "",
            "mode": "live",
            "raw_count": 3,
            "candidate_count": 3,
            "sent_to_model": 3,
        }
        with open(os.path.join(self.tmp, "intel_cache.json"), "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

        with mock.patch.object(
            intel_service, "fetch_all", side_effect=AssertionError("force=False 不应联网")
        ):
            patches = self._patches()
            patches.pop("_stage_collect")
            patches.pop("_stage_filter")
            for patch in patches.values():
                patch.start()
            try:
                pipeline_run.start_run(force=False)
                self.assertTrue(pipeline_run.wait_idle(5))
            finally:
                for patch in patches.values():
                    patch.stop()

        status = pipeline_run.status()
        self.assertEqual(status["stages"]["collect"]["state"], "done")
        self.assertIn("用了当天缓存", status["stages"]["collect"]["detail"])
        self.assertEqual(status["stages"]["filter"]["state"], "done")
        self.assertIn("用了当天缓存", status["stages"]["filter"]["detail"])
        self.assertEqual(status["stages"]["ticket"]["state"], "done")


if __name__ == "__main__":
    unittest.main()
