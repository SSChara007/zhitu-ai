# -*- coding: utf-8 -*-
"""回归：开发者端入口不再全是"已可用"，缓存灯给出参照，任务空状态有出口。"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _dev_pages(paths):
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
    env.update({"ZT_DEV": "1", "ZT_DEMO": "1",
                "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_entries_"),
                "PYTHONIOENCODING": "utf-8"})
    env["USERPROFILE"] = env["ZT_DATA_DIR"]
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=180)
    assert proc.returncode == 0, proc.stderr[-800:]
    return json.loads(proc.stdout)


class EntryCardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _dev_pages(["/__dev"])["/__dev"]

    def test_no_placeholder_tag(self):
        """"已可用"对十张卡是同一句废话；每张卡要给自己的数字。"""
        self.assertNotIn(">已可用<", self.html)

    def test_cards_show_real_facts(self):
        for expected in ("今天还没跑", "条", "份"):
            self.assertIn(expected, self.html)

    def test_cache_light_gives_a_rate(self):
        """只报"N 次命中"看不出好坏，要带比例。"""
        self.assertRegex(self.html, r"今日命中 \d+/\d+ 次（\d+%）")


class TasksEmptyStateTest(unittest.TestCase):
    def test_empty_state_has_a_way_out(self):
        # 任务看板并进「用户流程」后，空态出口在这一页的"正在跑的任务"下面
        html = _dev_pages(["/__dev/flow"])["/__dev/flow"]
        self.assertIn("现在没有正在跑的分析", html)
        self.assertIn("去发起一次诊断", html)


class CacheStatusUnitTest(unittest.TestCase):
    def test_rate_in_message(self):
        from services import preflight

        card = preflight.cache_status(True, calls=9, hits=1)
        self.assertEqual(card["level"], "green")
        self.assertIn("1/9", card["message"])
        self.assertIn("11%", card["message"])


if __name__ == "__main__":
    unittest.main()
