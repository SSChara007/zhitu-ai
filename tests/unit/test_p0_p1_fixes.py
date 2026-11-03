# -*- coding: utf-8 -*-
"""P0/P1 缺陷回归：导出清洗、PDF 缺字、知识库原子写、重复题号、空题库提示、上传限读。

这些用例都从“用户会不会卡住 / 会不会拿到错的东西”出发：
- 控制字符不能让 Word/PDF 导出失败；
- PDF 缺字形要省略并明示，不能静默写 NUL；
- 知识库写盘中断不能留下半个 JSON；
- 重复题号不能把第一题的回答/分数挂到第二题；
- 题库为空要给可点的知识库链接，而不是磁盘路径；
- 超大上传要在读满前拒绝。

用法：python tests/unit/test_p0_p1_fixes.py
"""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config
import services.interview as iv
from llm import LLMError
from services import kb_admin
from services.export import _register_cjk_font, text_to_docx, text_to_pdf
from web.resume import (
    MAX_UPLOAD_BYTES,
    _MULTIPART_OVERHEAD,
    _read_upload_limited,
)

_CJK_OK = _register_cjk_font()[1]


def _pdf_text(pdf_bytes: bytes) -> tuple[str, dict]:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        text = pdf.pages[0].extract_text() or ""
        meta = dict(pdf.metadata or {})
    return text, meta


class TestDocxControlChars(unittest.TestCase):
    def test_docx_survives_control_characters_and_sets_properties(self):
        body = "优化后简历\x00 第一行\x0b第二行\x1f结束"
        title = "职途AI · 个人报告\x00"
        data = text_to_docx(body, title=title)

        self.assertEqual(data[:2], b"PK")
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            document = zf.read("word/document.xml").decode("utf-8")
            core = zf.read("docProps/core.xml").decode("utf-8")

        # 正文/标题都写进去了，非法控制字符被清掉（换行仍可读）。
        self.assertIn("优化后简历", document)
        self.assertIn("职途AI · 个人报告", document)
        self.assertNotIn("\x00", document)
        self.assertNotIn("\x0b", document)
        self.assertNotIn("\x1f", document)

        # 文档属性不能暴露 python-docx 库名。
        self.assertIn("职途AI", core)
        self.assertIn("个人报告", core)
        self.assertNotIn("python-docx", core)


@unittest.skipUnless(_CJK_OK, "当前环境没有可注册的中文字体")
class TestPdfMissingGlyphs(unittest.TestCase):
    def test_unrenderable_chars_are_omitted_with_a_note(self):
        text, meta = _pdf_text(
            text_to_pdf("中文报告完好 🎓🎓 结束", title="职途AI · 测试报告")
        )
        self.assertIn("中文报告完好", text)
        self.assertIn("结束", text)
        # emoji 被省略并计数；不能再出现 reportlab 缺字形时写出的 NUL。
        self.assertIn("省略了 2 个无法显示的字符", text)
        self.assertNotIn("🎓", text)
        self.assertNotIn("\x00", text)

        # 文档属性同样是产品名与报告标题。
        self.assertEqual(meta.get("Author"), "职途AI")
        self.assertEqual(meta.get("Creator"), "职途AI")
        self.assertEqual(meta.get("Producer"), "职途AI")
        self.assertIn("测试报告", meta.get("Title") or "")

    def test_no_note_when_everything_is_renderable(self):
        text, _meta = _pdf_text(text_to_pdf("纯中文报告\n第二行", title="标题"))
        self.assertIn("纯中文报告", text)
        self.assertNotIn("省略了", text)

    def test_control_chars_do_not_crash_pdf(self):
        text, _meta = _pdf_text(
            text_to_pdf("第一行\x00\x0b\x1f第二行", title="标题")
        )
        self.assertIn("第一行", text)
        self.assertIn("第二行", text)
        self.assertNotIn("\x00", text)


class TestKbAtomicWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kb_atomic_")
        self._orig_resource_path = config.resource_path
        config.resource_path = lambda rel: os.path.join(self.tmp, rel)
        directory = os.path.join(self.tmp, "knowledge_base")
        os.makedirs(directory, exist_ok=True)
        self.path = os.path.join(directory, "seed_interview_questions.json")
        self.original = {
            "version": "1.0",
            "description": "test",
            "questions": [
                {"id": "q1", "category": "行为面", "tags": ["项目"], "q": "原题"}
            ],
        }
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.original, f, ensure_ascii=False, indent=2)
            f.write("\n")
        with open(self.path, "rb") as f:
            self.original_bytes = f.read()

    def tearDown(self):
        config.resource_path = self._orig_resource_path
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_failed_write_keeps_original_file_intact(self):
        spec = kb_admin.LIBS["questions"]
        new_data = {
            "version": "1.0",
            "description": "test",
            "questions": [
                {"id": "q1", "category": "行为面", "tags": ["项目"], "q": "新题"}
            ],
        }

        def broken_dump(obj, fp, **kwargs):
            fp.write('{"questions": [')   # 模拟写到一半
            raise RuntimeError("磁盘写满")

        with mock.patch.object(kb_admin.json, "dump", side_effect=broken_dump):
            with self.assertRaises(RuntimeError):
                kb_admin._write_all(spec, new_data)

        with open(self.path, "rb") as f:
            self.assertEqual(
                f.read(), self.original_bytes, "写入失败时原文件必须保持完整"
            )
        leftovers = [
            name for name in os.listdir(os.path.dirname(self.path))
            if name.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [], "失败后不能留下临时文件")

    def test_successful_write_replaces_file(self):
        spec = kb_admin.LIBS["questions"]
        new_data = {
            "version": "1.0",
            "description": "test",
            "questions": [
                {"id": "q2", "category": "专业面", "tags": ["技能"], "q": "新题"}
            ],
        }
        kb_admin._write_all(spec, new_data)
        with open(self.path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), new_data)


class TestDuplicateQuestionIds(unittest.TestCase):
    def test_duplicate_ids_align_in_question_order(self):
        questions = [
            {"id": "q1", "q": "第一题", "category": "行为面"},
            {"id": "q1", "q": "第二题", "category": "专业面"},
        ]
        answers = [
            {"answer": "第一题的回答"},
            {"answer": "第二题的回答"},
        ]
        # 模型看到两行相同题号，只能按回传顺序返回；这里两条都带 q1。
        payload = {
            "overall_score": 60,
            "summary": "x",
            "per_question": [
                {"id": "q1", "score": 31, "comment": "第一题的点评"},
                {"id": "q1", "score": 72, "comment": "第二题的点评"},
            ],
        }
        chat_mock = mock.Mock(return_value=json.dumps(payload, ensure_ascii=False))
        with mock.patch.object(iv, "chat", chat_mock):
            report = iv.evaluate_answers(questions, answers)

        per = report["per_question"]
        self.assertEqual([p["score"] for p in per], [31, 72])
        self.assertEqual([p["comment"] for p in per], ["第一题的点评", "第二题的点评"])
        # 送进模型的材料也必须按位置配对，不能两道题都拿到第一份回答。
        prompt = chat_mock.call_args[0][1]
        self.assertIn("第一题的回答", prompt)
        self.assertIn("第二题的回答", prompt)

    def test_duplicate_ids_do_not_duplicate_the_first_answer_in_material(self):
        questions = [
            {"id": "q1", "q": "第一题", "category": "行为面"},
            {"id": "q1", "q": "第二题", "category": "专业面"},
        ]
        state = iv.init_state(questions)
        state["exchanges"][0]["turns"] = [{"role": "user", "text": "第一题的回答"}]
        state["exchanges"][1]["turns"] = [{"role": "user", "text": "第二题的回答"}]

        answers = iv.material_for_eval(questions, state)

        # 面试流程真实路径：两道题不能都取到第一份对话。
        self.assertEqual(answers[0]["turns"][0]["text"], "第一题的回答")
        self.assertEqual(answers[1]["turns"][0]["text"], "第二题的回答")

    def test_duplicate_ids_do_not_swallow_the_second_question(self):
        questions = [
            {"id": "q1", "q": "第一题", "category": "行为面"},
            {"id": "q1", "q": "第二题", "category": "专业面"},
            {"id": "q2", "q": "第三题", "category": "压力面"},
        ]
        answers = [{"answer": "答一"}, {"answer": "答二"}, {"answer": "答三"}]
        payload = {
            "overall_score": 60,
            "summary": "x",
            "per_question": [
                {"id": "q1", "score": 11},
                {"id": "q1", "score": 22},
                {"id": "q2", "score": 33},
            ],
        }
        with mock.patch.object(
            iv, "chat", return_value=json.dumps(payload, ensure_ascii=False)
        ):
            report = iv.evaluate_answers(questions, answers)
        self.assertEqual(
            [p["score"] for p in report["per_question"]], [11, 22, 33]
        )


class TestEmptyBankHint(unittest.TestCase):
    def test_service_message_does_not_leak_disk_path(self):
        with mock.patch("services.question_bank.generate", return_value=[]):
            with self.assertRaises(LLMError) as ctx:
                iv.generate_questions("简历正文", "岗位 JD")
        message = str(ctx.exception)
        self.assertIn("题库是空的", message)
        self.assertIn("知识库", message)
        self.assertNotIn("knowledge_base", message)
        self.assertNotIn(".json", message)
        self.assertEqual(ctx.exception.detail, iv.KB_EMPTY_DETAIL)


class TestEmptyBankRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False
        cls.client = cls.app.test_client()

    def _seed_resume_jd(self):
        import secrets

        import app as app_module

        with self.client.session_transaction() as s:
            s["sid"] = secrets.token_hex(8)
            sid = s["sid"]
        data = app_module._SESSIONS.setdefault(sid, {"data": {}})["data"]
        data["resume_plain"] = "姓名：张三\n教育背景\n某大学 计算机 本科"
        data["jd"] = "岗位：Python 开发实习生\n职责：后端接口开发"

    def test_empty_bank_flashes_a_clickable_kb_link(self):
        self._seed_resume_jd()
        with mock.patch("services.question_bank.generate", return_value=[]):
            response = self.client.get("/interview/start", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        html = response.data.decode("utf-8", "replace")
        self.assertIn("题库是空的", html)
        self.assertIn('<a href="/kb">', html)
        self.assertNotIn("seed_interview_questions.json", html)


class TestBoundedUploadRead(unittest.TestCase):
    def test_reader_stops_at_limit_plus_one(self):
        class CountingStream(io.BytesIO):
            def __init__(self, data):
                super().__init__(data)
                self.read_sizes = []

            def read(self, size=-1):
                self.read_sizes.append(size)
                return super().read(size)

        stream = CountingStream(b"x" * 10000)
        data = _read_upload_limited(stream, 1024)

        self.assertEqual(len(data), 1025)
        self.assertEqual(stream.tell(), 1025)
        self.assertLess(stream.tell(), 10000, "不能把整个文件读完")
        self.assertTrue(all(size <= 1025 for size in stream.read_sizes))

    def test_oversize_content_length_is_rejected_before_parsing(self):
        import secrets

        with self.client_session() as client:
            with client.session_transaction() as s:
                s["sid"] = secrets.token_hex(8)
            with mock.patch("web.resume._read_upload_limited") as reader:
                response = client.post(
                    "/resume/process",
                    data={"file": (io.BytesIO(b"small"), "resume.pdf")},
                    content_type="multipart/form-data",
                    environ_overrides={
                        "CONTENT_LENGTH": str(
                            MAX_UPLOAD_BYTES + _MULTIPART_OVERHEAD + 1
                        )
                    },
                    follow_redirects=True,
                )
        self.assertEqual(response.status_code, 200)
        self.assertIn("MB", response.data.decode("utf-8", "replace"))
        reader.assert_not_called()

    def client_session(self):
        import app as app_module

        app_module.app.config["TESTING"] = True
        client = app_module.app.test_client()
        return _ClientContext(client)


class _ClientContext:
    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    unittest.main()
