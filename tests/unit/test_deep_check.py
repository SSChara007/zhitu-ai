# -*- coding: utf-8 -*-
"""完整自检（含单元测试）的路由与控制台行为。

为什么要单独测：这六项里"跑单元测试"是唯一会让页面等 8-9 秒的动作，
一旦接线错了（比如每次都跑、或结果不缓存），日常使用会立刻变慢；
接不上，又会出现"四个绿勾被当成测试也过了"的误导。
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402


class DeepCheckRouteTest(unittest.TestCase):
    def test_dev_off_returns_404(self):
        import subprocess
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "r = c.post('/__dev/daily/deep')\n"
            "print(r.status_code)\n"
        )
        env = dict(os.environ)
        env["ZT_DEV"] = ""
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(Path(__file__).resolve().parents[2]),
            env=env,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip().split()[-1], "404")

    def test_deep_run_runs_health_and_caches(self):
        """点一次完整自检 → 结果进缓存 → 页面显示"跑过"与耗时。"""
        if not config.DEV_MODE:
            self.skipTest("需要 ZT_DEV=1 才能注册 /__dev 路由")
        import app
        from web import opc as opc_module

        # 不让"完整自检"在测试里真的去跑一遍测试套件（会递归、要 5 分钟）。
        # 这个开关也让"只想快速看仓库健康"的场景受益。
        os.environ["ZT_FAST_HEALTH"] = "1"
        self.addCleanup(os.environ.pop, "ZT_FAST_HEALTH", None)

        with opc_module._DEEP_LOCK:
            opc_module._DEEP_RUN = None

        c = app.app.test_client()
        page = c.get("/__dev/daily").get_data(as_text=True)
        self.assertIn("还没有跑过完整自检", page)
        self.assertIn("不包含单元测试", page)

        resp = c.post("/__dev/daily/deep", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("跑过", html)          # 显示"某时间跑过"
        self.assertIn("单元测试", html)

        with opc_module._DEEP_LOCK:
            cached = opc_module._DEEP_RUN
        self.assertIsNotNone(cached)
        self.assertIn("repo_health", cached["run"]["results"])
        self.assertGreater(cached["elapsed_s"], 0)


if __name__ == "__main__":
    unittest.main()
