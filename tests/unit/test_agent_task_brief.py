# -*- coding: utf-8 -*-
"""回归：闭环的最后一段。

1. 工单能转成一份「交给 AI 的任务单」——每条带来源、改哪个文件、怎么验证；
2. 任务单不自动改代码，只写文件；
3. 过期检测要覆盖两类来源：手动的（排队）和自动的（刚被判为阻塞的 bug）。
"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_agent_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old


class BriefTest(_Base):
    def _run_with(self, item):
        return {"generated_at": "2026-11-04 21:00:00", "merged": [item]}

    def test_brief_contains_actionable_fields(self):
        from services import agent_task

        run = self._run_with({
            "title": "按钮卡住", "detail": "点了没反应", "priority": "P0",
            "files": ["app.py"], "verify": "python -m unittest", "checker_title": "用户反馈",
        })
        text = agent_task.build(run, root=str(ROOT))
        for part in ("按钮卡住", "P0", "app.py", "python -m unittest", "用户反馈", "做完之后"):
            self.assertIn(part, text, f"任务单缺少：{part}")

    def test_empty_run_makes_no_file(self):
        from services import agent_task

        self.assertEqual(agent_task.build({"merged": []}), "")
        self.assertEqual(agent_task.write({"merged": []}), "")

    def test_write_lands_in_reports_dir(self):
        from services import agent_task

        run = self._run_with({"title": "某问题", "detail": "细节", "priority": "P1",
                              "files": ["x.py"], "verify": "make test"})
        path = agent_task.write(run, root=str(ROOT))
        self.assertTrue(path and os.path.exists(path))
        self.assertIn("agent_task_", os.path.basename(path))
        self.assertTrue(path.startswith(tempfile.gettempdir()) or path.endswith(".md"))

    def test_brief_does_not_claim_to_have_fixed_anything(self):
        from services import agent_task

        run = self._run_with({"title": "某问题", "detail": "细节", "files": ["x.py"],
                              "verify": "make test"})
        text = agent_task.build(run)
        self.assertNotIn("已修复完成", text)
        self.assertIn("改完", text)


class StaleCoversBothSourcesTest(_Base):
    def test_blocking_bug_missing_from_run_is_reported(self):
        import subprocess

        code = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "import app as m\n"
            "from store import feedback\n"
            "from web import opc\n"
            "c = m.app.test_client()\n"
            "c.get('/__dev/daily')\n"
            "row = feedback.create('bug', '新判定的阻塞 bug', '主流程卡死')\n"
            "feedback.mark_analyzed(row['id'], '阻塞', '卡死')\n"
            "run = opc._current_daily()\n"
            "print('STALE', [r['title'] for r in opc._queued_not_in_run(run)])\n" % str(ROOT)
        )
        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_stale_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
        self.assertIn("新判定的阻塞 bug", proc.stdout)


class DailyButtonTest(_Base):
    def test_daily_page_has_agent_button(self):
        html = (ROOT / "templates" / "opc_daily.html").read_text(encoding="utf-8")
        self.assertIn("交给 AI", html)
        self.assertIn("dev_daily_agent", html)


if __name__ == "__main__":
    unittest.main()
