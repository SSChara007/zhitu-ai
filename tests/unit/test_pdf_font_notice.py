# -*- coding: utf-8 -*-
"""中文字体自检（2027-01-01）：导出 PDF 之前就告诉用户缺字体，而不是让 PDF 里中文变方块。

锁住：
- `services.export.cjk_font_status()` 探测本机字体并缓存；全无时 ok=False、path 空；
- 缺字体时 `_register_cjk_font()` 回退 Helvetica（不抛错）；
- 缺字体时 优化结果页 / 面试报告页 / 进度页 在下载按钮附近给出白话提示（提示里要有「Word」）；
- 字体齐全时这些提示不出现。
"""
import time
import unittest
from unittest import mock

import app as app_module
from services import export


class FontStatusTest(unittest.TestCase):
    def setUp(self):
        self._old_status = export._font_status
        self._old_name = export._font_name
        export._font_status = None
        export._font_name = None

    def tearDown(self):
        export._font_status = self._old_status
        export._font_name = self._old_name

    def test_missing_font_falls_back_and_says_so(self):
        with mock.patch("services.export.os.path.exists", return_value=False):
            st = export.cjk_font_status(force=True)
            self.assertFalse(st["ok"])
            self.assertEqual(st["path"], "")
            self.assertEqual(st["label"], "")
            name, ok = export._register_cjk_font()
        self.assertEqual((name, ok), ("Helvetica", False))
        self.assertIn("中文字体", export.PDF_FONT_MISSING_HINT)
        self.assertIn("Word", export.PDF_FONT_MISSING_HINT)
        self.assertIn("PDF", export.PDF_FONT_MISSING_HINT)

    def test_probe_is_cached(self):
        with mock.patch("services.export._font_candidates", return_value=[("x", "nope")]), \
                mock.patch("services.export.os.path.exists", return_value=False):
            first = export.cjk_font_status(force=True)
            second = export.cjk_font_status()
        self.assertIs(first, second)
        self.assertFalse(first["ok"])

    def test_candidates_cover_windows_and_linux_and_mac(self):
        paths = [p for _label, p in export._font_candidates()]
        self.assertTrue(any(p.lower().endswith("simsun.ttc") for p in paths))
        self.assertTrue(any("DroidSansFallback" in p for p in paths))
        self.assertTrue(any("PingFang" in p for p in paths))

    def test_real_environment_probe(self):
        st = export.cjk_font_status(force=True)
        self.assertIn("ok", st)
        if st["ok"]:
            self.assertTrue(st["path"])
            self.assertTrue(st["label"])
        else:
            self.skipTest("测试机没有中文字体（导出页会提示改用 Word）")


class FontNoticeRenderTest(unittest.TestCase):
    _MISSING = {"ok": False, "label": "", "path": ""}
    _OK = {"ok": True, "label": "宋体", "path": "C:/Windows/Fonts/simsun.ttc"}

    def setUp(self):
        self.client = app_module.app.test_client()
        self.sid = "font-" + str(int(time.time() * 1000000))
        data = {
            "resume_plain": "王小雨 新闻学 本科；实习：公众号运营",
            "jd": "运营实习生",
            "diagnosis": {"score": 60, "summary": "x", "issues": []},
            "match": {"score": 70, "rating": "较匹配", "score_reason": "x",
                      "matched_keywords": [], "missing_keywords": [], "improvements": []},
            "report": {
                "overall_score": 60, "summary": "还行",
                "per_question": [{"id": "q1", "score": 60, "comment": "可以", "strengths": [], "weaknesses": []}],
                "expression": "清楚", "improvement_plan": ["补数字"],
            },
            "interview_state": {"questions": [], "exchanges": [], "idx": 0, "done": True, "mode": "fast"},
            "optimized": "优化后的简历文本",
        }
        app_module._SESSIONS[self.sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        with self.client.session_transaction() as s:
            s["sid"] = self.sid

    def test_pages_show_plain_notice_when_font_missing(self):
        with mock.patch("services.export.cjk_font_status", return_value=self._MISSING):
            for path in ("/optimize", "/interview", "/progress"):
                html = self.client.get(path).get_data(as_text=True)
                self.assertIn(export.PDF_FONT_MISSING_HINT, html, path)

    def test_pages_stay_clean_when_font_ok(self):
        with mock.patch("services.export.cjk_font_status", return_value=self._OK):
            for path in ("/optimize", "/interview", "/progress"):
                html = self.client.get(path).get_data(as_text=True)
                self.assertNotIn(export.PDF_FONT_MISSING_HINT, html, path)

    def test_templates_cover_the_three_export_pages(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2] / "templates"
        for name in ("optimized.html", "report.html", "progress.html"):
            self.assertIn("pdf_font_hint", (root / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
