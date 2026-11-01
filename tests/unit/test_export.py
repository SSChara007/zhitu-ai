# -*- coding: utf-8 -*-
"""结果导出模块（v3.0 反馈4）专项测试。

覆盖：
- text_to_docx / text_to_pdf：魔数（PK / %PDF）校验 + 中文内容写入
- report_to_text：评估报告 dict → 结构化纯文本（含逐题/表达/建议等段落）
- 下载路由：无会话重定向、有会话 200 + 魔数、模板按钮渲染

用法：python tests/unit/test_export.py
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.export import report_to_text, text_to_docx, text_to_pdf

_SAMPLE_REPORT = {
    "overall_score": 85,
    "summary": "整体表现扎实，逻辑清晰。",
    "per_question": [
        {
            "id": "q1",
            "score": 80,
            "comment": "回答具体",
            "strengths": ["有数据支撑"],
            "weaknesses": ["缺结果量化"],
            "model_answer": "满分示范正文",
        }
    ],
    "expression": "条理清晰，STAR 结构完整。",
    "logic_issues": ["回答绕开问题"],
    "professional_advice": ["补充项目量化结果"],
    "improvement_plan": ["每周一次模拟面试"],
}


class TestExportHelpers(unittest.TestCase):
    def test_docx_magic_and_unicode(self):
        b = text_to_docx("职途AI 优化稿\n含中文第二行", title="测试文档")
        self.assertEqual(b[:2], b"PK")
        self.assertGreater(len(b), 1000)
        # docx 为 zip 压缩，需解压 word/document.xml 才能看到中文正文
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(b)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", "replace")
        self.assertIn("职途AI", xml)

    def test_pdf_magic(self):
        b = text_to_pdf("职途AI 评估报告\n中文内容", title="测试报告")
        self.assertEqual(b[:4], b"%PDF")
        self.assertGreater(len(b), 1000)

    def test_pdf_escapes_ampersand(self):
        """& < > 在 reportlab 段落里是 XML 特殊字符，必须转义不抛错。"""
        b = text_to_pdf("A & B <C>", title="t")
        self.assertEqual(b[:4], b"%PDF")

    def test_report_to_text_contains_sections(self):
        t = report_to_text(_SAMPLE_REPORT)
        for key in ("综合评分：85", "总体评价", "表达能力", "逻辑可以补强的地方", "专业建议", "提升方向"):
            self.assertIn(key, t)
        self.assertIn("满分示范", t)
        self.assertIn("q1", t)
        self.assertIn("点评", t)

    def test_report_to_text_privacy_wording_matches_banner(self):
        """导出文件会被单独拷走传阅：不能写「仅在本地处理」（正文其实会发给 AI）。"""
        t = report_to_text(_SAMPLE_REPORT)
        self.assertNotIn("仅在本地处理", t)
        self.assertIn("发送给你配置的 AI 服务", t)


class TestExportRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False

    def setUp(self):
        import app as app_module

        self.app_module = app_module
        app_module._SESSIONS.clear()
        self.client = self.app.test_client()
        with self.client.session_transaction() as s:
            import secrets

            s["sid"] = "t" + secrets.token_hex(4)

    def _seed(self, optimized="", report=None):
        sid = None
        with self.client.session_transaction() as s:
            sid = s["sid"]
        rec = self.app_module._SESSIONS.setdefault(
            sid, {"_created_at": time.time(), "data": {}}
        )
        data = rec["data"]
        if optimized:
            data["optimized"] = optimized
        if report:
            data["report"] = report
        return data

    def test_redirect_without_data(self):
        for path in ("/resume/download/docx", "/resume/download/pdf",
                     "/report/download/docx", "/report/download/pdf"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 302, path)

    def test_download_magic_bytes(self):
        self._seed(optimized="优化稿内容：负责后端接口开发，QPS 提升 30%。", report=_SAMPLE_REPORT)
        cases = (
            ("/resume/download/docx", b"PK"),
            ("/resume/download/pdf", b"%PDF"),
            ("/report/download/docx", b"PK"),
            ("/report/download/pdf", b"%PDF"),
        )
        for path, magic in cases:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertEqual(r.data[: len(magic)], magic, path)

    def test_result_pages_render_download_buttons(self):
        self._seed(optimized="优化稿内容", report=_SAMPLE_REPORT)
        html = self.client.get("/optimize").data.decode("utf-8", "replace")
        self.assertIn("/resume/download/docx", html)
        self.assertIn("/resume/download/pdf", html)
        html = self.client.get("/interview").data.decode("utf-8", "replace")
        self.assertIn("/report/download/docx", html)
        self.assertIn("/report/download/pdf", html)


if __name__ == "__main__":
    unittest.main()
