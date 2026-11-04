# -*- coding: utf-8 -*-
"""回归：提交反馈后的三件事。

作者报的现象：提交了一条「改进建议」，页面却又跳回「遇到问题」，而且一句话与细节的
提示是 bug 的问法——看着像自己提错了。所以：
1. 提交后保留上次选的类型；
2. 两种类型的标题/占位各说各的事；
3. 提交成功给一句「感谢反馈，我们会火速处理」的动效（用户最想知道的是有没有收到）。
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
        self.tmp = tempfile.mkdtemp(prefix="zhitu_fbkind_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _client(self):
        import app as m

        return m.app.test_client()


class KeepKindTest(_Base):
    def test_idea_submission_keeps_idea_selected(self):
        c = self._client()
        html = c.post("/feedback/submit",
                      data={"kind": "idea", "title": "报告太长", "detail": "想发给人看"},
                      follow_redirects=True).get_data(as_text=True)
        self.assertIn('value="idea"', html)
        checked = re.search(r'value="(bug|idea)"[^>]*checked', html, re.S)
        self.assertIsNotNone(checked, "必须有一个被选中")
        self.assertEqual(checked.group(1), "idea", "提交建议后不该跳回「遇到问题」")

    def test_bug_submission_keeps_bug_selected(self):
        c = self._client()
        html = c.post("/feedback/submit",
                      data={"kind": "bug", "title": "按钮卡住", "detail": "点了没反应"},
                      follow_redirects=True).get_data(as_text=True)
        checked = re.search(r'value="(bug|idea)"[^>]*checked', html, re.S)
        self.assertEqual(checked.group(1), "bug")

    def test_first_visit_defaults_to_bug(self):
        html = self._client().get("/feedback").get_data(as_text=True)
        checked = re.search(r'value="(bug|idea)"[^>]*checked', html, re.S)
        self.assertEqual(checked.group(1), "bug")


class LabelsPerKindTest(_Base):
    def test_bug_labels(self):
        html = self._client().get("/feedback").get_data(as_text=True)
        self.assertIn("遇到了什么 bug", html)
        self.assertIn("展开说说这个 bug", html)

    def test_idea_labels(self):
        c = self._client()
        html = c.post("/feedback/submit",
                      data={"kind": "idea", "title": "报告太长", "detail": "想发给人看"},
                      follow_redirects=True).get_data(as_text=True)
        self.assertIn("产品有哪里做的不够好", html)
        self.assertIn("展开讲讲希望怎么改进", html)

    def test_switch_attributes_present_for_js(self):
        """切类型时由 JS 换文案，所以两个单选框都要带两套文案。"""
        html = self._client().get("/feedback").get_data(as_text=True)
        self.assertIn("data-title-label=", html)
        self.assertIn("data-detail-label=", html)


class ToastTest(_Base):
    def test_toast_only_after_submission(self):
        c = self._client()
        before = c.get("/feedback").get_data(as_text=True)
        self.assertNotIn('id="fbToast"', before, "没提交就不该弹")

        after = c.post("/feedback/submit",
                       data={"kind": "bug", "title": "按钮卡住", "detail": "点了没反应"},
                       follow_redirects=True).get_data(as_text=True)
        self.assertIn("感谢反馈，我们会火速处理", after)
        self.assertIn('id="fbToast"', after)

    def test_toast_disappears_on_reload(self):
        """刷新页面后动效不该重复弹：它不是常驻提示。"""
        c = self._client()
        c.post("/feedback/submit", data={"kind": "bug", "title": "按钮卡住", "detail": "点了没反应"},
               follow_redirects=True)
        again = c.get("/feedback").get_data(as_text=True)
        self.assertNotIn('id="fbToast"', again, "刷新后不该再弹")

    def test_toast_respects_reduced_motion(self):
        css = (ROOT / "templates" / "feedback.html").read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", css, "关闭动效时不该还有动画")


if __name__ == "__main__":
    unittest.main()
