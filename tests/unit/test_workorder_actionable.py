# -*- coding: utf-8 -*-
"""回归：工单要能开工（本轮修的几处）。

1. 用户建议写清「先出方案」而不是假装有文件；阻塞问题仍保留 P0；
2. 反馈条目带上 等了多久 / 分析结论 / 工作量估计 / 预期收益 —— 反馈池里本来就有；
3. 工单里的来源标签：建议 ≠ 阻塞问题；
4. 只有 1~3 条时不再重复「今日聚焦」；说明里的检查器数量与来源措辞是对得上的。
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self._old_reports = os.environ.get("ZT_OPC_REPORTS_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_wo_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ["ZT_OPC_REPORTS_DIR"] = self.tmp

    def tearDown(self):
        for key, old in (
            ("ZT_DATA_DIR", self._old),
            ("ZT_OPC_REPORTS_DIR", self._old_reports),
        ):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(self.tmp, ignore_errors=True)


class UserReportsTest(_Base):
    def test_idea_item_is_actionable(self):
        from store import feedback
        from tools.checkers import user_reports

        row = feedback.create("idea", "知识库优化", "首页那一栏就叫知识库吧")
        feedback.update(
            row["id"],
            verdict="做",
            verdict_why="改文案成本很低",
            effort="约 2-3 小时",
            score_gain="场景适配小幅提升",
            reviewed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        feedback.queue_for_workplan(row["id"])

        items = user_reports.run(ROOT)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["priority"], "P1")
        self.assertEqual(item["checker_title"], "用户反馈 · 建议")
        self.assertTrue(
            any("先出方案" in f for f in item["files"]),
            "建议类必须写明先出方案：%r" % (item["files"],),
        )
        self.assertNotIn(
            "S-", "".join(item["files"]), "改哪个文件不能只写反馈编号"
        )
        self.assertIn("先按用户原话出方案", item["verify"])
        self.assertIn("已修复", item["verify"])
        self.assertIn("分析结论：做", item["detail"])
        self.assertIn("工作量估计", item["detail"])
        self.assertIn("预期收益", item["detail"])
        self.assertIn("提出于", item["detail"])
        self.assertIn("反馈编号", item["detail"])
        self.assertIn("手动排入于", item["detail"])

    def test_blocking_bug_stays_p0_with_its_own_label(self):
        from store import feedback
        from tools.checkers import user_reports

        row = feedback.create("bug", "点了没反应", "上传后按钮卡住")
        feedback.update(
            row["id"],
            severity="阻塞",
            reason="用户走不下去",
            analyzed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        items = user_reports.run(ROOT)
        self.assertTrue(items, "阻塞 bug 应该进工单")
        bug = next(i for i in items if i["priority"] == "P0")
        self.assertEqual(bug["checker_title"], "用户反馈 · 阻塞问题")
        self.assertTrue(any("先复现" in f or "先定位" in f for f in bug["files"]))
        self.assertIn("判定依据", bug["detail"])


class RenderMarkdownTest(unittest.TestCase):
    @staticmethod
    def _run(n=1):
        items = [
            {
                "id": f"T-{index}",
                "priority": "P1",
                "title": f"行动{index}",
                "detail": "细节",
                "files": ["a.py"],
                "verify": "python -m unittest",
                "checker": "x",
                "checker_title": "来源X",
            }
            for index in range(1, n + 1)
        ]
        return {
            "generated_at": "2026-12-31 10:00:00",
            "run_id": "r-1",
            "results": {
                "x": {"title": "检查器X", "ok": True, "items": [], "skipped": "", "elapsed_ms": 1}
            },
            "merged": items,
        }

    def test_focus_section_only_when_more_than_three(self):
        from services import workplan

        one = workplan.render_markdown(self._run(1))
        self.assertNotIn("## 今日聚焦", one, "只有 1 条时别再重复写一遍")
        four = workplan.render_markdown(self._run(4))
        self.assertIn("## 今日聚焦", four)

    def test_overview_priority_label_and_footer(self):
        from services import workplan

        text = workplan.render_markdown(self._run(1))
        self.assertIn("概况：1 个检查器 · 待办 1 条", text)
        self.assertIn("P1（本周做）", text)
        self.assertIn("5 个只读检查器", text)
        self.assertIn("user_reports", text)
        self.assertIn("Google News 中文主题查询", text)
        self.assertNotIn("公开求职/职场 RSS", text)

    def test_item_checker_title_override(self):
        from services import workplan

        class _Fake:
            NAME = "x"
            TITLE = "检查器台头"

        item = {
            "title": "用户建议：甲",
            "priority": "P1",
            "checker_title": "用户反馈 · 建议",
        }
        normalized = workplan._normalize_item(item, _Fake())
        self.assertEqual(normalized["checker_title"], "用户反馈 · 建议")


class IntelSectionTest(unittest.TestCase):
    def test_direction_comes_before_links(self):
        from services import workplan

        run = {
            "generated_at": "2026-12-31 10:00:00",
            "results": {},
            "merged": [],
            "intel": {
                "brief": "今天大厂启动 2027 届实习，AI 岗位占比高。",
                "items": [
                    {
                        "title": "甲",
                        "link": "https://e.example/1",
                        "source": "S",
                        "why": "为什么",
                        "theme": "公司招聘",
                    },
                    {
                        "title": "乙",
                        "link": "https://e.example/2",
                        "source": "S",
                        "why": "为什么",
                        "theme": "校招政策",
                    },
                ],
            },
        }
        text = workplan.render_markdown(run)
        self.assertIn("今日方向（模型总结）", text)
        self.assertIn("今天大厂启动 2027 届实习", text)
        self.assertIn("主题分布", text)
        self.assertLess(
            text.index("今日方向"), text.index("https://e.example/1"),
            "总结要摆在链接前面，不能只有链接",
        )

    def test_no_brief_does_not_invent_a_direction(self):
        from services import workplan

        run = {
            "generated_at": "2026-12-31 10:00:00",
            "results": {},
            "merged": [],
            "intel": {"items": [{"title": "甲", "link": "https://e.example/1"}]},
        }
        text = workplan.render_markdown(run)
        self.assertNotIn("今日方向（模型总结）", text)
        self.assertIn("没有给出", text)


if __name__ == "__main__":
    unittest.main()
