# -*- coding: utf-8 -*-
"""第二轮缺陷回归：#5 / #6 / #9 / #12。

- #5 「先测一下」不得改写全局配置（并发保存的新 Key 必须存活）。
- #6 异步生成简历必须落到 build 结果页，缓存清理与同步路径一致。
- #9 知识库编辑立即生效（缓存失效）；打包环境写持久目录、读取用户优先。
- #12 并发追加轨迹/历史不丢记录、不抛异常；os.replace 瞬时占用会重试。

隔离：ZT_DATA_DIR 指到临时目录；知识库定位按需 patch config.resource_path，
不碰用户真实数据与仓库里的 knowledge_base。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402
from services import cache_util, kb_admin, question_bank, trainer  # noqa: E402
from store import history, trail  # noqa: E402
from store.jsonfile import write_json_atomic  # noqa: E402
from store.paths import history_path, trail_path  # noqa: E402


class _TempDataCase(unittest.TestCase):
    """把本机数据目录整体指到临时目录，避免污染真实 ~/.zhitu_ai。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)


# ---------------- #5：探测只读，不改写全局配置 ----------------

class ProbeIsReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self._patches = [
            mock.patch.object(config, "SILICONFLOW_API_KEY", "sk-OLD-SAVED"),
            mock.patch.object(
                config, "SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"
            ),
            mock.patch.object(config, "MODEL_NAME", "saved-model"),
            mock.patch.object(config, "PROVIDER", "siliconflow"),
            mock.patch.object(config, "LLM_TIMEOUT_SECONDS", 60),
            mock.patch.object(config, "LLM_MAX_RETRIES", 4),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def test_key_saved_while_probing_survives(self):
        """探测进行中保存新 Key，结束后全局仍是新 Key（旧快照不能回滚）。"""
        from web import system as web_system

        started = threading.Event()
        release = threading.Event()
        seen = {}

        def fake_chat(system, user, **kwargs):
            seen.update(kwargs)
            started.set()
            # 模拟一次慢请求：窗口内另一个标签页保存了新 Key。
            release.wait(5)
            return "连接正常"

        def save_new_key():
            started.wait(5)
            config.SILICONFLOW_API_KEY = "sk-NEW-SAVED-WHILE-PROBING"
            release.set()

        saver = threading.Thread(target=save_new_key)
        saver.start()
        with mock.patch("llm.chat", side_effect=fake_chat), \
                mock.patch("llm.reset_client") as reset:
            ok, _message = web_system._probe_connection("sk-PROBE", "siliconflow")
        saver.join(5)

        self.assertTrue(ok)
        self.assertEqual(
            config.SILICONFLOW_API_KEY,
            "sk-NEW-SAVED-WHILE-PROBING",
            "探测结束把并发保存的新 Key 恢复成了旧值",
        )
        # 探测用的参数只通过 override 传入，全局配置一项都不该变。
        self.assertEqual(config.SILICONFLOW_BASE_URL, "https://api.siliconflow.cn/v1")
        self.assertEqual(config.MODEL_NAME, "saved-model")
        self.assertEqual(config.PROVIDER, "siliconflow")
        self.assertEqual(config.LLM_TIMEOUT_SECONDS, 60)
        self.assertEqual(config.LLM_MAX_RETRIES, 4)
        self.assertEqual(seen.get("override", {}).get("api_key"), "sk-PROBE")
        reset.assert_not_called()

    def test_probe_failure_leaves_global_config_untouched(self):
        """探测失败/异常也不能留下全局副作用。"""
        from llm import LLMError
        from web import system as web_system

        with mock.patch("llm.chat", side_effect=LLMError("bad key", kind="auth")):
            ok, message = web_system._probe_connection("sk-BAD", "deepseek")

        self.assertFalse(ok)
        self.assertIn("Key", message)
        self.assertEqual(config.SILICONFLOW_API_KEY, "sk-OLD-SAVED")
        self.assertEqual(config.PROVIDER, "siliconflow")
        self.assertEqual(config.MODEL_NAME, "saved-model")


# ---------------- #6：异步 build 落到 build 结果页 ----------------

class AsyncBuildResultTest(_TempDataCase):
    def setUp(self):
        super().setUp()
        import app as app_module

        self.app_module = app_module
        self.app = app_module.app
        self.app.config["TESTING"] = True
        app_module._SESSIONS.clear()
        cache_util.clear_all()
        self.addCleanup(app_module._SESSIONS.clear)
        self.addCleanup(cache_util.clear_all)

        self.sid = "build-" + uuid.uuid4().hex[:8]
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["sid"] = self.sid
        # 预置一条下游结果：build 成功后必须被清掉，并连带清会话 LLM 缓存。
        self.app_module._SESSIONS[self.sid] = {
            "_created_at": time.time(),
            "data": {"diagnosis": {"score": 60}},
        }
        cache_util.put(self.sid, "stale-key", {"score": 60})

    def _poll(self, task_id, timeout=15):
        deadline = time.time() + timeout
        st = None
        while time.time() < deadline:
            st = self.client.get(f"/api/analyze/{task_id}").get_json()
            if st["status"] in ("done", "error"):
                return st
            time.sleep(0.02)
        self.fail(f"异步任务未在 {timeout}s 内结束：{st}")

    def test_async_build_result_url_points_to_build_result_page(self):
        with mock.patch(
            "services.build_resume.build_resume",
            return_value="张三\n计算机本科\n技能：Python",
        ):
            resp = self.client.post(
                "/api/analyze",
                data={"action": "build", "basic": "张三，计算机本科"},
            )
            self.assertEqual(resp.status_code, 200)
            st = self._poll(resp.get_json()["task_id"])

        self.assertEqual(st["status"], "done", st)
        self.assertEqual(st["result_url"], "/resume/build/result")
        self.assertIn("/resume/build/result", st["result_url"])

        data = self.app_module._SESSIONS[self.sid]["data"]
        self.assertEqual(data.get("resume_origin"), "build")
        self.assertNotIn("diagnosis", data, "build 后下游旧结果没有失效")
        self.assertIsNone(
            cache_util.get(self.sid, "stale-key"),
            "异步 build 没有像同步路径一样清理该会话的 LLM 缓存",
        )

        # 跟随 result_url 真的能看到同步路径那份文案。
        page = self.client.get(st["result_url"])
        self.assertEqual(page.status_code, 200)
        self.assertIn("AI 已整理好你的简历", page.get_data(as_text=True))


# ---------------- #9：知识库缓存失效 + 打包持久化 ----------------

_QUESTIONS_SEED = {
    "version": "1.0",
    "description": "test",
    "questions": [
        {
            "id": "q1",
            "category": "行为面",
            "tags": ["项目"],
            "q": "请讲讲你主导的项目",
            "focus": "STAR",
            "followup": "",
        }
    ],
}

_JD_SEED = {
    "version": "1.0",
    "description": "test",
    "categories": [
        {
            "id": "backend",
            "label": "后端开发",
            "keywords_hint": ["python"],
            "keywords": ["Python"],
        }
    ],
}


class KnowledgeBaseFreshnessTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._bundle = os.path.join(self._tmp.name, "bundle")
        self._write_seeds(self._bundle)

        env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": os.path.join(self._tmp.name, "data")})
        env.start()
        self.addCleanup(env.stop)
        rp = mock.patch.object(
            config, "resource_path", lambda rel: os.path.join(self._bundle, rel)
        )
        rp.start()
        self.addCleanup(rp.stop)
        # 用例之间不共享模块级缓存。
        trainer.invalidate_cache()
        question_bank.invalidate_cache()
        self.addCleanup(trainer.invalidate_cache)
        self.addCleanup(question_bank.invalidate_cache)

    @staticmethod
    def _write_seeds(root):
        kb_dir = os.path.join(root, "knowledge_base")
        os.makedirs(kb_dir, exist_ok=True)
        with open(os.path.join(kb_dir, "seed_interview_questions.json"), "w", encoding="utf-8") as f:
            json.dump(_QUESTIONS_SEED, f, ensure_ascii=False)
        with open(os.path.join(kb_dir, "seed_jd_keywords.json"), "w", encoding="utf-8") as f:
            json.dump(_JD_SEED, f, ensure_ascii=False)
        with open(os.path.join(kb_dir, "seed_resume_pitfalls.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "1.0", "description": "t", "pitfalls": []}, f, ensure_ascii=False)

    def test_edit_visible_immediately_and_caches_invalidated(self):
        # 先读一次，让训练场与关键词表进入模块级缓存。
        self.assertEqual([q["id"] for q in trainer._load_bank()], ["q1"])
        self.assertEqual(question_bank._all_jd_keywords(), ["Python"])
        cache_util.put("sid-x", "questions-key", {"q": "旧题"})

        ok, message = kb_admin.update_item(
            "questions",
            0,
            {
                "id": "q1",
                "category": "行为面",
                "tags": "项目",
                "q": "请讲讲你最近一次性能优化",
                "focus": "STAR",
                "followup": "",
            },
        )
        self.assertTrue(ok, message)
        ok, message = kb_admin.update_item(
            "jd",
            0,
            {
                "id": "backend",
                "label": "后端开发",
                "keywords_hint": "python, mysql",
                "keywords": "Python, MySQL, Redis",
            },
        )
        self.assertTrue(ok, message)

        # 无需重启：下一次读取就是新内容。
        self.assertEqual(
            [q["q"] for q in trainer._load_bank()],
            ["请讲讲你最近一次性能优化"],
        )
        self.assertEqual(
            question_bank._all_jd_keywords(), ["Python", "MySQL", "Redis"]
        )
        self.assertIsNone(
            cache_util.get("sid-x", "questions-key"),
            "知识库写盘后会话级 LLM 缓存没有失效",
        )


class PackagedKnowledgeBaseTest(unittest.TestCase):
    """模拟 PyInstaller onefile：内置文件在临时解包目录，用户编辑必须落持久目录。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._bundle = os.path.join(self._tmp.name, "meipass")
        self._user = os.path.join(self._tmp.name, "userdata")
        KnowledgeBaseFreshnessTest._write_seeds(self._bundle)

        env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._user})
        env.start()
        self.addCleanup(env.stop)
        meipass = mock.patch.object(sys, "_MEIPASS", self._bundle, create=True)
        meipass.start()
        self.addCleanup(meipass.stop)
        dev = mock.patch.object(config, "DEV_MODE", False)
        dev.start()
        self.addCleanup(dev.stop)
        trainer.invalidate_cache()
        question_bank.invalidate_cache()
        self.addCleanup(trainer.invalidate_cache)
        self.addCleanup(question_bank.invalidate_cache)

    def _bundled(self, name):
        return os.path.join(self._bundle, "knowledge_base", name)

    def test_edit_writes_persistent_dir_and_reads_user_first(self):
        name = "seed_interview_questions.json"
        with open(self._bundled(name), "r", encoding="utf-8") as f:
            before = f.read()

        ok, message = kb_admin.update_item(
            "questions",
            0,
            {
                "id": "q1",
                "category": "行为面",
                "tags": "项目",
                "q": "打包环境里编辑后的新题",
                "focus": "STAR",
                "followup": "",
            },
        )
        self.assertTrue(ok, message)

        user_path = os.path.join(self._user, "knowledge_base", name)
        self.assertTrue(os.path.isfile(user_path), "用户编辑没有写到持久目录")
        # 内置文件保持原样，用户文件才是覆盖层。
        with open(self._bundled(name), "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(
            config.knowledge_base_read_path(name), user_path, "读取没有优先用户目录"
        )
        # 重启（清缓存后重新读）仍是用户版本。
        trainer.invalidate_cache()
        self.assertEqual(
            [q["q"] for q in trainer._load_bank()], ["打包环境里编辑后的新题"]
        )

    def test_unedited_library_falls_back_to_bundled(self):
        name = "seed_resume_pitfalls.json"
        self.assertEqual(
            config.knowledge_base_read_path(name), self._bundled(name)
        )


# ---------------- #12：并发追加串行化 + replace 重试 ----------------

class ConcurrentAppendTest(_TempDataCase):
    def _run(self, fn, n):
        barrier = threading.Barrier(n)
        errors = []

        def worker(i):
            try:
                barrier.wait(5)
                fn(i)
            except Exception as exc:  # noqa: BLE001 —— 线程内异常要带回主线程断言
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        return errors

    def test_concurrent_trail_append_keeps_every_point(self):
        n = 40
        errors = self._run(lambda i: trail.append("diagnosis", 60 + i % 30, "岗位"), n)
        self.assertEqual(errors, [], f"并发追加轨迹抛异常：{errors!r}")
        points = trail.load_all()
        self.assertEqual(len(points), n, "并发追加丢失了轨迹点")
        self.assertEqual(len({p["event_id"] for p in points}), n, "轨迹出现了重复/覆盖")

    def test_concurrent_history_append_keeps_every_record(self):
        # MAX_RECORDS=20，用 16 条刚好在保留窗口内。
        n = 16
        errors = self._run(
            lambda i: history.append_record(
                {
                    "job_title": f"岗位{i}",
                    "questions": [f"问题{i}"],
                    "answers": [f"回答{i}"],
                    "report": {"overall_score": 80, "per_question": []},
                }
            ),
            n,
        )
        self.assertEqual(errors, [], f"并发保存面试历史抛异常：{errors!r}")
        records = history.load_all()
        self.assertEqual(len(records), n, "并发保存面试历史丢失了记录")
        self.assertEqual(len({r["id"] for r in records}), n, "历史记录被重复覆盖")

    def test_replace_retries_transient_windows_permission_error(self):
        """Windows 上 os.replace 短暂 PermissionError 必须重试，而不是直接抛。"""
        path = trail_path()
        real_replace = os.replace
        calls = []

        def flaky_replace(src, dst):
            calls.append((src, dst))
            if len(calls) < 3:
                raise PermissionError(5, "拒绝访问。")
            return real_replace(src, dst)

        with mock.patch("store.jsonfile.os.replace", side_effect=flaky_replace):
            write_json_atomic(path, [{"ok": 1}])

        self.assertEqual(len(calls), 3, "没有按预期重试")
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), [{"ok": 1}])


if __name__ == "__main__":
    unittest.main()
