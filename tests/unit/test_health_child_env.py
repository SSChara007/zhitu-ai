# -*- coding: utf-8 -*-
"""回归：完整自检里的测试子进程不能继承开发者端开关。

真实故障：从控制台点「完整自检」，子进程继承了 ZT_DEV/ZT_DEMO，
测试套件于是在开发者端环境下又触发一次自检——递归跑到 300 秒超时，
最后报出一句"单元测试没有全过（0 条里失败 0 条）"，而测试其实根本没跑起来。
台上一按就是五分钟。
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import workplan as cli  # noqa: E402


class ChildEnvTest(unittest.TestCase):
    def test_dev_flags_are_stripped(self):
        with mock.patch.dict(os.environ, {"ZT_DEV": "1", "ZT_DEMO": "1", "ZT_OTHER": "keep"}, clear=False):
            env = cli._child_env()
        self.assertNotIn("ZT_DEV", env)
        self.assertNotIn("ZT_DEMO", env)
        self.assertEqual(env.get("ZT_OTHER"), "keep")

    def test_fast_health_always_set_for_children(self):
        """子进程跑测试时必须禁止再次触发完整自检，否则会递归。"""
        with mock.patch.dict(os.environ, {}, clear=True):
            env = cli._child_env()
        self.assertEqual(env.get("ZT_FAST_HEALTH"), "1")


if __name__ == "__main__":
    unittest.main()
