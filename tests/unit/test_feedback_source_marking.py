# -*- coding: utf-8 -*-
"""回归：来源标记与「分析不会自动排单」。

两条口径：
1. 开发者自己试出来的问题要能标成 dev——否则"有多少真实用户提过意见"会失真；
2. 分析只产出结论，不替你排进工单（作者明确要求：分析=判断，排单=决定）。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_src_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old


class SourceTest(_Base):
    def test_default_is_user(self):
        from store import feedback

        row = feedback.create("bug", "按钮卡住", "点了没反应")
        self.assertEqual(row["source"], "user")

    def test_mark_dev_and_back(self):
        from store import feedback

        row = feedback.create("idea", "报告太长", "想发给人看")
        feedback.set_source(row["id"], "dev")
        self.assertEqual(feedback.get(row["id"])["source"], "dev")

        feedback.set_source(row["id"], "user")
        self.assertEqual(feedback.get(row["id"])["source"], "user")

    def test_unknown_source_falls_back_to_user(self):
        from store import feedback

        row = feedback.create("bug", "按钮卡住", "点了没反应")
        feedback.set_source(row["id"], "随便写的")
        self.assertEqual(feedback.get(row["id"])["source"], "user")

    def test_write_actually_lands(self):
        """白名单漏字段时 update 会静默不改，这条防的就是那个坑。"""
        from store import feedback

        row = feedback.create("bug", "按钮卡住", "点了没反应")
        updated = feedback.set_source(row["id"], "dev")
        self.assertEqual(updated["source"], "dev")
        self.assertEqual(feedback.get(row["id"])["source"], "dev")

    def test_missing_record_returns_none(self):
        from store import feedback

        self.assertIsNone(feedback.set_source("B-19990101-01", "dev"))


class AnalysisDoesNotQueueTest(_Base):
    def test_analysis_leaves_queue_empty(self):
        from store import feedback
        from services import feedback_analyze

        idea = feedback.create("idea", "报告加一页纸", "想发给同学看")
        report = (
            '{"summary":"值得做","items":[{"id":"%s","verdict":"做",'
            '"why":"纯前端","effort":"3 小时","score_gain":"实施成效 +1"}]}' % idea["id"]
        )
        with mock.patch("llm.chat", return_value=report):
            result = feedback_analyze.run()

        self.assertTrue(result["ok"])
        self.assertEqual(feedback.get(idea["id"])["verdict"], "做")
        self.assertEqual(feedback.queued_items(), [], "分析只出结论，不替人排单")

        # 工单里也不该出现：判为「做」≠ 已排入
        from services import workplan

        run = workplan.run_all(root=Path(ROOT))
        titles = [x["title"] for x in run["merged"]]
        self.assertFalse([t for t in titles if "用户建议" in t])


if __name__ == "__main__":
    unittest.main()
