# -*- coding: utf-8 -*-
"""回归：CC 复审发现的几条会真出错的。

① 模型返回非对象 JSON / 空 items → 必须算失败，不能"成功 0 条"；
② 建议要能被标记已评估，否则待分析永远不清零；
③ 容量淘汰删最老的已结案，不是最新；
④ 非法 severity 不许降级成「一般」并永久移出待分析；
⑤ 反馈池读不出来时，检查器要抛错（工单显示未判定），不能返回空列表冒充没问题。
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
        self.tmp = tempfile.mkdtemp(prefix="zhitu_cc_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old


class BadJsonTest(_Base):
    def _run_with(self, payload):
        from store import feedback
        from services import feedback_analyze

        row = feedback.create("bug", "上传卡住", "一直转圈")
        with mock.patch("llm.chat", return_value=payload):
            return row, feedback_analyze.run()

    def test_top_level_array_is_failure_not_crash(self):
        row, result = self._run_with("[1,2,3]")
        self.assertFalse(result["ok"], "顶层是数组要按失败处理，不能 500 也不能算成功")
        self.assertEqual(result["judged"], 0)

    def test_empty_items_is_failure(self):
        row, result = self._run_with('{"items": []}')
        self.assertFalse(result["ok"], "一条都没判出来，不能算成功")
        from store import feedback

        self.assertEqual(feedback.get(row["id"])["severity"], "", "没判出来就别写记录")

    def test_unknown_id_is_ignored(self):
        payload = '{"items":[{"id":"B-19990101-99","severity":"阻塞","reason":"编的"}]}'
        row, result = self._run_with(payload)
        self.assertFalse(result["ok"])
        self.assertEqual(result["judged"], 0)

    def test_invalid_severity_is_rejected_not_downgraded(self):
        from store import feedback

        row = feedback.create("bug", "上传卡住", "一直转圈")
        payload = '{"items":[{"id":"%s","severity":"严重","reason":"x"}]}' % row["id"]
        with mock.patch("llm.chat", return_value=payload):
            from services import feedback_analyze

            result = feedback_analyze.run()
        self.assertFalse(result["ok"])
        kept = feedback.get(row["id"])
        self.assertEqual(kept["severity"], "", "非法严重度不能悄悄变成「一般」")
        self.assertEqual(kept["analyzed_at"], "", "更不能写 analyzed_at 让它永远不再被分析")


class IdeasGetReviewedTest(_Base):
    def test_idea_leaves_pending_after_review(self):
        from store import feedback
        from services import feedback_analyze

        idea = feedback.create("idea", "想要一页纸", "报告太长")
        self.assertEqual(len(feedback.pending_ideas()), 1)
        # 现在评估返回结构化结论（做 / 观望 / 不做），报告由结构生成
        report = (
            '{"summary":"这条值得做","items":[{"id":"%s","verdict":"做",'
            '"why":"不动后端，只加打印样式","effort":"3 小时",'
            '"score_gain":"实施显著性 +2"}]}' % idea["id"]
        )
        with mock.patch("llm.chat", return_value=report):
            result = feedback_analyze.run()
        self.assertTrue(result["ok"])
        self.assertEqual(feedback.pending_ideas(), [], "评估过的建议不能还留在待分析里")
        self.assertTrue(feedback.get(idea["id"])["reviewed_at"])
        self.assertEqual(feedback.get(idea["id"])["verdict"], "做", "结论要写回记录，不能只写已评估")

    def test_short_reply_is_failure(self):
        from store import feedback
        from services import feedback_analyze

        feedback.create("idea", "想要一页纸", "报告太长")
        with mock.patch("llm.chat", return_value="好的"):
            result = feedback_analyze.run()
        self.assertFalse(result["ok"])
        self.assertEqual(len(feedback.pending_ideas()), 1, "没出报告就不能标记已评估")


class EvictionTest(_Base):
    def test_evicts_oldest_done_first(self):
        from store import feedback

        for i in range(3):
            row = feedback.create("bug", "旧问题%d" % i, "描述%d" % i)
            feedback.set_status(row["id"], "已修复")
        with mock.patch.object(feedback, "MAX_ITEMS", 2):
            feedback.create("bug", "新问题", "描述")
        remaining = {r["title"] for r in feedback.list_items()}
        self.assertIn("新问题", remaining, "未结案的一条都不能删")
        self.assertNotIn("旧问题0", remaining, "应该先淘汰最老的已结案")


class CheckerRaisesTest(_Base):
    def test_read_failure_is_visible_not_empty(self):
        from tools.checkers import user_reports

        with mock.patch("store.feedback.blocking_bugs", side_effect=OSError("目录不可读")):
            with self.assertRaises(OSError):
                user_reports.run(Path(ROOT))


if __name__ == "__main__":
    unittest.main()
