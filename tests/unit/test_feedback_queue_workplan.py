# -*- coding: utf-8 -*-
"""回归：反馈怎么进工单。

两条路：
A 单条「写进工单」——bug 和建议都能排，P0/P1 按种类分；
B 一键「把判为『做』的建议写进工单」——观望和不做不该被这个按钮带进去。

另外：阻塞 bug 本来就自动进工单，被手动再排一次不能出现两条。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_queue_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _titles(self):
        from services import workplan

        run = workplan.run_all(root=Path(ROOT))
        return [(x["title"], x["priority"]) for x in run["merged"]
                if "用户" in x["title"]]


class QueueBugTest(_Base):
    def test_queued_bug_enters_with_p0(self):
        from store import feedback

        row = feedback.create("bug", "按钮卡住", "点了没反应")
        feedback.queue_for_workplan(row["id"])
        rows = self._titles()
        self.assertEqual(len(rows), 1)
        self.assertIn("用户报的问题", rows[0][0])
        self.assertEqual(rows[0][1], "P0")

    def test_unqueue_removes_it(self):
        from store import feedback

        row = feedback.create("bug", "按钮卡住", "点了没反应")
        feedback.queue_for_workplan(row["id"])
        self.assertEqual(len(self._titles()), 1)
        feedback.unqueue(row["id"])
        self.assertEqual(self._titles(), [])


class QueueIdeaTest(_Base):
    def test_queued_idea_enters_with_p1(self):
        from store import feedback

        row = feedback.create("idea", "想导出一张图", "报告太长")
        feedback.queue_for_workplan(row["id"])
        rows = self._titles()
        self.assertEqual(len(rows), 1)
        self.assertIn("用户建议", rows[0][0])
        self.assertEqual(rows[0][1], "P1")

    def test_suggestion_never_enters_by_itself(self):
        """建议不会自动进工单——只有手动排入或判为阻塞才进。"""
        from store import feedback

        row = feedback.create("idea", "想导出一张图", "报告太长")
        feedback.mark_reviewed(row["id"], verdict="做", why="值得做", effort="3 小时")
        self.assertEqual(self._titles(), [], "判为「做」也不该自动进，必须手动排")


class NoDuplicateTest(_Base):
    def test_blocking_bug_queued_twice_appears_once(self):
        from store import feedback

        row = feedback.create("bug", "主流程卡死", "点不动")
        feedback.mark_analyzed(row["id"], "阻塞", "走不下去")
        feedback.queue_for_workplan(row["id"])
        rows = self._titles()
        self.assertEqual(len(rows), 1, "同一条不能既当阻塞又当队列各列一次")


class BulkQueueRouteTest(unittest.TestCase):
    """B 按钮：只收 verdict == 做。开子进程跑（控制台路由要 --dev）。"""

    SCRIPT = r"""
import json, sys
sys.path.insert(0, %(root)r)
import config
config.DEV_MODE = True
import app as m
from store import feedback

do_row = feedback.create("idea", "值得做的", "成本低收益明确")
feedback.mark_reviewed(do_row["id"], verdict="做", why="ok", effort="2 小时")
maybe = feedback.create("idea", "观望的", "方向对但太笼统")
feedback.mark_reviewed(maybe["id"], verdict="观望", why="拿不准")
skip = feedback.create("idea", "不做的", "与定位冲突")
feedback.mark_reviewed(skip["id"], verdict="不做", why="冲突")

body = m.app.test_client().post("/__dev/feedback/queue-verdicts",
                                follow_redirects=True).get_data(as_text=True)
rows = feedback.list_items()
queued = [r["title"] for r in rows if r.get("queued_at")]
print(json.dumps({"queued": queued, "flash": "已把" in body}, ensure_ascii=False))
"""

    def test_only_do_verdicts_are_queued(self):
        import json
        import subprocess

        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_bulk_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", self.SCRIPT % {"root": str(ROOT)}],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(got["queued"], ["值得做的"], "只有判为「做」的能进")
        self.assertTrue(got["flash"])


class InboxShowsQueueStateTest(unittest.TestCase):
    def test_buttons_and_badge_render(self):
        import subprocess

        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "import app as m\n"
            "from store import feedback\n"
            "row = feedback.create('idea', '想导出一张图', '报告太长')\n"
            "feedback.queue_for_workplan(row['id'])\n"
            # 再放一条没排队的：按钮才有对象可比对
            "feedback.create('idea', '还没排的建议', '另一个想法')\n"
            "print(m.app.test_client().get('/__dev/feedback').get_data(as_text=True))\n" % str(ROOT)
        )
        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_inbox_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        html = proc.stdout
        self.assertIn("已写入工单", html)
        self.assertIn("移出工单", html)
        self.assertIn("写进工单", html)


if __name__ == "__main__":
    unittest.main()
