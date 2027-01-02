# -*- coding: utf-8 -*-
"""活数据层（2027-01-03，作者提议）：所有能显示数据的地方都能动起来。

- 薄层：static/js/data-live.js + static/css/data-live.css，零外部依赖；
- 触发：进入视口 / 悬停 / 聚焦 / 手机点按；移出不回退；减少动态效果时静态显示终值；
- 页面：首页样例卡、诊断/匹配分数环与条、关键词对比、报告大环与逐题 SVG 条、面试进度条、
  进度完成度环、历史综合分趋势、开发者端总览 3 张图 + 行业动态 7 天图。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class LiveLayerAssetsTest(unittest.TestCase):
    def test_base_loads_live_layer_and_gradients(self):
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("css/data-live.css", base)
        self.assertIn("js/data-live.js", base)
        self.assertIn('id="zt-grad"', base)
        self.assertLess(base.index("js/ux.js"), base.index("js/data-live.js"),
                        "data-live 必须在 ux 之后加载")
        self.assertRegex(base, r"<script[^>]+data-live\.js[^>]+defer")

    def test_data_live_script_contract(self):
        js = (ROOT / "static" / "js" / "data-live.js").read_text(encoding="utf-8")
        for needle in ("'[data-live]'", "IntersectionObserver", "'mouseenter'", "'focusin'",
                       "'touchstart'", "prefers-reduced-motion", "if (reduce) return;",
                       "is-armed", "is-live", "cancelAnimationFrame", "Math.pow(1 - p, 3)",
                       "'.score-ring, .ring-num, [data-live-count]'"):
            self.assertIn(needle, js, needle)
        self.assertNotIn("http://", js)
        self.assertNotIn("https://", js)
        self.assertNotIn("fetch(", js)

    def test_data_live_css_contract(self):
        css = (ROOT / "static" / "css" / "data-live.css").read_text(encoding="utf-8")
        for needle in (".zt-ring-fill", "stroke-dashoffset: calc(100 - var(--zt-p, 0))",
                       "stroke-dasharray: 100", "@keyframes ztBarGrow", ".zt-bar > .zt-fill",
                       "--zt-data-time: 900ms", "@keyframes ztVizGrow", "prefers-reduced-motion"):
            self.assertIn(needle, css, needle)
        self.assertNotIn("url(http", css)


class LivePagesTest(unittest.TestCase):
    def test_home_sample_panel_is_live(self):
        idx = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        home_css = (ROOT / "static" / "css" / "home.css").read_text(encoding="utf-8")
        self.assertIn('class="preview-panel" data-live', idx)
        self.assertIn('style="--zt-p: 82"', idx)
        self.assertIn('data-live-count="82"', idx)
        self.assertIn('class="zt-bar"', idx)
        self.assertIn(".preview-panel .ring > .zt-ring", home_css)
        self.assertNotIn("conic-gradient(#7dd3fc 0 65%", home_css)

    def test_score_rings_are_svg_gauges_but_keep_locked_markup(self):
        diag = (ROOT / "templates" / "diagnosis.html").read_text(encoding="utf-8")
        match = (ROOT / "templates" / "match_result.html").read_text(encoding="utf-8")
        self.assertIn('class="score-box" data-live', diag)
        self.assertIn('class="zt-gauge"', diag)
        self.assertIn('style="--zt-p: {{ diagnosis.score | score_pct }}"', diag)
        # 旧测试锁的 class="score-ring">68< 必须保留
        self.assertIn('class="score-ring">{{ diagnosis.score | score_text }}<', diag)
        self.assertIn('score-bar zt-bar" data-live', diag)
        self.assertIn('style="--w: {{ diagnosis.score | score_pct }}%"', diag)
        self.assertIn('class="score-box" data-live', match)
        self.assertIn('zt-kw-compare" data-live', match)
        self.assertIn("_mk + _ms", match)

    def test_report_uses_live_gauge_and_viz_bars(self):
        report = (ROOT / "templates" / "report.html").read_text(encoding="utf-8")
        viz = (ROOT / "services" / "viz.py").read_text(encoding="utf-8")
        self.assertIn('class="zt-gauge zt-gauge-lg score-ring-big"', report, '保留 score-ring 语义/旧测试标记')
        self.assertIn('style="--zt-p: {{ sc }}"', report)
        self.assertIn('<span class="ring-num">{{ sc }}</span>', report)
        self.assertIn('report-score-bar zt-bar" data-live', report)
        self.assertIn('class="viz-card" data-live', report)
        self.assertIn('class="zt-viz-bar"', viz)
        self.assertNotIn("分数环数字滚动 0 → 实际分", report, "旧 count-up 已交给 data-live")
        self.assertNotIn("querySelector('.ring-num')", report)
        self.assertIn('class="qa-card" id="qa-{{ loop.index0 }}" data-live', report)

    def test_interview_progress_progress_ring_history_trend(self):
        interview = (ROOT / "templates" / "interview.html").read_text(encoding="utf-8")
        progress = (ROOT / "templates" / "progress.html").read_text(encoding="utf-8")
        history = (ROOT / "templates" / "history.html").read_text(encoding="utf-8")
        for needle in ("q-progress-bar", 'class="zt-bar q-progress-bar" data-live', "--w: {{ ((idx + 1) * 100 / total)"):
            self.assertIn(needle, interview)
        for needle in ("selectattr('done')", "zt-gauge zt-gauge-sm", 'data-live-count="{{ done_n }}"'):
            self.assertIn(needle, progress)
        for needle in ("score_pairs", "zt-score-rows", "历次面试综合分", 'class="zt-chart" data-live'):
            self.assertIn(needle, history)

    def test_no_double_countup_in_ux(self):
        ux = (ROOT / "static" / "js" / "ux.js").read_text(encoding="utf-8")
        self.assertNotIn("querySelectorAll('.score-ring, .ring-num')", ux,
                         "滚分交给 data-live，避免两套一起改 textContent")
        self.assertIn("window.ZT.countUp", ux)
        self.assertIn("function initCountUp", ux)


class DevLiveChartsTest(unittest.TestCase):
    def test_overview_has_real_charts(self):
        opc = (ROOT / "templates" / "opc.html").read_text(encoding="utf-8")
        py = (ROOT / "web" / "opc.py").read_text(encoding="utf-8")
        for needle in ("opc-charts", 'data-live-count="{{ stats.calls }}"', "latency.buckets",
                       'class="zt-chart" data-live', "今日模型调用：成功 / 失败", "结果复用率"):
            self.assertIn(needle, opc, needle)
        self.assertIn('latency = {"buckets": [0, 0, 0, 0], "total": 0}', py)
        self.assertIn("latency=latency,", py)
        # 空态不画假条：calls 为 0 时给提示，不输出 --w
        self.assertIn("今天还没调过模型", opc)

    def test_intel_weekly_chart(self):
        intel = (ROOT / "templates" / "opc_intel.html").read_text(encoding="utf-8")
        for needle in ("zt-day-rows", 'class="zt-chart" data-live', "weekly.days", "zt-fill soft"):
            self.assertIn(needle, intel, needle)


if __name__ == "__main__":
    unittest.main()
