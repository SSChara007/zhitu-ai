# -*- coding: utf-8 -*-
"""审核修复（2027-01-01）第 2 批：超时预算一致 + 任务状态不被晚到的完成翻写 + 流中断回滚。"""
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import app as app_module
import config
import llm
import thinking
from llm import LLMError

ROOT = Path(__file__).resolve().parents[2]


class TaskBudgetTest(unittest.TestCase):
    def test_default_timeout_budget_is_coherent(self):
        # 2027-01-01：45 秒 × 3 次（含首次），最坏 ~140s；评估外层再试一轮 ~280s
        self.assertEqual(config.LLM_TIMEOUT_SECONDS, 45)
        self.assertEqual(config.LLM_MAX_RETRIES, 3)
        self.assertGreaterEqual(
            thinking.MAX_TASK_SECONDS,
            config.LLM_TIMEOUT_SECONDS * config.LLM_MAX_RETRIES * 2,
            "看门狗时限必须覆盖最坏的两轮调用预算，否则任务会被提前判死",
        )
        self.assertGreaterEqual(thinking.MAX_TASK_SECONDS, 300)

    def test_late_completion_cannot_overwrite_error(self):
        tid = thinking.new_task("diagnose")
        thinking.fail_task(tid, "分析超时：后台任务超过 330 秒未完成。")
        thinking.complete_task(tid, "/diagnosis")
        rec = thinking.get_task(tid)
        self.assertEqual(rec["status"], "error", "晚到的完成把已报错的看门狗任务翻成了 done")
        self.assertEqual(rec["message"], "分析超时：后台任务超过 330 秒未完成。")
        self.assertIsNone(rec.get("result_url"))


class InFlightDedupeTest(unittest.TestCase):
    def setUp(self):
        thinking._TASKS.clear()

    def tearDown(self):
        thinking._TASKS.clear()

    def test_same_input_while_running_reuses_task(self):
        tid, created = thinking.start_task("diagnose", sid="s1", fingerprint="abc")
        self.assertTrue(created)
        tid2, created2 = thinking.start_task("diagnose", sid="s1", fingerprint="abc")
        self.assertFalse(created2)
        self.assertEqual(tid, tid2)

    def test_different_input_or_finished_task_gets_a_new_one(self):
        tid, _ = thinking.start_task("diagnose", sid="s1", fingerprint="abc")
        tid_diff, created = thinking.start_task("diagnose", sid="s1", fingerprint="def")
        self.assertTrue(created)
        self.assertNotEqual(tid, tid_diff)
        thinking.complete_task(tid, "/diagnosis")
        tid_again, created2 = thinking.start_task("diagnose", sid="s1", fingerprint="abc")
        self.assertTrue(created2, "已完成的任务不该再被复用（结果已经落库）")
        self.assertNotEqual(tid, tid_again)

    def test_no_fingerprint_disables_dedupe(self):
        a = thinking.new_task("diagnose")
        b = thinking.new_task("diagnose")
        self.assertNotEqual(a, b)

    def test_route_dedupes_double_submit(self):
        client = app_module.app.test_client()
        gate = threading.Event()

        def slow_extract(raw):
            gate.wait(10)
            return {"basic": {"name": "张三"}}

        body = {"action": "extract", "resume_text": "张三 某大学 计算机 本科；实习：后端；技能：Python"}
        with mock.patch("services.extract.extract_structured", side_effect=slow_extract):
            r1 = client.post("/api/analyze", data=body).get_json()
            r2 = client.post("/api/analyze", data=body).get_json()
            gate.set()
        self.assertTrue(r1.get("task_id"))
        self.assertEqual(r1["task_id"], r2["task_id"], "双击提交应复用进行中的任务，不再扣第二次模型费")

        other = client.post("/api/analyze", data={"action": "extract", "resume_text": "另一份简历"}).get_json()
        self.assertNotEqual(r1["task_id"], other["task_id"])


class StreamAbortTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.sid = "sa-" + str(int(time.time() * 1000000))
        qs = [{"id": "q1", "category": "行为面", "q": "请讲一个你推动某件事的例子。", "focus": "行动力"}]
        data = {"resume_plain": "简历", "jd": "运营实习生", "questions": qs,
                "report": {"overall_score": 60, "summary": "s", "per_question": [{"id": "q1", "score": 60}]}}
        app_module._SESSIONS[self.sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        with self.client.session_transaction() as s:
            s["sid"] = self.sid

    def _data(self):
        return app_module._SESSIONS[self.sid]["data"]

    def test_train_stream_client_disconnect_rolls_back_user_turn(self):
        def fake_gen(q, history):
            yield "第一块"
            yield "第二块"

        with mock.patch("services.interview.generate_train_reply_stream", side_effect=fake_gen):
            r = self.client.post("/report/train/q1/stream", data={"msg": "从哪答起"})
            it = iter(r.response)
            first = next(it)
            self.assertIn("第一块", first if isinstance(first, str) else first.decode("utf-8", "replace"))
            r.close()   # 模拟客户端断开（GeneratorExit）
        turns = self._data().get("train", {}).get("q1", {}).get("turns", [])
        self.assertEqual(turns, [], "客户端断开后还留着一句没人回答的 user turn，会污染下一轮 prompt")

    def test_chat_stream_abort_is_recorded_as_failure(self):
        class _Delta:
            def __init__(self, content):
                self.content = content

        class _Choice:
            def __init__(self, content):
                self.delta = _Delta(content)

        class _Chunk:
            def __init__(self, content):
                self.choices = [_Choice(content)]

        class _Completions:
            @staticmethod
            def create(**kwargs):
                return iter([_Chunk("第一块"), _Chunk("第二块")])

        class _Chat:
            completions = _Completions()

        class _Client:
            chat = _Chat()

        with mock.patch("llm._get_client", return_value=_Client()), \
                mock.patch("llm.runlog.record") as record:
            gen = llm.chat_stream("sys", "user")
            first = next(gen)
            gen.close()
        self.assertEqual(first, "第一块")
        self.assertTrue(record.called)
        kwargs = record.call_args.kwargs
        self.assertIs(kwargs.get("ok"), False, "提前中断的流被记成了一次成功的模型调用")
        self.assertEqual(kwargs.get("error_kind"), "aborted")


class StallTimerUiTest(unittest.TestCase):
    def test_front_end_keeps_polling_when_slow(self):
        html = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("stallTimer._warned", html)
        self.assertIn("我会继续等结果", html)
        # 旧行为：卡住就把轮询停掉 —— 不再允许
        self.assertNotIn("clearInterval(stallTimer);\n            clearInterval(timer);", html)


class EvalRetryKindTest(unittest.TestCase):
    def test_network_error_is_not_retried_again_outside(self):
        from services import interview as iv

        qs = [{"id": "q1", "q": "题一"}]
        ans = [{"id": "q1", "turns": [{"role": "user", "text": "答"}]}]
        with mock.patch.object(iv, "chat", side_effect=LLMError("网络断了", kind="network")) as chat:
            with self.assertRaises(LLMError):
                iv.evaluate_answers(qs, ans)
        self.assertEqual(chat.call_count, 1, "API 层已重试，外层不该再把等待翻倍")

    def test_bad_output_still_retries(self):
        from services import interview as iv

        qs = [{"id": "q1", "q": "题一"}]
        ans = [{"id": "q1", "turns": [{"role": "user", "text": "答"}]}]
        good = '{"overall_score": 60, "summary": "ok", "per_question": [{"id":"q1","score":50}]}'
        with mock.patch.object(iv, "chat", side_effect=["这不是 JSON", good]) as chat:
            iv.evaluate_answers(qs, ans)
        self.assertEqual(chat.call_count, 2)


class BalanceHostTest(unittest.TestCase):
    def test_lookalike_hosts_are_rejected(self):
        from services import balance

        for url in (
            "https://api.deepseek.com.evil.example/v1",
            "https://evil.example/api.deepseek.com/v1",
            "https://api.siliconflow.cn.attacker.test/v1",
        ):
            self.assertIsNone(balance._endpoint(url), url)
        self.assertEqual(balance._endpoint("https://api.deepseek.com/v1")[0], "deepseek")
        self.assertEqual(balance._endpoint("https://api.siliconflow.cn/v1")[0], "siliconflow")


if __name__ == "__main__":
    unittest.main()
