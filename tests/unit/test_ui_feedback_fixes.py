# -*- coding: utf-8 -*-
"""M1 前端反馈修复（2027-01-03，分支 feat/ui-refresh）：

作者走查后提的三点：
1. 顶栏是 sticky 吸顶的，但 M1 覆盖成透明后滚动会透字/重叠 → 吸顶顶栏要有深底 + 细模糊；
2. 步骤 3 选完岗位后「已选：…」不醒目 → 结果条带徽章/左强调边 + 选中按钮打勾 + 选完跳到该条；
3. 简历编辑页顶部/底部两个「保存并去诊断」：点底部时进度面板与按钮文案都跑到顶部
   （因为 submit 处理永远取表单里第一个 submit）→ 用 e.submitter，且面板落在视口外时滚到可见处。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class TopbarStickyBackgroundTest(unittest.TestCase):
    def test_m1_topbar_has_background_and_blur(self):
        tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        block = tokens[tokens.index(".topbar {"):tokens.index(".topbar {") + 700]
        self.assertIn("rgba(8, 9, 13, .88)", block, "吸顶顶栏必须有不透明底色，否则滚动透字")
        self.assertIn("blur(12px)", block)
        self.assertNotIn("background: transparent;\n  -webkit-backdrop-filter: none", block)
        # sticky 仍在（style.css 里），别把吸顶顺手改没了
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        topbar = css[css.index(".topbar {"):css.index(".topbar {") + 400]
        self.assertIn("position: sticky", topbar)


class AsyncPanelPlacementTest(unittest.TestCase):
    def setUp(self):
        self.base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")

    def test_uses_clicked_submit_button(self):
        self.assertIn("e.submitter || form.querySelector", self.base,
                      "提交处理器必须用真正被点的按钮（一页多个 submit 时不能永远取第一个）")

    def test_scrolls_panel_into_view_when_offscreen(self):
        self.assertIn("panel.scrollIntoView", self.base)
        self.assertIn("prefers-reduced-motion: reduce", self.base)
        self.assertIn("block: 'nearest'", self.base)


class SelectedPositionProminenceTest(unittest.TestCase):
    def setUp(self):
        self.jd = (ROOT / "templates" / "jd.html").read_text(encoding="utf-8")
        self.tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        self.flow = (ROOT / "web" / "flow.py").read_text(encoding="utf-8")

    def test_choice_bar_is_a_marked_result(self):
        self.assertIn('id="recoChoice"', self.jd)
        self.assertIn('class="reco-chosen-badge"', self.jd)
        self.assertIn("已选：{{ choice.direction }} · {{ choice.position }}", self.jd,
                      "旧文案「已选：方向 · 岗位」要保留（既有测试锁它）")
        self.assertIn('href="#matchForm"', self.jd)
        self.assertIn('id="matchForm"', self.jd)

    def test_selected_button_and_choice_styles(self):
        for needle in (".reco-choice {", ".reco-chosen-badge", ".reco-goto",
                       ".reco-pos-btn.active", 'content: "✓"'):
            self.assertIn(needle, self.tokens)

    def test_typical_redirect_lands_on_choice(self):
        start = self.flow.index("def jd_typical()")
        block = self.flow[start:start + 2600]
        self.assertIn('_anchor="recoChoice"', block, "选完岗位应直接滚到已选条，否则页面回到顶部看不见")


if __name__ == "__main__":
    unittest.main()
