# -*- coding: utf-8 -*-
"""回归：首屏的「它自己做了什么」和诊断页的「它凭什么」。

两条底线：
1. 数字全部来自磁盘上的真实记录；一点记录都没有时**整块不渲染**，绝不写 0 或假数；
2. 可解释性出现在结果页，而不是藏在设置页。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_selfwork_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old


class SummaryTest(_Base):
    def test_nothing_recorded_means_no_strip(self):
        from services import selfwork

        self.assertIsNone(selfwork.summary())

    def test_counts_come_from_files(self):
        from services import selfwork
        from store import feedback, paths
        from services import workplan

        feedback.create("bug", "按钮卡住", "点了没反应")
        row = feedback.create("bug", "字太小", "看不清")
        feedback.set_status(row["id"], "已修复")

        run = workplan.run_all(root=ROOT)
        os.makedirs(paths.reports_dir(), exist_ok=True)
        with open(os.path.join(paths.reports_dir(), "workplan_20261104.md"), "w", encoding="utf-8") as f:
            f.write(workplan.render_markdown(run))

        summary = selfwork.summary()
        self.assertIsNotNone(summary)
        self.assertEqual(summary["runs"], 1)
        self.assertEqual(summary["feedback"], 2)
        self.assertEqual(summary["fixed"], 1)
        self.assertGreaterEqual(summary["todo"], 1, "待办条数必须从工单表里数出来")

    def test_todo_does_not_count_checker_rows(self):
        """检查器表格和待办表格都是 markdown 表，只能数后者。"""
        from services import selfwork
        from store import paths

        os.makedirs(paths.reports_dir(), exist_ok=True)
        path = os.path.join(paths.reports_dir(), "workplan_20261104.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "# 工单\n\n## 检查器\n\n| 检查器 | 状态 | 问题数 |\n|---|---|---|\n"
                "| 文档过时 | ⚠️ | 2 |\n\n"
                "## 要动手的事（按重要性排）\n\n| # | 先做哪个 | 要做的事 |\n|---|---|---|\n"
                "| 1 | P0 | 甲 |\n| 2 | P1 | 乙 |\n\n"
                "## 行业动态\n\n| 标题 |\n|---|\n| 某条 |\n"
            )
        self.assertEqual(selfwork._count_rows(path), 2)


class HomePageTest(_Base):
    def test_strip_hidden_when_nothing_recorded(self):
        import app as m

        html = m.app.test_client().get("/").get_data(as_text=True)
        self.assertNotIn('class="selfwork"', html, "没有记录时不该出现数字条")

    def test_strip_renders_with_records(self):
        import re

        from store import feedback, paths
        from services import workplan

        feedback.create("bug", "按钮卡住", "点了没反应")
        run = workplan.run_all(root=ROOT)
        os.makedirs(paths.reports_dir(), exist_ok=True)
        with open(os.path.join(paths.reports_dir(), "workplan_20261104.md"), "w", encoding="utf-8") as f:
            f.write(workplan.render_markdown(run))

        import app as m

        html = m.app.test_client().get("/").get_data(as_text=True)
        self.assertIn('class="selfwork"', html)
        self.assertIn("次自检", html)
        self.assertIn("条反馈", html)


class DiagnosisBasisTest(_Base):
    def test_route_passes_kb_hits(self):
        src = (ROOT / "web" / "flow.py").read_text(encoding="utf-8")
        self.assertIn('search_preview("pitfalls"', src, "诊断页要拿简历去检索知识库")
        self.assertIn("kb_hits=kb_hits", src)

    def test_template_shows_basis_and_source(self):
        html = (ROOT / "templates" / "diagnosis.html").read_text(encoding="utf-8")
        self.assertIn("条判断依据", html)
        self.assertIn("我的知识库", html, "要指明这些依据来自哪里")

    def test_hidden_when_no_hits(self):
        import app as m

        diag = {"score": 60, "summary": "还行", "issues": []}
        with m.app.test_request_context("/resume/diagnosis"):
            html = m.render_template("diagnosis.html", diagnosis=diag, elapsed=1.0, kb_hits=[])
        self.assertNotIn("条判断依据", html, "没命中就不要显示那块")


if __name__ == "__main__":
    unittest.main()
