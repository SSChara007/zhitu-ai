# -*- coding: utf-8 -*-
"""v3.1 前端刷新 R1（2027-01-02，分支 feat/ui-refresh）的护栏。

锁住：
- base.html 接入 tokens.css / motion.css / ux.js（defer），并留出 head_extra 给页面级 css；
- 首页：五步条、入场标记、能力卡 data-reveal、内联 style 已搬到 home.css；
  同时保住老契约（firstrun-steps / 粘贴你的 API Key / <h4>知识库</h4>）；
- 设计 token 与动效层的关键口径（三档时长、减少动态效果降级、无外部资源）；
- ux.js 语法可过（本机有 node 时）；
- 首页真能渲染出新资源；
- tools/shot.py 会把多个 /static 样式表都内联（否则截图丢 tokens/motion）。
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import app as app_module

ROOT = Path(__file__).resolve().parents[2]


class BaseShellTest(unittest.TestCase):
    def setUp(self):
        self.base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")

    def test_base_links_tokens_motion_and_ux(self):
        self.assertIn("css/tokens.css", self.base)
        self.assertIn("css/motion.css", self.base)
        self.assertIn("{% block head_extra %}{% endblock %}", self.base)
        self.assertIn("js/ux.js", self.base)
        self.assertRegex(self.base, r'<script[^>]+src="[^"]*ux\.js[^"]*"[^>]*defer')
        # 加载顺序：style → tokens → motion → 页面级
        i_style = self.base.index("css/style.css")
        i_tokens = self.base.index("css/tokens.css")
        i_motion = self.base.index("css/motion.css")
        self.assertLess(i_style, i_tokens)
        self.assertLess(i_tokens, i_motion)


class HomeRefreshTest(unittest.TestCase):
    def setUp(self):
        self.index = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        self.home_css = (ROOT / "static" / "css" / "home.css").read_text(encoding="utf-8")

    def test_home_has_five_step_strip_and_reveal_markers(self):
        self.assertIn('class="hero-steps"', self.index)
        start = self.index.index('class="hero-steps"')
        end = self.index.index("</ol>", start)
        block = self.index[start:end]
        self.assertEqual(block.count("<li>"), 5, "主流程五步条应有 5 步")
        for needle in ("上传简历", "诊断", "选岗位 · 匹配", "模拟面试", "优化 · 导出"):
            self.assertIn(needle, block)
        self.assertGreaterEqual(self.index.count("data-reveal"), 8)
        self.assertEqual(self.index.count('class="feature-item" data-reveal'), 6)

    def test_home_inline_style_moved_to_home_css(self):
        self.assertNotIn("<style>", self.index)
        self.assertIn("css/home.css", self.index)
        for needle in (".firstrun-steps", ".hero-balance.low", ".hero-steps", ".feature-item:hover"):
            self.assertIn(needle, self.home_css)

    def test_old_home_contract_kept(self):
        for needle in ('class="firstrun-steps"', "粘贴你的 API Key", "<h4>知识库</h4>", "示例体验", "直接练一道面试题"):
            self.assertIn(needle, self.index)


class DesignSystemContractTest(unittest.TestCase):
    def setUp(self):
        self.tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        self.motion = (ROOT / "static" / "css" / "motion.css").read_text(encoding="utf-8")
        self.ux = (ROOT / "static" / "js" / "ux.js").read_text(encoding="utf-8")

    def test_tokens_have_three_motion_steps_and_reduce_guard(self):
        for needle in ("--zt-fast: 120ms", "--zt-base: 200ms", "--zt-slow: 320ms", "--zt-ease:",
                       "prefers-reduced-motion: reduce"):
            self.assertIn(needle, self.tokens)

    def test_motion_layer_contract(self):
        for needle in ("@view-transition", ".js-motion [data-reveal]", ".is-in",
                       "scale(.985)", ".zt-toast", "prefers-reduced-motion: reduce"):
            self.assertIn(needle, self.motion)
        # 降级：减少动态效果时，入场元素必须强制可见 + 过渡关闭
        reduce_block = self.motion[self.motion.index("prefers-reduced-motion: reduce"):]
        self.assertIn("opacity: 1 !important", reduce_block)
        self.assertIn("animation: none !important", reduce_block)

    def test_m1_component_skin_is_in_tokens(self):
        # R2：M1 组件层（平面卡片 / 无扫光按钮 / 组内按钮层级 / 报告环）
        for needle in (
            ".card {",
            "box-shadow: none",
            ".btn::after { display: none; }",
            ".btn-group .btn:not(.success):not(.secondary)",
            ".score-ring-big {",
            ".zt-grid, .zt-stars, #ztField { display: none !important; }",
        ):
            self.assertIn(needle, self.tokens)

    def test_ux_js_is_defensive(self):
        for needle in ("IntersectionObserver", "prefers-reduced-motion", "window.ZT.toast", "window.ZT.countUp",
                       "document.readyState"):
            self.assertIn(needle, self.ux)
        # 每个初始化都包 try/catch：动效脚本绝不能挡住表单与 SSE
        self.assertGreaterEqual(self.ux.count("try {"), 4)
        self.assertIn("catch (err)", self.ux)

    def test_new_assets_have_no_external_urls(self):
        for rel in ("static/css/tokens.css", "static/css/motion.css", "static/css/home.css", "static/js/ux.js"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"https?://", text), rel + " 不应引用外部资源")

    def test_ux_js_syntax_ok(self):
        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            self.skipTest("本机没有 node")
        out = subprocess.run([node, "--check", str(ROOT / "static" / "js" / "ux.js")],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])


    def test_r3_aria_live_and_score_roll(self):
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        report = (ROOT / "templates" / "report.html").read_text(encoding="utf-8")
        ux = (ROOT / "static" / "js" / "ux.js").read_text(encoding="utf-8")
        tokens = (ROOT / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
        # 思考流日志区、范文/train 流式区给屏幕阅读器可读
        self.assertIn('data-role="lines" role="status" aria-live="polite"', base)
        self.assertIn('answer-demo-body" role="status" aria-live="polite"', report)
        self.assertIn('train-log" role="status" aria-live="polite"', report)
        # 报告页三块内容入场
        self.assertIn('<div class="card" data-reveal>', report)
        self.assertIn('<div class="report-actions" data-reveal>', report)
        self.assertIn('<div class="qa-grid" data-reveal>', report)
        # 分数自动滚动：读现有文本当目标，非数字跳过
        live = (ROOT / "static" / "js" / "data-live.js").read_text(encoding="utf-8")
        self.assertIn("'.score-ring, .ring-num, [data-live-count]'", live)
        self.assertIn("if (reduce) return;", live)
        self.assertIn("if (reduce) return;", ux)
        self.assertIn("width: 100%", tokens)


class HomeRenderTest(unittest.TestCase):
    def test_home_page_renders_new_assets(self):
        html = app_module.app.test_client().get("/").get_data(as_text=True)
        for needle in ("css/tokens.css", "css/motion.css", "css/home.css", "js/ux.js",
                       'class="hero-steps"', "data-reveal"):
            self.assertIn(needle, html)


class ScreenshotToolTest(unittest.TestCase):
    def test_shot_inlines_every_static_stylesheet(self):
        from tools import shot

        html = (
            "<html><head>"
            '<link rel="stylesheet" href="/static/css/style.css">'
            '<link rel="stylesheet" href="/static/css/tokens.css">'
            '<link rel="stylesheet" href="/static/css/motion.css">'
            '<link rel="stylesheet" href="https://example.invalid/x.css">'
            "</head><body></body></html>"
        )
        out = shot.inline_css(html)
        self.assertEqual(out.count("<style>"), 3, "三个 /static 样式表都要被内联")
        self.assertIn("--zt-ease", out, "tokens.css 的内容应被内联（旧实现会把它弄丢）")
        self.assertIn("zt-grid-breathe", out, "motion.css 的内容应被内联")
        self.assertIn("https://example.invalid/x.css", out, "非 /static 的外链不应被改写")


if __name__ == "__main__":
    unittest.main()
