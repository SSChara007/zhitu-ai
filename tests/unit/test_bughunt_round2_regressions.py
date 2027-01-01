# -*- coding: utf-8 -*-
"""回归：第二轮修复（#2 #3 #7 #10 #11）。

这些都属于"页面照常工作、结果是错的"：上传空文件用了旧简历、
只改整段文本框被忽略、换简历后旧抽取结果还在、耗时永远显示 0 秒、
重置后缓存留下孤儿。
"""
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
        self.tmp = tempfile.mkdtemp(prefix="zhitu_r2_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, data):
        import app as m

        sid = "r2-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c, sid


class TextareaOverrideTest(_Base):
    """只改「整段编辑」文本框时，用户改的内容必须真的生效。"""

    def _plain(self):
        from services.resume_form import assemble_resume_text

        return assemble_resume_text({"name": "旧名字", "school": "旧学校"})

    def test_textarea_only_edit_wins(self):
        plain = self._plain()
        c, sid = self._client({"resume_plain": plain, "resume_raw": plain})
        c.post(
            "/resume/update",
            data={"name": "旧名字", "school": "旧学校", "resume_text": "完全不同的新全文"},
            follow_redirects=False,
        )
        import app as m

        self.assertEqual(m._SESSIONS[sid]["data"].get("resume_plain"), "完全不同的新全文")

    def test_field_edit_still_wins_when_fields_changed(self):
        plain = self._plain()
        c, sid = self._client({"resume_plain": plain, "resume_raw": plain})
        c.post(
            "/resume/update",
            data={"name": "新名字", "school": "旧学校", "resume_text": plain},
            follow_redirects=False,
        )
        import app as m

        got = m._SESSIONS[sid]["data"].get("resume_plain")
        self.assertIn("新名字", got)
        self.assertNotIn("新全文", got)


class EmptyUploadRejectedTest(_Base):
    def test_sync_empty_file_rejected(self):
        import io

        c, sid = self._client({"resume_plain": "旧简历", "resume_raw": "旧简历"})
        with mock.patch("config.check_api_key", return_value=(True, "")):
            r = c.post(
                "/resume/process",
                data={"file": (io.BytesIO(b""), "cv.txt")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        import app as m

        self.assertIn("文件为空", r.get_data(as_text=True))
        self.assertEqual(m._SESSIONS[sid]["data"].get("resume_plain"), "旧简历")


class StaleExtractionClearedTest(_Base):
    def test_new_resume_clears_old_extraction(self):
        c, sid = self._client({
            "resume_plain": "旧简历正文",
            "resume_raw": "旧简历正文",
            "structured": {"basic": {"name": "旧名字"}},
            "resume_origin": "build",
        })
        with mock.patch("config.check_api_key", return_value=(True, "")):
            c.post("/resume/process",
                   data={"resume_text": "新简历正文；某大学 计算机；实习：后端；技能：Python"},
                   follow_redirects=False)
        import app as m

        data = m._SESSIONS[sid]["data"]
        self.assertIsNone(data.get("resume_plain"), "旧抽取结果没清，抽取失败时会显示旧简历")
        self.assertNotIn("resume_origin", data)
        self.assertNotIn("structured", data)


class ResetDropsCacheTest(_Base):
    def test_reset_clears_session_cache(self):
        from services import cache_util

        c, sid = self._client({})
        cache_util.cached(sid, "diagnose", ("简历",), lambda: {"score": 70})
        self.assertIn(sid, cache_util._CACHE)
        c.post("/reset", follow_redirects=False)
        self.assertNotIn(sid, cache_util._CACHE)


class ElapsedHiddenWhenUnknownTest(_Base):
    def test_zero_elapsed_not_rendered(self):
        c, _ = self._client({
            "resume_plain": "张三",
            "jd": "后端",
            "diagnosis": {"score": 60, "issues": [], "keywords": []},
        })
        html = c.get("/diagnosis", follow_redirects=True).get_data(as_text=True)
        # 文案还在 DOM 里，但整行是 hidden 的：用户不会看到"耗时 0 秒"
        self.assertIn('class="timing" hidden', html)


if __name__ == "__main__":
    unittest.main()
