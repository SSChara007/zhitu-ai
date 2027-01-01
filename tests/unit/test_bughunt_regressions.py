# -*- coding: utf-8 -*-
"""回归：这轮"躲过 593 条测试"的五个问题。

每一条都是真实使用中会发生的，而不是理论边界：
报告页拿到畸形数据会 500、Key 只来自环境变量时重置无效、
换平台点「先测一下」会把已保存的 Key 发给别家、
同一份简历再保存一次会清空整套结果、从进度页转一圈回来面试进度没了。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402

RESUME = "张三\n某大学 计算机 本科\n技能：Python"


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_data = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_reg_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old_data is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old_data
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, data):
        import app as m

        sid = "reg-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {
            "_created_at": time.time(),
            "_last_seen": time.time(),
            "data": data,
        }
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c, sid


class ReportRobustnessTest(_Base):
    def test_malformed_report_does_not_500(self):
        """会话里的 report 一旦畸形（旧版本遗留/手工改过），报告页不能崩。"""
        for bad in (
            {"per_question": None},
            {"per_question": "oops"},
            {"per_question": ["a", "b"]},
            {},
            None,
            [],
        ):
            c, _ = self._client({"resume_plain": RESUME, "jd": "后端", "report": bad})
            r = c.get("/interview", follow_redirects=False)
            self.assertLess(r.status_code, 500, f"报告页在 report={bad!r} 时崩了")


class ResetFromEnvTest(_Base):
    def test_reset_works_when_key_only_comes_from_env(self):
        """Key 只在环境变量里时，重置也必须让输入框回来。"""
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-envonly-0000000000000000000000"}):
            config.reload_api_key()
            c, _ = self._client({})
            r = c.post("/api_key/reset", follow_redirects=True)
            html = r.get_data(as_text=True)
            self.assertIn("粘贴你的 API Key", html)
            self.assertNotIn("请手动删除", html)


class ProbeDoesNotLeakKeyTest(_Base):
    def test_empty_key_with_other_target_is_refused(self):
        """Key 留空却换了平台/地址时，不能拿已保存的 Key 去连新地址。"""
        config.save_api_key("sk-MY-SAVED-KEY", "siliconflow")
        config.reload_api_key()
        called = []
        with mock.patch("llm.chat", side_effect=lambda *a, **k: called.append(1) or "ok"):
            c, _ = self._client({})
            c.post(
                "/api_key/test",
                data={
                    "api_key": "",
                    "provider": "custom",
                    "base_url": "https://api.moonshot.cn/v1",
                    "model": "moonshot-v1-8k",
                },
                follow_redirects=True,
            )
        self.assertFalse(called, "已保存的 Key 被发到了另一家服务商的地址")

    def test_probing_current_config_still_works(self):
        config.save_api_key("sk-MY-SAVED-KEY", "siliconflow")
        config.reload_api_key()
        called = []
        with mock.patch("llm.chat", side_effect=lambda *a, **k: called.append(1) or "ok"):
            c, _ = self._client({})
            c.post("/api_key/test", data={"api_key": ""}, follow_redirects=True)
        self.assertTrue(called, "只测当前配置时不该被拦住")


class UnchangedResumeKeepsResultsTest(_Base):
    DOWNSTREAM = ("diagnosis", "jd", "match", "questions", "report")

    def _data(self):
        return {
            "resume_plain": RESUME,
            "resume_raw": RESUME,
            "diagnosis": {"score": 66},
            "jd": "后端",
            "match": {"score": 70},
            "questions": [{"id": "q1", "q": "题"}],
            "report": {"per_question": []},
        }

    def _kept(self, route, text):
        c, sid = self._client(self._data())
        with mock.patch("config.check_api_key", return_value=(True, "")):
            c.post(route, data={"resume_text": text}, follow_redirects=False)
        import app as m

        data = m._SESSIONS[sid]["data"]
        return sorted(k for k in data if k in self.DOWNSTREAM)

    def test_unchanged_save_keeps_everything(self):
        for route in ("/resume/process", "/resume/update"):
            self.assertEqual(
                self._kept(route, RESUME), sorted(self.DOWNSTREAM),
                f"{route}：内容没变却把下游结果清空了",
            )

    def test_real_edit_still_invalidates(self):
        for route in ("/resume/process", "/resume/update"):
            self.assertEqual(
                self._kept(route, RESUME + " 新增一段"), [],
                f"{route}：内容变了却没有作废旧结果",
            )


class InterviewProgressKeptTest(_Base):
    def test_revisit_keeps_in_progress_answers(self):
        """从进度页点「去模拟面试」回来，不能把已答内容清掉。"""
        qs = [{"id": "q1", "q": "自我介绍"}, {"id": "q2", "q": "项目经历"}]
        data = {
            "resume_plain": RESUME,
            "jd": "后端",
            "questions": qs,
            "interview_state": {
                "idx": 1,
                "exchanges": [{"qid": "q1", "turns": [{"role": "user", "text": "hi"}]}],
            },
            "answers": {"q1": "hi"},
        }
        c, sid = self._client(data)
        with mock.patch("services.interview.generate_questions", return_value=qs):
            c.get("/interview/start", follow_redirects=False)
        import app as m

        after = m._SESSIONS[sid]["data"]
        self.assertEqual(after["interview_state"].get("idx"), 1, "面试进度被重置了")
        self.assertTrue(after["interview_state"].get("exchanges"))
        self.assertIn("answers", after)


if __name__ == "__main__":
    unittest.main()
