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


class TopbarFullWidthRoundedTest(unittest.TestCase):
    """2027-01-03 作者二次走查：吸顶栏要全屏宽 + 底部圆角，内容仍与容器对齐。"""

    def test_topbar_full_bleed_and_rounded(self):
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        self.assertIn('<div class="topbar-inner">', base, "顶栏内容要包一层，外层才能全屏铺满")
        top = tokens[tokens.index(".topbar {"):tokens.index(".topbar-inner {")]
        self.assertIn("max-width: none", top)
        self.assertIn("border-radius: 0 0 16px 16px", top)
        self.assertIn("rgba(8, 9, 13, .88)", top)
        inner = tokens[tokens.index(".topbar-inner {"):tokens.index(".topbar-inner {") + 260]
        self.assertIn("width: 100%", inner, "内层不写满宽会被 auto margin 挤成内容宽（居中）")
        self.assertIn("max-width: 1160px", inner)
        self.assertIn(".dev-page .topbar {", tokens, "开发者端顶栏不吸顶，不能和 dev-chrome 叠两条横栏")

    def test_topbar_mobile_inner_padding(self):
        tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        self.assertIn(".topbar-inner { padding: 0 18px; height: 60px; gap: 10px; }", tokens)


class ScrollRevealReplayTest(unittest.TestCase):
    """2027-01-03 作者反馈：第一次滚下来渐显，再滚一次就没了 → 要可重播。"""

    def setUp(self):
        self.ux = (ROOT / "static" / "js" / "ux.js").read_text(encoding="utf-8")

    def test_reveal_toggles_instead_of_once(self):
        self.assertIn("entry.target.classList.add('is-in')", self.ux)
        self.assertIn("entry.target.classList.remove('is-in')", self.ux, "离开视口要移除，回来才能再播一次")
        self.assertNotIn("io.unobserve", self.ux, "一次性取消观察 = 只播一次（作者已否掉）")

    def test_auto_reveal_covers_content_blocks(self):
        ux = (ROOT / "static" / "js" / "ux.js").read_text(encoding="utf-8")
        motion = (ROOT / "static" / "css" / "motion.css").read_text(encoding="utf-8")
        tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        for needle in ("AUTO_REVEAL", "'.card'", "'.qa-card'", "'.score-box'", "'.kb-row'",
                       "querySelectorAll(AUTO_REVEAL)", "counters",
                       "parentElement.closest('details:not([open])')"):
            self.assertIn(needle, ux, needle)
        # 渐显要慢、要明显：780ms keyframes；hover 500ms
        self.assertIn("--zt-reveal: 780ms", tokens)
        self.assertIn("@keyframes zt-reveal-fade", motion)
        self.assertIn("var(--zt-reveal, 780ms)", motion)
        self.assertIn("animation-delay: calc(var(--i, 0) * 60ms)", motion)

    def test_pages_have_reveal_markers(self):
        for name in ("upload.html", "resume_view.html", "diagnosis.html", "match_result.html",
                     "interview.html", "optimized.html", "jd.html", "train.html", "history.html",
                     "progress.html"):
            tpl = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn('<div class="card" data-reveal>', tpl, name)


class HoverTransitionTest(unittest.TestCase):
    """2027-01-03 作者反馈：hover 太快，要渐显；并给更多元素加 hover。"""

    def setUp(self):
        self.tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        self.motion = (ROOT / "static" / "css" / "motion.css").read_text(encoding="utf-8")
        self.home = (ROOT / "static" / "css" / "home.css").read_text(encoding="utf-8")

    def test_hover_token_and_slow_feature_cards(self):
        self.assertIn("--zt-hover: 500ms", self.tokens)
        self.assertIn("--zt-hover: 0ms", self.tokens, "减少动态效果时 hover 时长也要归零")
        self.assertIn("transform: translateY(-4px)", self.motion)
        self.assertIn("var(--zt-hover, 500ms)", self.home)
        tail = self.motion[self.motion.index("hover 渐显"):]
        self.assertIn("transform: translateY(-4px)", tail,
                      "首页六张卡的上浮在 motion.css 的 hover 层（home.css 只补过渡/边框/底色）")

    def test_more_hover_targets_and_reduced_motion_guard(self):
        for needle in (".report-action:hover", ".daily-news-item:hover", ".custom-chip:hover",
                       ".topbar-link:hover", ".kb-tab:hover", ".btn.secondary:hover",
                       ".preview-panel:hover", ".viz-card:hover", ".hero-steps li:hover",
                       ".trust span:hover", ".kb-row:hover"):
            self.assertIn(needle, self.motion, needle)
        tail = self.motion[self.motion.index("hover 渐显"):]
        self.assertIn("transition: none !important", tail)
        self.assertIn("transform: none !important", tail)


if __name__ == "__main__":
    unittest.main()
