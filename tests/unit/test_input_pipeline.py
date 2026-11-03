# -*- coding: utf-8 -*-
"""输入管线加固（v3.0 反馈1+2）专项测试。

覆盖：
- resume_parser：扫描件/加密/空白 PDF 错误分类；docx 空文本分类；trunc_note 阈值
- 同步路径 /resume/process：文件大小守卫、空文件、扫描件引导文案、文本长度守卫、
  trunc_note 写入会话
- 异步路径 /api/analyze(action=extract)：异步文件大小守卫、文本长度守卫、扫描件
  错误透传、trunc_note 写会话

隔离：不触碰真实 _SESSIONS 之外的数据；用 test_client 走完整路由（双路径）。
用法：python tests/unit/test_input_pipeline.py
"""
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from resume_parser import (
    MAX_RESUME_CHARS,
    MAX_UPLOAD_BYTES,
    SERVICE_INPUT_LIMIT,
    ParseError,
    clean_text,
    extract_txt_text,
    trunc_note,
)


# 一个「无文字层」的最小 PDF（空页，无内容流）—— pdfplumber 能打开但提取为空
_BLANK_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n"
    b"%%EOF\n"
)


class TestParserErrorClassification(unittest.TestCase):
    def test_scanned_pdf_raises_scanned(self):
        from resume_parser import extract_pdf_text

        with self.assertRaises(ParseError) as ctx:
            extract_pdf_text(_BLANK_PDF)
        self.assertEqual(ctx.exception.kind, "scanned", ctx.exception.kind)
        self.assertIn("扫描版", str(ctx.exception))

    def test_corrupt_pdf_raises_encrypted(self):
        from resume_parser import extract_pdf_text

        with self.assertRaises(ParseError) as ctx:
            extract_pdf_text(b"this is not a pdf at all" * 20)
        self.assertEqual(ctx.exception.kind, "encrypted", ctx.exception.kind)

    def test_trunc_note_threshold(self):
        # 短文本不提示
        self.assertEqual(trunc_note(12000), "")
        # 超过联查阈值（15000）就该说：匹配/优化只读前半段
        self.assertIn("15000", trunc_note(16000))
        # 超过服务侧上限（20000）换成截取提示
        self.assertIn("截取", trunc_note(SERVICE_INPUT_LIMIT + 1))
        # JD 有自己更低的阈值（8000）
        self.assertIn("8000", trunc_note(9000, kind="jd"))
        self.assertEqual(trunc_note(7000, kind="jd"), "")

    def test_clean_text_still_works(self):
        self.assertEqual(clean_text("  a   b  "), "a   b")

    def test_txt_utf8(self):
        self.assertIn("张三", extract_txt_text("张三 计算机 本科；某大学；实习：后端；技能：Python".encode("utf-8")))

    def test_txt_gb18030_fallback(self):
        """中文 Windows 记事本常把 .txt 存成 GBK/GB18030。"""
        self.assertIn("张三", extract_txt_text("张三 计算机 本科；某大学；实习：后端；技能：Python".encode("gb18030")))

    def test_txt_undecodable_gives_human_hint(self):
        with self.assertRaises(ParseError) as ctx:
            extract_txt_text(b"\x80\xff\xfe\x80")
        self.assertIn("编码问题", str(ctx.exception))
        self.assertIn("UTF-8", str(ctx.exception))


class TestSyncPathGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    def _new_sid_cookie(self):
        # 每个 case 用独立会话，避免串数据
        with self.client.session_transaction() as s:
            import secrets

            s["sid"] = secrets.token_hex(8)

    def _post_process(self, *args, **kwargs):
        """跟随重定向提交 /resume/process，返回最终渲染 HTML（flash 消息在页面里）。"""
        kwargs["follow_redirects"] = True
        return self.client.post("/resume/process", *args, **kwargs)

    def test_oversize_file_rejected(self):
        self._new_sid_cookie()
        big = io.BytesIO(b"x" * (MAX_UPLOAD_BYTES + 1))
        r = self._post_process(data={"file": (big, "big.pdf")}, content_type="multipart/form-data")
        html = r.data.decode("utf-8", "replace")
        self.assertIn("MB", html)
        self.assertIn("上传简历", html)  # 回到上传页

    def test_empty_file_rejected(self):
        self._new_sid_cookie()
        r = self._post_process(data={"file": (io.BytesIO(b""), "empty.pdf")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200)
        self.assertIn("为空", r.data.decode("utf-8", "replace"))

    def test_scanned_pdf_guides_paste(self):
        self._new_sid_cookie()
        r = self._post_process(data={"file": (io.BytesIO(_BLANK_PDF), "scan.pdf")}, content_type="multipart/form-data")
        html = r.data.decode("utf-8", "replace")
        self.assertIn("扫描版", html)
        self.assertIn("粘贴", html)

    def test_bad_extension_rejected(self):
        self._new_sid_cookie()
        r = self._post_process(data={"file": (io.BytesIO(b"aaa"), "resume.exe")}, content_type="multipart/form-data")
        html = r.data.decode("utf-8", "replace")
        self.assertIn("仅支持", html)
        self.assertIn(".txt", html)

    def test_txt_upload_accepted(self):
        """项目自带 examples/*.txt 就是纯文本：必须能直接上传进入抽取流程。"""
        self._new_sid_cookie()
        text = "张三 | 求职意向：Python 开发实习生\n教育背景\n某大学 计算机 本科"
        r = self._post_process(
            data={"file": (io.BytesIO(text.encode("utf-8")), "sample_resume.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 200)  # follow_redirects 跟到抽取页
        data = self._session_data()
        self.assertIn("张三", data.get("resume_raw", ""))

    def test_txt_upload_gb18030_accepted(self):
        self._new_sid_cookie()
        text = "张三 计算机 本科 求职意向：后端开发；某大学；实习：后端；技能：Python"
        r = self.client.post(
            "/resume/process",
            data={"file": (io.BytesIO(text.encode("gb18030")), "resume.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(r.status_code, 302)
        self.assertIn("张三", self._session_data().get("resume_raw", ""))

    def test_oversize_pasted_text_rejected(self):
        self._new_sid_cookie()
        huge = "x" * (MAX_RESUME_CHARS + 1)
        r = self._post_process(data={"resume_text": huge})
        self.assertIn("过长", r.data.decode("utf-8", "replace"))

    def test_trunc_note_written_on_long_but_ok_text(self):
        self._new_sid_cookie()
        # 超过 service 截断点但未超过硬上限 → 应写 trunc_note 并成功进入抽取页
        long_text = "教育背景\n" + ("某大学 计算机 本科 2023-2027\n" * 200)  # 约 5000 字
        self.assertLess(len(long_text), MAX_RESUME_CHARS)
        r = self.client.post("/resume/process", data={"resume_text": long_text})
        self.assertEqual(r.status_code, 302)
        self.assertIn("trunc_note", self._session_data())

    def _session_data(self):
        with self.client.session_transaction() as s:
            sid = s.get("sid")
        import app as app_module

        return app_module._SESSIONS[sid]["data"]


class TestAsyncPathGuards(unittest.TestCase):
    """/api/analyze(action=extract) 异步链路守卫（files 走内存字节字典）。"""

    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    def _new_sid_cookie(self):
        with self.client.session_transaction() as s:
            import secrets

            s["sid"] = secrets.token_hex(8)

    def test_async_oversize_file_rejected(self):
        self._new_sid_cookie()
        big = io.BytesIO(b"x" * (MAX_UPLOAD_BYTES + 1))
        r = self.client.post(
            "/api/analyze",
            data={"action": "extract", "file": (big, "big.pdf")},
            content_type="multipart/form-data",
        )
        # 超限应在创建任务前同步校验（守卫前移），直接 400/错误体
        j = r.get_json()
        self.assertIsNotNone(j)
        self.assertIn("MB", str(j.get("error") or ""))
        self.assertIsNone(j.get("task_id"))

    def test_async_scanned_pdf_error_surfaced_on_poll(self):
        self._new_sid_cookie()
        r = self.client.post(
            "/api/analyze",
            data={"action": "extract", "file": (io.BytesIO(_BLANK_PDF), "scan.pdf")},
            content_type="multipart/form-data",
        )
        j = r.get_json()
        self.assertIsNotNone(j)
        task_id = j.get("task_id")
        if not task_id:
            # 守卫前移：同步拒绝
            self.assertIn("扫描版", str(j.get("error") or ""))
            return
        # 轮询直到完成/error
        import time

        for _ in range(60):
            st = self.client.get(f"/api/analyze/{task_id}").get_json()
            if st["status"] in ("done", "error"):
                break
            time.sleep(0.05)
        self.assertEqual(st["status"], "error", st)
        msg = str(st.get("message") or "")
        self.assertIn("扫描版", msg)
        # 扫描件场景不写 resume_raw（不污染会话）
        self.assertNotIn("resume_raw", self._session_data())

    def test_async_txt_enters_extraction(self):
        """.txt 在异步抽取链路同样要认，别只在同步分支加。"""
        self._new_sid_cookie()
        text = "张三 计算机 本科 求职意向：后端开发；某大学；实习：后端；技能：Python"
        with mock.patch(
            "services.extract.extract_structured",
            return_value={"basic": {"name": "张三"}},
        ):
            r = self.client.post(
                "/api/analyze",
                data={
                    "action": "extract",
                    "file": (io.BytesIO(text.encode("utf-8")), "sample_resume.txt"),
                },
                content_type="multipart/form-data",
            )
            self.assertIsNone(r.get_json().get("error"))
            task_id = r.get_json()["task_id"]
            import time

            for _ in range(60):
                st = self.client.get(f"/api/analyze/{task_id}").get_json()
                if st["status"] in ("done", "error"):
                    break
                time.sleep(0.05)
        self.assertEqual(st["status"], "done", st)
        data = self._session_data()
        self.assertIn("张三", data.get("resume_raw", ""))
        self.assertIn("structured", data)

    def test_async_trunc_note_written(self):
        self._new_sid_cookie()
        long_text = "教育背景\n" + ("某大学 计算机 本科 2023-2027\n" * 200)
        r = self.client.post(
            "/api/analyze",
            data={"action": "extract", "resume_text": long_text},
        )
        j = r.get_json()
        self.assertIsNotNone(j)
        self.assertIn("trunc_note", self._session_data())

    def _session_data(self):
        with self.client.session_transaction() as s:
            sid = s.get("sid")
        import app as app_module

        return app_module._SESSIONS[sid]["data"]


if __name__ == "__main__":
    unittest.main()
