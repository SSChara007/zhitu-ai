# -*- coding: utf-8 -*-
"""异步表单主路径的「同步做了、异步漏了」回归测试。

复现的两条真实故障：
1) 简历解析页点「保存并去诊断」：表单提交逐字段输入，异步 runner 却只读
   整段 resume_text（页面预填的旧全文）→ 用户修改被静默丢弃。
2) JD 页上传 PDF：异步 runner 完全忽略 files，只看文本框 → 明明传了文件，
   却提示「请粘贴岗位 JD」。

两条都必须真正走 POST /api/analyze + 轮询，而不是直接调 runner——只有走完整
路由才能覆盖「form 在请求线程被快照、后台线程再解析」这类切分点。

用法：python tests/unit/test_async_form_parity.py
"""
import io
import os
import sys
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import app as app_module  # noqa: E402
from services import cache_util  # noqa: E402

_PAD = "；某大学 计算机；实习：某公司后端；技能：Python / Flask"
_OLD_RESUME = "【基本信息】\n姓名：旧名字\n学校：旧学校\n\n【技能】\nPython"
_DIAGNOSIS = {"score": 77, "summary": "基于新简历的诊断", "issues": []}
_MATCH = {
    "score": 81,
    "rating": "较匹配",
    "score_reason": "技能方向一致",
    "matched_keywords": ["Python"],
    "missing_keywords": ["SQL"],
    "improvements": ["补充量化结果"],
}


def _make_pdf(*lines: str) -> bytes:
    """生成一份带文字层的真实 PDF（reportlab 已是项目依赖，不新增依赖）。"""
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 760
    for line in lines:
        c.drawString(72, y, line)
        y -= 20
    c.save()
    return buf.getvalue()


class AsyncFormParityBase(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.app.config["TESTING"] = True
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()

        self.sid = "t" + uuid.uuid4().hex[:8]
        self.client = self.app.test_client()
        with self.client.session_transaction() as s:
            s["sid"] = self.sid
        self._seed()

    def tearDown(self):
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()

    def _seed(self, extra=None):
        data = {"resume_plain": _OLD_RESUME, "resume_raw": _OLD_RESUME}
        data.update(extra or {})
        app_module._SESSIONS[self.sid] = {"_created_at": time.time(), "data": data}
        return data

    def _data(self):
        return app_module._SESSIONS[self.sid]["data"]

    def _poll(self, task_id, timeout=15):
        deadline = time.time() + timeout
        st = None
        while time.time() < deadline:
            st = self.client.get(f"/api/analyze/{task_id}").get_json()
            if st["status"] in ("done", "error"):
                return st
            time.sleep(0.02)
        self.fail(f"异步任务未在 {timeout}s 内结束：{st}")

    # 后台线程在任务结束后仍可能写缓存/任务状态；给轮询返回后一个极短的缓冲，
    # 让 tearDown 清理时不会和后台线程互相干扰。
    @staticmethod
    def _settle():
        time.sleep(0.05)


class TestAsyncDiagnoseUsesEditedFields(AsyncFormParityBase):
    def _post_edited_fields(self):
        """模拟 resume_view 的真实提交：逐字段输入，不带 resume_text。"""
        return self.client.post(
            "/api/analyze",
            data={
                "action": "diagnose",
                "name": "新名字",
                "phone": "13900000000",
                "email": "new@example.com",
                "school": "新学校",
                "major": "新专业",
                "degree": "硕士",
                "graduation_year": "2027",
                "edu_time[]": ["2023-2027"],
                "edu_school[]": ["新学校"],
                "edu_major[]": ["新专业"],
                "exp_time[]": ["2025.06-2025.09"],
                "exp_org[]": ["新公司"],
                "exp_role[]": ["后端开发实习生"],
                "exp_detail[]": ["负责订单接口开发"],
                "proj_time[]": ["2024.10-2025.01"],
                "proj_name[]": ["新项目"],
                "proj_role[]": ["负责人"],
                "proj_detail[]": ["用 Flask 完成接口"],
                "skills[]": ["Python", "SQL"],
                "summary": "新自我评价",
            },
        )

    def test_edited_fields_reach_session_and_diagnosis(self):
        calls = []

        def fake_diagnose(plain):
            calls.append(plain)
            return dict(_DIAGNOSIS)

        with mock.patch("services.diagnosis.diagnose", side_effect=fake_diagnose), \
                mock.patch("routes_analyze.safe_append_trail"):
            r = self._post_edited_fields()
            j = r.get_json()
            self.assertEqual(r.status_code, 200, j)
            st = self._poll(j["task_id"])

        self.assertEqual(st["status"], "done", st)
        data = self._data()
        plain = data.get("resume_plain", "")
        # 逐字段输入（含重复字段 [] 的全部行）必须被组装进会话正文
        for piece in ("新名字", "新学校", "新公司", "新项目", "Python、SQL", "新自我评价"):
            self.assertIn(piece, plain)
        self.assertNotIn("旧名字", plain)
        # 诊断必须基于新正文重算，而不是复用会话里的旧结果
        self.assertEqual(data["diagnosis"], _DIAGNOSIS)
        self.assertEqual(len(calls), 1)
        self.assertIn("新名字", calls[0])

    def test_editing_resume_clears_stale_downstream(self):
        self._seed(
            {
                "structured": {"basic": {"name": "旧名字"}},
                "diagnosis": {"score": 10, "summary": "旧诊断", "issues": []},
                "jd": "旧 JD",
                "match": {"score": 1},
                "questions": [{"id": "q1", "q": "旧题"}],
                "answers": [{"question": "旧题", "answer": "旧答案"}],
                "report": {"overall_score": 1},
                "interview_state": {"exchanges": []},
                "train": {"q1": []},
                "optimized": "旧优化稿",
            }
        )

        with mock.patch("services.diagnosis.diagnose", return_value=dict(_DIAGNOSIS)), \
                mock.patch("routes_analyze.safe_append_trail"):
            r = self._post_edited_fields()
            st = self._poll(r.get_json()["task_id"])

        self.assertEqual(st["status"], "done", st)
        data = self._data()
        # 简历变了：旧匹配/题目/报告/训练/优化稿都不能继续沿用
        for key in ("match", "questions", "report", "train", "answers",
                    "interview_state", "optimized", "jd", "structured"):
            self.assertNotIn(key, data, f"{key} 应随简历编辑失效")
        self.assertEqual(data["diagnosis"], _DIAGNOSIS)


class TestAsyncMatchAcceptsUploadedFile(AsyncFormParityBase):
    def test_uploaded_pdf_is_parsed_and_matched(self):
        self._seed()
        pdf = _make_pdf(
            "Python backend intern",
            "Requirements: Flask, SQL, Git",
            "Responsibilities: build REST APIs",
        )

        with mock.patch("services.matching.match_jd", return_value=dict(_MATCH)) as fake_match:
            r = self.client.post(
                "/api/analyze",
                data={"action": "match", "file": (io.BytesIO(pdf), "jd.pdf")},
                content_type="multipart/form-data",
            )
            j = r.get_json()
            self.assertEqual(r.status_code, 200, j)
            st = self._poll(j["task_id"])

        self.assertEqual(st["status"], "done", st)
        data = self._data()
        self.assertIn("Python", data.get("jd", ""))
        self.assertIn("Flask", data.get("jd", ""))
        self.assertEqual(data.get("match"), _MATCH)
        # 匹配器拿到的必须是文件里的 JD，而不是空串
        self.assertIn("Flask", fake_match.call_args[0][1])

    def test_missing_file_and_text_uses_sync_error_message(self):
        self._seed()
        r = self.client.post("/api/analyze", data={"action": "match"})
        j = r.get_json()
        # 缺输入不是 500：任务创建成功，错误经轮询返回（与前端错误面板契约一致）
        self.assertEqual(r.status_code, 200, j)
        st = self._poll(j["task_id"])
        self.assertEqual(st["status"], "error", st)
        self.assertIn("请上传 JD 文件或直接粘贴岗位 JD", st.get("message") or "")
        self.assertNotIn("match", self._data())


class TestAsyncExtractCacheInvalidation(AsyncFormParityBase):
    def test_new_resume_drops_stale_sid_cache(self):
        """异步上传新简历也要传 sid 清缓存，否则旧简历的抽取/诊断结果会被复用。"""
        self._seed({"structured": {"basic": {"name": "旧名字"}}})
        # 预置一条旧 sid 缓存：修复前 invalidate 没传 sid，它会在新简历上传后存活。
        cache_util.put(self.sid, "old-entry", "旧结果")

        with mock.patch(
            "services.extract.extract_structured",
            return_value={"basic": {"name": "新名字"}},
        ), mock.patch("services.extract.format_plain", return_value="新简历正文"):
            r = self.client.post(
                "/api/analyze",
                data={"action": "extract", "resume_text": "新名字 新学校 新经历" + _PAD},
            )
            st = self._poll(r.get_json()["task_id"])

        self.assertEqual(st["status"], "done", st)
        bucket = cache_util._CACHE.get(self.sid) or {}
        self.assertNotIn("old-entry", bucket, "换简历后旧缓存必须被清掉")


class TestAsyncMatchJdGuard(AsyncFormParityBase):
    def test_overlong_jd_is_rejected_like_sync(self):
        from resume_parser import MAX_RESUME_CHARS

        self._seed()
        jd = "岗" * (MAX_RESUME_CHARS + 1)
        r = self.client.post("/api/analyze", data={"action": "match", "jd": jd})
        st = self._poll(r.get_json()["task_id"])

        self.assertEqual(st["status"], "error", st)
        self.assertIn("JD 文本过长", st.get("message") or "")
        self.assertNotIn("match", self._data())

    def test_truncation_note_written_and_visible_on_match_page(self):
        from resume_parser import SERVICE_INPUT_LIMIT

        self._seed()
        jd = "岗" * (SERVICE_INPUT_LIMIT + 1)
        with mock.patch("services.matching.match_jd", return_value=dict(_MATCH)):
            r = self.client.post("/api/analyze", data={"action": "match", "jd": jd})
            st = self._poll(r.get_json()["task_id"])

        self.assertEqual(st["status"], "done", st)
        note = self._data().get("trunc_note") or ""
        self.assertIn("截取前", note)
        # 结果页必须真的把提示渲染出来（会话里有值不等于用户看得到）
        page = self.client.get("/match")
        self.assertEqual(page.status_code, 200)
        self.assertIn("截取前", page.get_data(as_text=True))


class TestAsyncQuestionsFollowupMode(AsyncFormParityBase):
    _QUESTIONS = [{"id": "q1", "q": "请介绍一下自己", "category": "行为面"}]

    def test_defaults_to_deep_like_sync(self):
        self._seed({"jd": "后端开发实习生，要求 Python"})
        with mock.patch(
            "services.interview.generate_questions", return_value=list(self._QUESTIONS)
        ):
            r = self.client.post("/api/analyze", data={"action": "questions"})
            st = self._poll(r.get_json()["task_id"])

        self.assertEqual(st["status"], "done", st)
        self.assertEqual(self._data().get("followup_mode"), "deep")

    def test_keeps_user_selected_mode(self):
        self._seed({"jd": "后端开发实习生，要求 Python", "followup_mode": "quick"})
        with mock.patch(
            "services.interview.generate_questions", return_value=list(self._QUESTIONS)
        ):
            r = self.client.post("/api/analyze", data={"action": "questions"})
            st = self._poll(r.get_json()["task_id"])

        self.assertEqual(st["status"], "done", st)
        self.assertEqual(self._data().get("followup_mode"), "quick")


class TestSyncPathsStillWork(AsyncFormParityBase):
    """同步路由改用共享函数后行为不变（补充既有 e2e/单测）。"""

    def test_sync_resume_update_still_assembles_fields(self):
        r = self.client.post(
            "/resume/update",
            data={"name": "同步新名字", "school": "同步新学校", "skills[]": ["Python", "SQL"]},
        )
        self.assertEqual(r.status_code, 302)
        plain = self._data()["resume_plain"]
        self.assertIn("同步新名字", plain)
        self.assertIn("Python、SQL", plain)
        self.assertNotIn("旧名字", plain)

    def test_sync_jd_match_still_parses_pdf(self):
        pdf = _make_pdf("Data analyst intern", "Requirements: SQL, Excel")
        with mock.patch("config.check_api_key", return_value=(True, "")), \
                mock.patch("services.matching.match_jd", return_value=dict(_MATCH)):
            r = self.client.post(
                "/jd/match",
                data={"file": (io.BytesIO(pdf), "jd.pdf")},
                content_type="multipart/form-data",
            )
        self.assertEqual(r.status_code, 200)
        self.assertIn("SQL", self._data().get("jd", ""))


if __name__ == "__main__":
    unittest.main()
