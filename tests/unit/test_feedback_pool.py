# -*- coding: utf-8 -*-
"""反馈池：按共同理解清单逐条锁行为。

清单里定死的几件事，这里逐条变成断言：
- 提交时不定性（表单里没有严重程度，记录里 severity 为空）；
- bug 与建议分开存，每条一个文件；
- 隐私命中整条拒绝（不静默清洗）；
- 重复提交按指纹合并计数；
- 五态状态机；
- 只有「已判为阻塞 + 未结案」才进工单；未分析的永远不进；
- 分析失败保留旧判定，不清空。
"""
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_fb_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old


class StorageTest(_Base):
    def test_one_file_per_item_and_kind_separated(self):
        from store import feedback

        bug = feedback.create("bug", "上传卡住", "点了没反应")
        idea = feedback.create("idea", "想要一页纸", "报告太长")
        files = os.listdir(os.path.join(self.tmp, "feedback"))
        self.assertEqual(len(files), 2)
        self.assertEqual(bug["kind"], "bug")
        self.assertEqual(idea["kind"], "idea")
        self.assertTrue(bug["id"].startswith("B-"))
        self.assertTrue(idea["id"].startswith("S-"))

    def test_no_severity_at_submit(self):
        """提交时不定性：severity 必须是空的。"""
        from store import feedback

        row = feedback.create("bug", "某问题", "描述")
        self.assertEqual(row["severity"], "")
        self.assertEqual(row["analyzed_at"], "")

    def test_duplicate_merges_count(self):
        from store import feedback

        first = feedback.create("bug", "上传卡住", "点了没反应")
        again = feedback.create("bug", "上传卡住 ", "点了没反应（又一次）")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(again["count"], 2)
        self.assertEqual(len(feedback.list_items()), 1)

    def test_five_statuses(self):
        from store import feedback

        row = feedback.create("bug", "某问题", "描述")
        for status in feedback.STATUSES:
            self.assertIsNotNone(feedback.set_status(row["id"], status))
        self.assertIsNone(feedback.set_status(row["id"], "随便写的状态"))

    def test_rejected_id_cannot_escape_directory(self):
        from store import feedback

        self.assertIsNone(feedback.get("../config"))
        self.assertIsNone(feedback.get("B-20260101-01/../../x"))


class PrivacyTest(_Base):
    def test_resume_text_is_refused(self):
        from services import feedback_rules

        with self.assertRaises(ValueError) as ctx:
            feedback_rules.validate("反馈", "教育背景：某大学\n实习经历：某公司\n自我评价：还行")
        self.assertIn("简历", str(ctx.exception))

    def test_phone_is_refused(self):
        from services import feedback_rules

        with self.assertRaises(ValueError):
            feedback_rules.validate("联系我", "我的手机 13800138000，随时可打")

    def test_normal_report_passes(self):
        from services import feedback_rules

        title, detail = feedback_rules.validate("上传卡住", "点了解析并诊断，按钮一直转圈")
        self.assertEqual(title, "上传卡住")


class RoutesTest(_Base):
    def test_submit_shows_id_and_status(self):
        import app as m

        c = m.app.test_client()
        r = c.post("/feedback/submit",
                   data={"kind": "bug", "title": "上传卡住", "detail": "一直转圈"},
                   follow_redirects=True)
        body = r.get_data(as_text=True)
        self.assertIn("已收到，编号 B-", body)
        self.assertIn("待处理", body)

    def test_privacy_hit_is_refused_not_cleaned(self):
        import app as m
        from store import feedback

        c = m.app.test_client()
        r = c.post("/feedback/submit",
                   data={"kind": "bug", "title": "看这个", "detail": "我的回答：我很努力"},
                   follow_redirects=True)
        self.assertIn("面试回答原文", r.get_data(as_text=True))
        self.assertEqual(feedback.list_items(), [], "被拒的内容不能留下记录")


class WorkOrderGateTest(_Base):
    def _blocking_titles(self):
        from services import workplan

        run = workplan.run_all(root=Path(ROOT))
        return [x["title"] for x in run["merged"] if "用户报的阻塞问题" in x["title"]]

    def test_unanalyzed_never_enters_workplan(self):
        from store import feedback

        feedback.create("bug", "上传卡住", "一直转圈")
        self.assertEqual(self._blocking_titles(), [], "没分析过的反馈不能进工单")

    def test_blocking_enters_and_fixed_leaves(self):
        from store import feedback

        row = feedback.create("bug", "上传卡住", "一直转圈")
        feedback.mark_analyzed(row["id"], "阻塞", "主流程卡死")
        self.assertEqual(len(self._blocking_titles()), 1)
        feedback.set_status(row["id"], "已修复")
        self.assertEqual(self._blocking_titles(), [])

    def test_general_severity_does_not_enter(self):
        from store import feedback

        row = feedback.create("bug", "字太小", "看不清")
        feedback.mark_analyzed(row["id"], "一般", "不影响流程")
        self.assertEqual(self._blocking_titles(), [])


class AnalyzeFailureTest(_Base):
    def test_failure_keeps_previous_verdict(self):
        from store import feedback
        from services import feedback_analyze

        kept_row = feedback.create("bug", "旧问题", "早就判过了")
        feedback.mark_analyzed(kept_row["id"], "阻塞", "旧判定")
        # 必须有一条「待分析」的记录，分析动作才会真的被触发
        pending = feedback.create("bug", "上传卡住", "一直转圈")

        with mock.patch("llm.chat", side_effect=RuntimeError("超时")):
            result = feedback_analyze.run()

        self.assertFalse(result["ok"])
        kept = feedback.get(kept_row["id"])
        self.assertEqual(kept["severity"], "阻塞", "失败不能清掉旧判定")
        self.assertEqual(kept["reason"], "旧判定")
        self.assertEqual(feedback.get(pending["id"])["severity"], "", "失败也不该给人造假判定")

    def test_failure_report_says_incomplete(self):
        from store import feedback
        from services import feedback_analyze

        feedback.create("bug", "上传卡住", "一直转圈")
        with mock.patch("llm.chat", side_effect=RuntimeError("超时")):
            result = feedback_analyze.run()
        text = Path(result["report"]).read_text(encoding="utf-8")
        self.assertIn("本次分析未完成", text)


if __name__ == "__main__":
    unittest.main()
