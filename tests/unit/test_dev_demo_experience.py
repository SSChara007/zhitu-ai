# -*- coding: utf-8 -*-
"""回归：开发者端三处"演示会露馅"的地方。

① 流水线首屏：演示模式下必须先是灰的（第一拍就是"点一下看它从灰变绿"）；
   日常模式保留缓存颜色，但必须写明"这是缓存"。
② 演示模式下 KPI 与调用记录来自快照，页面必须标出来。
③ 演示模式总览首屏要先回答"今天查出几条、该点哪"。

注意：/__dev 路由只在 --dev 启动时注册，所以页面级断言只能开子进程跑；
进程内能测的是背后的构造函数。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import textwrap
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402


def _run_dev_page(paths: list[str]) -> dict[str, str]:
    """起一个 --dev --demo 的子进程，取几个页面的 HTML。"""
    code = textwrap.dedent(
        """
        import json, sys
        sys.path.insert(0, %r)
        import app as m
        c = m.app.test_client()
        out = {}
        for p in %r:
            out[p] = c.get(p, follow_redirects=True).get_data(as_text=True)
        sys.stdout.write(json.dumps(out))
        """
        % (str(ROOT), paths)
    )
    env = dict(os.environ)
    env["ZT_DEV"] = "1"
    env["ZT_DEMO"] = "1"
    env["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_devpage_")
    env["USERPROFILE"] = env["ZT_DATA_DIR"]
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    return json.loads(proc.stdout)


class PipelineFirstPaintTest(unittest.TestCase):
    def test_demo_mode_nodes_start_idle(self):
        with mock.patch.object(config, "DEMO_MODE", True):
            from web import opc

            overview = opc._pipeline_overview(None)
        self.assertFalse(overview["ran_today"])
        for key, node in overview["nodes"].items():
            self.assertEqual(node["level"], "idle", f"{key} 在演示模式首屏应该是灰的")
            self.assertIn("缓存", node["note"])

    def _fake_cached_run(self):
        return {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "merged": [{"title": "占位"}],
            "results": {},
            "intel": {"items": [{"title": "情报"}]},
        }

    def test_daily_mode_keeps_cached_levels(self):
        """日常模式：没 JS 也要看得到上次的真实结果（保留颜色），但标明是缓存。"""
        from web import opc

        with mock.patch.object(config, "DEMO_MODE", False), \
                mock.patch.object(opc, "_pipeline_daily", return_value=self._fake_cached_run()):
            overview = opc._pipeline_overview(None)
        levels = {k: v["level"] for k, v in overview["nodes"].items()}
        self.assertTrue(any(lvl != "idle" for lvl in levels.values()), f"日常模式应保留颜色：{levels}")
        self.assertTrue(any("以上是缓存结果" in n["note"] for n in overview["nodes"].values()))

    def test_demo_mode_would_have_hidden_that(self):
        """同一份缓存数据，演示模式下必须是灰的——这就是差别所在。"""
        from web import opc

        with mock.patch.object(config, "DEMO_MODE", True), \
                mock.patch.object(opc, "_pipeline_daily", return_value=self._fake_cached_run()):
            overview = opc._pipeline_overview(None)
        levels = {k: v["level"] for k, v in overview["nodes"].items()}
        self.assertTrue(all(lvl == "idle" for lvl in levels.values()), f"演示模式应全灰：{levels}")


class DevPagesInDemoModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = _run_dev_page(["/__dev", "/__dev/pipeline"])

    def test_pipeline_first_paint_is_grey(self):
        html = self.pages["/__dev/pipeline"]
        self.assertIn("st-idle", html)
        self.assertNotIn("pipe-node pipe-ok st-done", html, "演示模式首屏不该已经是绿的")

    def test_kpi_labelled_as_snapshot(self):
        html = self.pages["/__dev"]
        self.assertIn("来自 <strong>快照</strong>", html)
        self.assertIn("不是本次运行真实调用的", html)

    def test_demo_first_block(self):
        html = self.pages["/__dev"]
        self.assertIn("今天它自己查出来的", html)
        self.assertIn("条待办", html)
        for label in ("去看工单", "跑一次流水线", "开演自检", "演示脚本"):
            self.assertIn(label, html)


class NoFalsePassClaimTest(unittest.TestCase):
    def test_unit_card_does_not_claim_tests_passed(self):
        from services import preflight

        card = preflight.unit_tests_status(["test_a.py"], 674)
        self.assertNotIn("全部通过", card["message"])
        self.assertIn("未执行", card["message"])


if __name__ == "__main__":
    unittest.main()
