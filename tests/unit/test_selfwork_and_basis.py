# -*- coding: utf-8 -*-
"""回归：首屏不能再出现「过去 7 天它自己给自己开的活」数字条 + 诊断页的「它凭什么」。

三条底线：
1. 数字条已按用户要求从首页删除（数据其实是全量的，挂在首页就是误导），
   模板和路由里都不得再引用它；
2. 诊断页要说出「命中几条判断依据」并且「没命中就不渲染」，绝不写 0 或假数；
3. services/selfwork.py 仍在（开发者端将来要做 7 天自迭代记录时可复用），
   所以保留它的计数回归——但注意它现在**不是**按 7 天窗口统计反馈的。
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

        feedback.create("bug", "按钮卡住", "点了没反应")
        row = feedback.create("bug", "字太小", "看不清")
        feedback.set_status(row["id"], "已修复")

        # 不要拿仓库现在的状态去跑检查器：README 修好之后 docs_stale 会返回 0 条，
        # 工单里就没有待办行，这条用例才会莫名其妙挂。直接写一份固定工单。
        os.makedirs(paths.reports_dir(), exist_ok=True)
        path = os.path.join(paths.reports_dir(), "workplan_20261104.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "# 工单\n\n## 检查器\n\n| 检查器 | 状态 | 问题数 |\n|---|---|---|\n"
                "| 文档过时 | ⚠️ | 1 |\n\n"
                "## 要动手的事（按重要性排）\n\n| # | 先做哪个 | 要做的事 |\n|---|---|---|\n"
                "| 1 | P1 | 甲 |\n"
            )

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
    def test_strip_is_gone(self):
        """用户说过：首页不要这个「过去 7 天它怎么怎么样」的数字条。

        数据本身也确实是旧的（一两个月前的记录），挂在用户首页只会误导。
        """
        from store import feedback
        from store import paths
        from services import workplan

        feedback.create("bug", "按钮卡住", "点了没反应")
        run = workplan.run_all(root=ROOT)
        os.makedirs(paths.reports_dir(), exist_ok=True)
        with open(os.path.join(paths.reports_dir(), "workplan_20261104.md"), "w", encoding="utf-8") as fh:
            fh.write(workplan.render_markdown(run))

        import app as m

        html = m.app.test_client().get("/").get_data(as_text=True)
        self.assertNotIn("selfwork", html)
        self.assertNotIn("它自己给自己开的活", html)

    def test_home_has_no_selfwork_reference(self):
        """连模板和路由里都不能再引用——否则以后有人"顺手恢复"又回来了。"""
        index = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        home = (ROOT / "web" / "home.py").read_text(encoding="utf-8")
        self.assertNotIn("selfwork", index)
        self.assertNotIn("selfwork", home)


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
