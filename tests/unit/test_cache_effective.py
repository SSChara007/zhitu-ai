# -*- coding: utf-8 -*-
"""缓存“真正生效”的端到端回归：同步路由 + 清理联动 + 单会话上限。

第 6 步之前只有异步 /api/analyze 接了 cache_util；同步路由（/resume/diagnosis、
/jd/match、/interview/start、/report/answer）每次都重新调模型，所谓“第二次秒开”
在直接访问/e2e 路径上并不成立。这里逐条锁住：
- 同步诊断/匹配/出题的命中与改简历后的 miss
- 换模型自动 miss（键里有 MODEL_NAME）
- 逐题范文缓存
- 单会话条目上限（FIFO 淘汰最早写入）
- 会话过期回收时缓存同步清理
- invalidate 只在确实清掉键时才清缓存

隔离：每个用例清空 _SESSIONS 与 cache_util._CACHE，不污染真实会话。
"""
import os
import sys
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import app as app_module  # noqa: E402
import config  # noqa: E402
from services import cache_util  # noqa: E402
from services.session_keys import invalidate  # noqa: E402

_DIAGNOSIS = {
    "score": 68,
    "summary": "内容完整度尚可，缺少量化结果。",
    "issues": [],
}
_MATCH = {
    "score": 72,
    "rating": "较匹配",
    "score_reason": "技能方向一致",
    "matched_keywords": ["Python"],
    "missing_keywords": ["SQL"],
    "improvements": ["补充项目量化结果"],
}
_QUESTIONS = [
    {"id": "q1", "q": "讲一个你独立解决的难题。", "category": "行为面", "focus": "问题解决"},
    {"id": "q2", "q": "HTTP 与 HTTPS 的区别？", "category": "专业面", "focus": "网络基础"},
]
_RESUME = "张三 计算机本科，做过订单系统性能优化。"
_JD = "Python 后端开发实习生，要求熟悉 SQL。"


class CacheTestBase(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.app.config["TESTING"] = True
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()

        self.sid = "sid-" + uuid.uuid4().hex[:8]
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["sid"] = self.sid
        app_module._SESSIONS[self.sid] = {
            "_created_at": time.time(),
            "data": {"resume_plain": _RESUME, "resume_raw": _RESUME, "jd": _JD},
        }

    def tearDown(self):
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()

    def _data(self):
        return app_module._SESSIONS[self.sid]["data"]

    def _cache_count(self, action, *inputs):
        return cache_util.get(self.sid, cache_util.make_key(action, *inputs))


class TestSyncDiagnosisCache(CacheTestBase):
    def test_second_diagnosis_hits_cache(self):
        calls = []

        def fake_diagnose(plain):
            calls.append(plain)
            return dict(_DIAGNOSIS)

        with mock.patch("services.diagnosis.diagnose", side_effect=fake_diagnose), \
                mock.patch("web.flow.safe_append_trail"):
            first = self.client.get("/resume/diagnosis")
            second = self.client.get("/resume/diagnosis")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(calls), 1, "同会话同简历第二次诊断必须命中缓存")
        # 两次页面都应有真实诊断结果（命中不是“拿到空结果”）
        for resp in (first, second):
            html = resp.get_data(as_text=True)
            self.assertIn("68", html)
            self.assertIn("缺少量化结果", html)

    def test_resume_change_misses_cache(self):
        calls = []

        def fake_diagnose(plain):
            calls.append(plain)
            return dict(_DIAGNOSIS)

        with mock.patch("services.diagnosis.diagnose", side_effect=fake_diagnose), \
                mock.patch("web.flow.safe_append_trail"):
            self.assertEqual(self.client.get("/resume/diagnosis").status_code, 200)
            # 改简历正文：同一个 sid，输入已不同 -> 必须重算
            self._data()["resume_plain"] = "李四 软件工程硕士，做过支付系统。"
            self.assertEqual(self.client.get("/resume/diagnosis").status_code, 200)

        self.assertEqual(len(calls), 2)

    def test_model_switch_misses_cache(self):
        calls = []

        def fake_diagnose(plain):
            calls.append(plain)
            return dict(_DIAGNOSIS)

        with mock.patch("services.diagnosis.diagnose", side_effect=fake_diagnose), \
                mock.patch("web.flow.safe_append_trail"):
            self.client.get("/resume/diagnosis")
            # 键里拼了 MODEL_NAME：换模型后同一输入也必须重新判定
            with mock.patch.object(config, "MODEL_NAME", f"{config.MODEL_NAME}-probe"):
                self.client.get("/resume/diagnosis")

        self.assertEqual(len(calls), 2, "换模型必须 miss，不能复用旧模型的结果")


class TestSyncMatchCache(CacheTestBase):
    def test_second_match_hits_cache(self):
        calls = []

        def fake_match(plain, jd):
            calls.append((plain, jd))
            return dict(_MATCH)

        with mock.patch("services.matching.match_jd", side_effect=fake_match):
            first = self.client.post("/jd/match", data={"jd": _JD})
            second = self.client.post("/jd/match", data={"jd": _JD})

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(calls), 1)
        for resp in (first, second):
            self.assertIn("较匹配", resp.get_data(as_text=True))

    def test_jd_change_misses_cache(self):
        calls = []

        def fake_match(plain, jd):
            calls.append((plain, jd))
            return dict(_MATCH)

        with mock.patch("services.matching.match_jd", side_effect=fake_match):
            self.client.post("/jd/match", data={"jd": _JD})
            self.client.post("/jd/match", data={"jd": "数据分析实习生，要求熟悉 Excel。"})

        self.assertEqual(len(calls), 2)


class TestSyncQuestionsCache(CacheTestBase):
    def test_second_questions_hits_cache(self):
        calls = []

        def fake_questions(plain, jd):
            calls.append((plain, jd))
            return [dict(q) for q in _QUESTIONS]

        with mock.patch("services.interview.generate_questions", side_effect=fake_questions), \
                mock.patch("web.flow.safe_append_trail"):
            first = self.client.get("/interview/start")
            second = self.client.get("/interview/start")

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self._data()["questions"]), 2)

    def test_jd_change_misses_cache(self):
        calls = []

        def fake_questions(plain, jd):
            calls.append((plain, jd))
            return [dict(q) for q in _QUESTIONS]

        with mock.patch("services.interview.generate_questions", side_effect=fake_questions), \
                mock.patch("web.flow.safe_append_trail"):
            self.client.get("/interview/start")
            self._data()["jd"] = "数据分析实习生，要求熟悉 Excel。"
            self.client.get("/interview/start")

        self.assertEqual(len(calls), 2)


class TestReportAnswerCache(CacheTestBase):
    def setUp(self):
        super().setUp()
        self._data().update(
            {
                "report": {"overall_score": 70},
                "questions": [{"id": "q1", "q": "讲一下你的项目", "category": "行为面"}],
                "answers": [
                    {
                        "id": "q1",
                        "turns": [{"role": "user", "text": "我做了订单系统"}],
                    }
                ],
            }
        )

    def test_same_question_twice_calls_model_once(self):
        calls = []

        def fake_answer(question, turns=None):
            calls.append((question.get("id"), list(turns or [])))
            return "示范：先给结论，再讲取舍。"

        with mock.patch("services.interview.generate_model_answer", side_effect=fake_answer):
            first = self.client.post("/report/answer/q1")
            second = self.client.post("/report/answer/q1")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(calls), 1, "同一题反复点开不该反复调模型")
        self.assertIn("示范", first.get_json()["answer"])
        self.assertIn("示范", second.get_json()["answer"])
        self.assertTrue(second.get_json().get("cached"))

    def test_answer_registered_as_cached_action(self):
        self.assertTrue(cache_util.is_cached_action("answer"))


class TestCacheLimits(CacheTestBase):
    def test_per_sid_limit_evicts_oldest(self):
        with mock.patch.object(cache_util, "MAX_ENTRIES_PER_SID", 2):
            cache_util.put(self.sid, "k1", 1)
            cache_util.put(self.sid, "k2", 2)
            cache_util.put(self.sid, "k3", 3)

        bucket = cache_util._CACHE[self.sid]
        self.assertEqual(list(bucket), ["k2", "k3"], "超过上限应淘汰最早写入的 k1")
        self.assertEqual(len(bucket), 2)

    def test_overwrite_does_not_evict(self):
        with mock.patch.object(cache_util, "MAX_ENTRIES_PER_SID", 2):
            cache_util.put(self.sid, "k1", 1)
            cache_util.put(self.sid, "k2", 2)
            cache_util.put(self.sid, "k1", 10)  # 覆盖已有 key，不算新增

        bucket = cache_util._CACHE[self.sid]
        self.assertEqual(list(bucket), ["k1", "k2"])
        self.assertEqual(bucket["k1"], 10)


class TestCleanupAndInvalidate(CacheTestBase):
    def test_cleanup_expired_drops_cache(self):
        expired_sid = "expired-" + uuid.uuid4().hex[:8]
        app_module._SESSIONS[expired_sid] = {
            "_created_at": time.time() - config.SESSION_TTL_SECONDS - 1,
            "data": {"resume_plain": _RESUME},
        }
        cache_util.put(expired_sid, "k", "payload")

        app_module._cleanup_expired()

        self.assertNotIn(expired_sid, app_module._SESSIONS)
        self.assertNotIn(expired_sid, cache_util._CACHE, "会话回收必须连带清缓存")
        # 未过期的会话及其缓存不受影响
        self.assertIn(self.sid, app_module._SESSIONS)

    def test_invalidate_drops_cache_only_when_keys_removed(self):
        cache_util.put(self.sid, "k", 1)

        # 没有可失效的下游键：视为内容没变，缓存必须保留（否则重跑变慢）
        removed = invalidate(self._data(), "jd", sid=self.sid)
        self.assertEqual(removed, [])
        self.assertIn(self.sid, cache_util._CACHE)

        self._data()["report"] = {"overall_score": 70}
        removed = invalidate(self._data(), "jd", sid=self.sid)
        self.assertIn("report", removed)
        self.assertNotIn(self.sid, cache_util._CACHE)

    def test_resume_upload_clears_cache(self):
        self._data()["diagnosis"] = {"score": 60}
        cache_util.put(self.sid, "k", 1)

        resp = self.client.post("/resume/process", data={"resume_text": "王五 新简历" + "；某大学 计算机；实习：后端开发；技能：Python"})

        self.assertEqual(resp.status_code, 302)
        self.assertNotIn(self.sid, cache_util._CACHE)


if __name__ == "__main__":
    unittest.main()
