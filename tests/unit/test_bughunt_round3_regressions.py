# -*- coding: utf-8 -*-
"""回归：第三轮的四个修复。

跨站写请求、越界评分、导出缺题干、知识库损坏被覆盖。
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_r3_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, data=None):
        import app as m

        sid = "r3-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data or {}}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c, sid


class CrossSiteWriteTest(_Base):
    def test_foreign_origin_is_rejected(self):
        """别的网页往 localhost 提交表单，必须被拒——否则能改写用户的接口地址。"""
        import config

        config.save_api_key("sk-legit", "deepseek")
        config.reload_api_key()
        c, _ = self._client()
        r = c.post(
            "/api_key",
            data={"api_key": "sk-evil", "provider": "custom",
                  "base_url": "https://evil.example.com/v1", "model": "x"},
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(r.status_code, 403)
        self.assertNotEqual(config._load_local_config().get("base_url"), "https://evil.example.com/v1")

    def test_local_origin_is_allowed(self):
        c, _ = self._client()
        r = c.post("/resume/process", data={"resume_text": "张三"},
                   headers={"Origin": "http://127.0.0.1:5000"})
        self.assertLess(r.status_code, 400)

    def test_requests_without_origin_still_work(self):
        """脚本/测试不带 Origin，不能误伤。"""
        c, _ = self._client()
        r = c.post("/resume/process", data={"resume_text": "张三"})
        self.assertLess(r.status_code, 400)


class ScoreClampTest(_Base):
    def test_out_of_range_scores_are_clamped(self):
        for raw, expect in ((120, "100"), (-5, "0"), (None, "—"), ("88", "88")):
            c, _ = self._client({
                "resume_plain": "张三",
                "diagnosis": {"score": raw, "issues": [], "keywords": []},
            })
            html = c.get("/diagnosis", follow_redirects=True).get_data(as_text=True)
            self.assertIn(f'class="score-ring">{expect}<', html, f"score={raw!r} 渲染错了")
            self.assertNotIn("--sw: 120%", html)


class ExportHasQuestionTextTest(_Base):
    def test_exported_report_contains_the_question(self):
        """导出的报告只有 q1/q2 的话，读者不知道这题问的是什么。"""
        import io

        from docx import Document

        c, _ = self._client({
            "resume_plain": "张三",
            "jd": "后端",
            "questions": [{"id": "q1", "q": "请做一下自我介绍"}],
            "report": {"overall_score": 80, "summary": "不错",
                       "per_question": [{"id": "q1", "score": 75, "comment": "清楚"}]},
        })
        r = c.get("/report/download/docx")
        self.assertEqual(r.status_code, 200)
        doc = Document(io.BytesIO(r.data))
        text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("请做一下自我介绍", text)
        self.assertNotIn("◘ q1", text)


class CorruptKnowledgeBaseTest(_Base):
    def _corrupt(self):
        """把「库文件」指向临时目录里的坏文件。

        注意：源码运行时 knowledge_base/ 就是仓库目录，直接写会把真实题库写坏
        （我已经这样弄坏过两次，每次都得 git checkout 恢复）。所以这里替换
        kb_admin 的读写路径，绝不碰仓库文件。
        """
        from services import kb_admin

        spec = kb_admin._lib_spec("questions")
        fake = Path(self.tmp) / "kb" / spec["filename"]
        fake.parent.mkdir(parents=True, exist_ok=True)
        fake.write_text("{ 坏 JSON", encoding="utf-8")
        self._patches = [
            mock.patch.object(kb_admin, "_read_path", return_value=str(fake)),
            mock.patch.object(kb_admin, "_path", return_value=str(fake)),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])
        return kb_admin, fake

    def test_corrupt_file_is_not_silently_empty_and_not_overwritten(self):
        kb_admin, path = self._corrupt()
        self.assertEqual(kb_admin.list_items("questions"), [])
        self.assertTrue(kb_admin.last_error(), "损坏必须能被页面看见，否则会被当成空库")
        ok, errs = kb_admin.update_item(
            "questions", 0, {"id": "q1", "q": "新题", "category": "行为面", "tags": ["a"]}
        )
        self.assertFalse(ok)
        self.assertIn("损坏", errs[0])
        self.assertEqual(path.read_text(encoding="utf-8"), "{ 坏 JSON", "损坏文件被覆盖了")


if __name__ == "__main__":
    unittest.main()
