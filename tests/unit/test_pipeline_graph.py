# -*- coding: utf-8 -*-
"""迭代流水线拓扑（/__dev/pipeline）的测试。

重点不是「页面能打开」，而是：
- 四个节点的文案来自今天真实的情报缓存 / 工单 / 自查结果；
- ② 筛选与 ③ 自查是两条独立路径，都在 ④ 工单左侧汇合——以后谁把它改回
  一条直线，第 10 条测试会立刻失败；
- dev 关闭时整组路由（含新加的信息源接口）都不存在。

全部离线：情报缓存与工单数据都写临时目录，检查器只读仓库。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from xml.etree import ElementTree

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import web.opc  # noqa: E402


def _ensure_dev_routes():
    """补注册开发者路由；必须在模块 import 期（Flask 处理过请求后不能再加）。"""
    if "dev_pipeline_home" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_ensure_dev_routes()


def _today(offset: int = 0) -> str:
    return time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + offset)
    )


class PipelineTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_pipeline_")
        self._env = mock.patch.dict(
            os.environ,
            {"ZT_DATA_DIR": self.tmp, "ZT_INTEL_AUTOFETCH": "0"},
            clear=False,
        )
        self._env.start()
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()

        # 工单与完整自检都是进程内存缓存；先清空，测试结束后原样放回，
        # 避免污染同一进程里其它测试模块。
        self._old_daily = web.opc._DAILY_RUN
        self._old_deep = web.opc._DEEP_RUN
        web.opc._DAILY_RUN = None
        web.opc._DEEP_RUN = None

        self.client = app_module.app.test_client()

    def tearDown(self):
        web.opc._DAILY_RUN = self._old_daily
        web.opc._DEEP_RUN = self._old_deep
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 小工具 ----------

    def _write_intel(
        self,
        source_stats: list[dict],
        items: list[dict],
        *,
        mode: str = "live",
        raw_count: int = 0,
        candidate_count: int = 0,
        sent_to_model: int = 0,
        error: str = "",
        fetched_at: str = "",
    ) -> None:
        payload = {
            "ok": bool(items),
            "fetched_at": fetched_at or _today(),
            "source_stats": source_stats,
            "items": items,
            "error": error,
            "mode": mode,
            "raw_count": raw_count,
            "candidate_count": candidate_count,
            "sent_to_model": sent_to_model,
        }
        with open(
            os.path.join(self.tmp, "intel_cache.json"), "w", encoding="utf-8"
        ) as f:
            json.dump(payload, f, ensure_ascii=False)

    @staticmethod
    def _items(count: int) -> list[dict]:
        return [
            {
                "title": f"求职情报 {index}",
                "link": f"https://example.com/intel/{index}",
                "source": "Local",
                "why": "",
            }
            for index in range(count)
        ]

    def _page(self) -> str:
        response = self.client.get("/__dev/pipeline")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    @staticmethod
    def _svg(html: str) -> ElementTree.Element:
        match = re.search(r"<svg\b.*?</svg>", html, re.S)
        assert match, "页面里应有内联 SVG"
        return ElementTree.fromstring(match.group(0))

    @staticmethod
    def _svg_texts(root: ElementTree.Element) -> str:
        return "".join(
            "".join(element.itertext())
            for element in root.iter()
            if element.tag.endswith("text")
        )


class TestPipelinePage(PipelineTestCase):
    def test_four_nodes_and_parallel_reading_are_rendered(self):
        web.opc.warm_daily()  # 模拟 dev 启动时先跑过五个检查器
        html = self._page()
        root = self._svg(html)
        texts = self._svg_texts(root)

        for label in ("采集", "筛选", "自查", "工单"):
            self.assertIn(label, texts)
        self.assertIn("这条流水线是并行的：先采集再筛选，这条链和「自查」同时跑，最后一起交给「工单」。", html)
        self.assertIn("查看每个环节的明细", html)
        self.assertIn('href="/__dev/intel"', html)
        self.assertIn('href="/__dev/daily"', html)
        self.assertIn("未含单元测试", texts, "没跑完整自检时必须明说")

    def test_collect_node_shows_real_counts_then_failure(self):
        self._write_intel(
            [
                {"name": "A", "url": "https://a.example/feed", "ok": True, "count": 3, "error": ""},
                {"name": "B", "url": "https://b.example/feed", "ok": True, "count": 4, "error": ""},
            ],
            self._items(2),
            raw_count=7,
            candidate_count=7,
            sent_to_model=7,
        )
        texts = self._svg_texts(self._svg(self._page()))
        self.assertIn("2 个源 · 共 7 条", texts)
        self.assertIn("抓取于", texts)

        # 全部源失败：采集节点必须变红并写清原因，而不是显示「共 0 条」。
        self._write_intel(
            [
                {"name": "A", "url": "https://a.example/feed", "ok": False, "count": 0, "error": "timeout"},
                {"name": "B", "url": "https://b.example/feed", "ok": False, "count": 0, "error": "404"},
            ],
            [],
            error="所有信息源都失败了",
        )
        html = self._page()
        texts = self._svg_texts(self._svg(html))
        self.assertIn("0 / 2 个源成功", texts)
        self.assertIn("所有信息源都没抓到（见行业动态页的具体错误）", texts)
        self.assertIn('data-level="bad"', html)

    def test_fallback_mode_marks_filter_node_as_rule_based(self):
        self._write_intel(
            [{"name": "A", "url": "https://a.example/feed", "ok": True, "count": 8, "error": ""}],
            self._items(6),
            mode="fallback",
            raw_count=8,
            candidate_count=8,
            sent_to_model=8,
            error="模型失败",
        )
        html = self._page()
        texts = self._svg_texts(self._svg(html))
        self.assertIn("模式：规则降级", texts)
        self.assertIn("规则挑的", texts)
        self.assertIn("候选 8 → 送模型 8 → 最终 6", texts)
        self.assertIn('data-node="filter" data-level="warn"', html)

    def test_selfcheck_uses_daily_run_and_mentions_deep_result(self):
        # 真有工单缓存（跑的是四个只读检查器，不联网）。
        web.opc.warm_daily()
        texts = self._svg_texts(self._svg(self._page()))
        self.assertIn("五个检查器 · 问题", texts)
        self.assertIn("未含单元测试", texts)
        self.assertIn("行动", texts)
        self.assertIn("最后生成", texts)

        # 模拟点过「完整自检」且单元测试通过。
        web.opc._DEEP_RUN = {
            "run": {"results": {"repo_health": {"ok": True, "items": []}}},
            "elapsed_s": 1.0,
            "at": _today(),
        }
        texts = self._svg_texts(self._svg(self._page()))
        self.assertIn("含单元测试 · 通过", texts)

        # 单元测试失败：自查节点必须变红。
        web.opc._DEEP_RUN = {
            "run": {
                "results": {
                    "repo_health": {
                        "ok": True,
                        "items": [{"title": "单元测试没有全过", "detail": "x"}],
                    }
                }
            },
            "elapsed_s": 1.0,
            "at": _today(),
        }
        html = self._page()
        self.assertIn("含单元测试 · 没通过", self._svg_texts(self._svg(html)))
        self.assertIn('data-node="selfcheck" data-level="bad"', html)

    def test_selfcheck_skipped_deep_result_is_not_green(self):
        """完整自检没跑测试时只能写「未跑」，不能沿用「通过」。"""
        web.opc.warm_daily()
        web.opc._DEEP_RUN = {
            "run": {
                "results": {
                    "repo_health": {
                        "ok": True,
                        "items": [],
                        "skipped": "本次没跑单元测试",
                    }
                }
            },
            "elapsed_s": 1.0,
            "at": _today(),
        }
        html = self._page()
        self.assertIn("含单元测试 · 未跑", self._svg_texts(self._svg(html)))
        self.assertIn('data-node="selfcheck" data-level="warn"', html)

    def test_selfcheck_all_checkers_error_is_bad(self):
        run = {
            "generated_at": _today(),
            "results": {
                "docs_stale": {"ok": False, "error": "boom", "items": []},
                "slow_calls": {"ok": False, "error": "boom", "items": []},
            },
        }
        panel = web.opc._pipeline_selfcheck(run, None)
        self.assertEqual(panel["level"], "bad")
        self.assertIn("全部检查器出错", panel["note"])
        self.assertNotIn("无问题", panel["headline"])

    def test_two_independent_edges_merge_into_ticket(self):
        """防止以后把拓扑改回一条直线。

        ② 筛选与 ③ 自查各自是一条带 data-from 的独立 path，且都指向 ticket；
        汇合点本身也有独立元素，不再是一条从 ① 贯通到 ④ 的链。
        """
        root = self._svg(self._page())
        to_ticket = [
            element
            for element in root.iter()
            if element.get("data-to") == "ticket"
        ]
        self.assertGreaterEqual(len(to_ticket), 2, "工单节点至少要有两条汇入连线")
        self.assertEqual(
            {element.get("data-from") for element in to_ticket},
            {"filter", "selfcheck"},
        )
        # ① → ② 仍然只有一条实线箭头；③ 不能从 ① 串下来。
        to_filter = [
            element
            for element in root.iter()
            if element.get("data-to") == "filter"
        ]
        self.assertEqual(
            [(element.get("data-from"), element.get("data-to")) for element in to_filter],
            [("collect", "filter")],
        )
        merges = [
            element
            for element in root.iter()
            if element.get("class") == "pipe-merge"
        ]
        self.assertEqual(len(merges), 1, "两条线必须走到同一个汇合点")


class TestPipelineDevOff(unittest.TestCase):
    def test_pipeline_and_source_routes_are_404(self):
        tmp = tempfile.mkdtemp(prefix="zhitu_pipeline_off_")
        try:
            code = (
                "import app\n"
                "c = app.app.test_client()\n"
                "print(c.get('/__dev/pipeline').status_code)\n"
                "for p in ('/__dev/intel/source/add', '/__dev/intel/source/delete',\n"
                "          '/__dev/intel/source/test', '/__dev/intel/source/reset'):\n"
                "    print(c.post(p).status_code)\n"
            )
            env = os.environ.copy()
            env.pop("ZT_DEV", None)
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
            self.assertEqual(lines, ["404", "404", "404", "404", "404"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
