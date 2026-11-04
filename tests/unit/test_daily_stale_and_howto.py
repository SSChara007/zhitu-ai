# -*- coding: utf-8 -*-
"""回归：每日工单要能看出来"排队了但还没进单"，并且告诉人怎么开工。

作者实测发现两件事：
1. 在收件箱点了「写进工单」，工单页看起来没变化——因为工单是上一次跑出来的快照，
   排队不会自动重算。页面必须自己说出来，并给重新生成的按钮。
2. 工单页只给结论，没给"从哪下手"：挑哪条、改哪里、怎么验证、改完做什么。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _py(code: str) -> str:
    """在 --dev 环境下跑一段脚本，返回 stdout。"""
    env = dict(os.environ)
    env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_daily_")})
    env["USERPROFILE"] = env["ZT_DATA_DIR"]
    proc = subprocess.run([sys.executable, "-c", "import sys\nsys.path.insert(0, %r)\n" % str(ROOT) + code],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, timeout=180)
    assert proc.returncode == 0, proc.stderr[-800:]
    return proc.stdout


class StaleRunTest(unittest.TestCase):
    def test_queued_item_missing_from_current_run_is_detected(self):
        out = _py(
            "import web.opc as opc\n"
            "from store import feedback\n"
            "run = opc._current_daily()\n"
            "row = feedback.create('idea', '新排入的建议', '还没进工单')\n"
            "feedback.queue_for_workplan(row['id'])\n"
            "stale = opc._queued_not_in_run(run)\n"
            "print('COUNT', len(stale))\n"
            "print('TITLE', stale[0]['title'] if stale else '-')\n"
        )
        self.assertIn("COUNT 1", out)
        self.assertIn("TITLE 新排入的建议", out)

    def test_item_already_in_run_is_not_reported(self):
        out = _py(
            "import web.opc as opc\n"
            "from store import feedback\n"
            "run = opc._current_daily()\n"
            "row = feedback.create('idea', '已进单的建议', '这次应该在单子里')\n"
            "feedback.queue_for_workplan(row['id'])\n"
            "run2 = opc._current_daily() if False else run\n"
            "import services.workplan as wp\n"
            "fresh = wp.run_all(root=__import__('pathlib').Path(%r))\n"
            "print('COUNT', len(opc._queued_not_in_run(fresh)))\n" % str(ROOT)
        )
        self.assertIn("COUNT 0", out)


class DailyPageContentTest(unittest.TestCase):
    def test_howto_and_stale_block_exist_in_template(self):
        html = (ROOT / "templates" / "opc_daily.html").read_text(encoding="utf-8")
        self.assertIn("怎么开工", html)
        self.assertIn("还没进这份单子", html)
        self.assertIn("重新生成工单", html)

    def test_howto_mentions_the_four_steps(self):
        html = (ROOT / "templates" / "opc_daily.html").read_text(encoding="utf-8")
        for step in ("挑一条", "改哪个文件", "怎么自己验证", "已修复"):
            self.assertIn(step, html, f"开工指引缺少：{step}")

    def test_page_renders_howto(self):
        out = _py(
            "import app as m\n"
            "print(m.app.test_client().get('/__dev/daily').get_data(as_text=True))\n"
        )
        self.assertIn("怎么开工", out)


if __name__ == "__main__":
    unittest.main()
