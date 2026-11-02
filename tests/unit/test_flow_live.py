# -*- coding: utf-8 -*-
"""产品链路页的自动刷新接口与未归类调用。

为什么用真实 Flask 路由 + 临时 runlog：
- 这页的价值在于“另一标签页刚跑完，这边 3 秒内自己亮”，数据必须真的来自
  今日账本（含演示快照），只测纯函数会漏掉路由读错目录/字段名漂移。
- 账本写到临时 ZT_DATA_DIR，不碰本机真实记录。

dev 关闭时 404 在同一个进程里验证：路由虽然被测试补注册了，但接口自己
守了 config.DEV_MODE，不会在关闭状态下读账本。
"""
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import web.opc  # noqa: E402
from services import runlog  # noqa: E402

NODE_KEYS = ("upload", "extract", "diagnose", "match", "questions", "evaluate", "optimize")


def _ensure_dev_routes():
    """测试进程通常以 DEV_MODE=0 导入 app；补注册一次开发者路由。

    与 test_opc_extra / test_demo_mode 相同的检查：已有就不重复注册。
    必须在模块 import 期完成——Flask 处理过请求后禁止再加路由。
    """
    if "dev_flow_home" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_ensure_dev_routes()


class TestFlowLiveData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_flow_live_")
        self._env = mock.patch.dict(
            os.environ, {"ZT_DATA_DIR": self.tmp}, clear=False
        )
        self._env.start()
        # 接口与 runlog 都以 DEV_MODE 为闸门；测试里显式打开。
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()
        self._demo = mock.patch.object(config, "DEMO_MODE", False)
        self._demo.start()
        self.client = app_module.app.test_client()

    def tearDown(self):
        self._demo.stop()
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record(self, action: str, *, ok: bool = True, duration_ms: int = 100) -> None:
        runlog.record(action, duration_ms=duration_ms, ok=ok)

    def _data(self) -> dict:
        resp = self.client.get("/__dev/flow/data")
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()

    # ---------- 1. 接口形状与门控 ----------

    def test_endpoint_returns_seven_nodes_when_dev_on(self):
        data = self._data()
        self.assertEqual(
            [node["key"] for node in data["nodes"]], list(NODE_KEYS)
        )
        self.assertEqual(data["today"], time.strftime("%Y-%m-%d"))
        self.assertEqual(data["total_calls"], 0)
        self.assertEqual(data["unmapped"], {"calls": 0, "actions": []})
        # 前端只截取 HH:MM:SS，接口保持秒级 ISO 形状。
        self.assertRegex(data["generated_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_endpoint_404_when_dev_off(self):
        with mock.patch.object(config, "DEV_MODE", False):
            resp = self.client.get("/__dev/flow/data")
        self.assertEqual(resp.status_code, 404)

    # ---------- 2. 聚合口径 ----------

    def test_aggregates_calls_failures_and_total(self):
        self._record("diagnose", duration_ms=100)
        self._record("diagnose", duration_ms=300)
        self._record("match", ok=False, duration_ms=200)

        data = self._data()
        nodes = {node["key"]: node for node in data["nodes"]}
        self.assertEqual(nodes["diagnose"]["calls"], 2)
        self.assertEqual(nodes["diagnose"]["failed"], 0)
        self.assertEqual(nodes["diagnose"]["avg_ms"], 200)
        self.assertEqual(nodes["match"]["calls"], 1)
        self.assertEqual(nodes["match"]["failed"], 1)
        self.assertEqual(data["total_calls"], 3)

    # ---------- 3. 未归类动作 ----------

    def test_unmapped_action_is_reported_not_dropped(self):
        self._record("llm")

        data = self._data()
        self.assertEqual(data["unmapped"]["calls"], 1)
        self.assertIn("llm", data["unmapped"]["actions"])

    # ---------- 4. 页面标记 ----------

    def test_page_marks_every_node_and_number(self):
        html = self.client.get("/__dev/flow").get_data(as_text=True)
        # 只认服务端渲染的静态节点键；脚本里的查询模板带引号拼接，不算。
        marked = re.findall(r'data-flow-node="([a-z]+)"', html)
        self.assertEqual(marked, list(NODE_KEYS))
        for role in ("calls", "avg", "failed", "updated", "unmapped", "total"):
            self.assertIn(f'data-role="{role}"', html)
        # 无 JS 也要能手动刷新；有 JS 时按 3 秒轮询并处理前后台切换。
        self.assertIn("立即刷新", html)
        self.assertIn("POLL_MS = 3000", html)
        self.assertIn("visibilitychange", html)

    # ---------- 5. 演示模式读快照 ----------
    def test_demo_mode_reads_snapshot_not_real_file(self):
        # 先往真实账本写一条；演示模式接口必须忽略它。
        self._record("diagnose", duration_ms=999)

        with mock.patch.object(config, "DEMO_MODE", True):
            data = self._data()

        nodes = {node["key"]: node for node in data["nodes"]}
        # 快照：diagnose×2、match×2、questions×2、evaluate×3，共 9 次映射内调用。
        self.assertEqual(data["total_calls"], 9)
        self.assertEqual(nodes["diagnose"]["calls"], 2)
        self.assertEqual(nodes["evaluate"]["calls"], 3)


if __name__ == "__main__":
    unittest.main()
