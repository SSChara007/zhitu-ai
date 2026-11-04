# -*- coding: utf-8 -*-
"""回归：导航分隔 + 两处互相跳转。

导航不再给每组起名字（"用户用得怎么样"这类描述冗余且占位），改成两道竖杠；
但"收件箱是流水线的输入"这层关系不能丢，靠两页互相给入口来体现：
- 自检流程页：③ 自查读到的 N 条来自用户反馈 → 去收件箱
- 收件箱：看上次工单 →
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _dev_pages(paths, seed=True):
    """控制台页面只在 --dev 注册，开子进程取 HTML。"""
    code = (
        "import sys, json\n"
        "sys.path.insert(0, %r)\n"
        "import app as m\n"
        "from store import feedback\n"
        "row = feedback.create('bug', '按钮卡住', '点了没反应')\n"
        "feedback.mark_analyzed(row['id'], '阻塞', '主流程卡死')\n"
        "c = m.app.test_client()\n"
        "out = {}\n"
        "for p in %r:\n"
        "    out[p] = c.get(p).get_data(as_text=True)\n"
        "print(json.dumps(out))\n"
    ) % (str(ROOT), list(paths))

    env = dict(os.environ)
    env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_cross_")})
    env["USERPROFILE"] = env["ZT_DATA_DIR"]
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=180)
    assert proc.returncode == 0, proc.stderr[-800:]
    import json

    return json.loads(proc.stdout.strip().splitlines()[-1])


class NavSeparatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = _dev_pages(["/__dev"])

    def test_group_labels_are_gone(self):
        html = self.pages["/__dev"]
        for label in ("用户用得怎么样", "它自己做了什么", "内容与质量"):
            self.assertNotIn(label, html, f"分组说明应该删掉：{label}")

    def test_two_separators_between_three_groups(self):
        html = self.pages["/__dev"]
        self.assertEqual(html.count("dev-nav-sep"), 2, "三组之间正好两道竖杠")


class CrossLinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = _dev_pages(["/__dev/pipeline", "/__dev/feedback"])

    def test_pipeline_tells_how_many_came_from_feedback(self):
        html = self.pages["/__dev/pipeline"]
        self.assertIn("来自用户反馈", html)
        self.assertIn("去收件箱", html)

    def test_inbox_links_back_to_the_work_order(self):
        html = self.pages["/__dev/feedback"]
        self.assertIn("看上次工单", html)

    def test_pipeline_does_not_hide_the_inbox(self):
        """收件箱仍然是顶层页签，没有因为加跳转就被埋到流水线里。"""
        html = self.pages["/__dev/pipeline"]
        self.assertIn("用户反馈", html, "导航里要能看到收件箱入口")


if __name__ == "__main__":
    unittest.main()
