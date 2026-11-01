# -*- coding: utf-8 -*-
"""多轮追问状态机专项测试（不调真实模型，全部 mock decide_followup）。

覆盖任务要求的状态机分支：
- need=false 立即收尾
- need=true 追问一轮（pending / rounds / turns 同步）
- 深度模式连追到第 5 轮后停止
- 快速模式只追 1 轮
- skip_followup 收尾并推进
- /interview/mode 只接受 fast/deep
- followup_timeline 兼容没有 followups/rounds 的旧数据

用法：python tests/unit/test_followup_rounds.py
"""
import os
import secrets
import sys
import unittest
from unittest import mock
from xml.etree import ElementTree

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.interview import FOLLOWUP_LIMITS, decide_followup, init_state
from services.viz import followup_timeline

_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "讲一个你独立解决的难题。", "focus": "问题解决", "followup": ""},
    {"id": "q2", "category": "专业面", "q": "HTTP 与 HTTPS 的区别？", "focus": "网络基础", "followup": ""},
    {"id": "q3", "category": "压力面", "q": "上线前发现严重 bug 怎么办？", "focus": "优先级", "followup": ""},
]


class FollowupRoundsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.app.config["WTF_CSRF_ENABLED"] = False
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as s:
            s["sid"] = secrets.token_hex(8)
        self._seed()

    def _seed(self, mode=None):
        import app as app_module

        with self.client.session_transaction() as s:
            sid = s["sid"]
        # 用 _new_session() 而不是手搓 {"data": {}}：后者缺 _created_at，
        # 其他用例请求 /resume/process 时会在 _cleanup_expired 里踩 KeyError。
        data = app_module._SESSIONS.setdefault(sid, app_module._new_session())["data"]
        data["questions"] = _QUESTIONS
        data["interview_state"] = init_state(_QUESTIONS)
        if mode:
            data["followup_mode"] = mode
        return data

    def _current_data(self):
        import app as app_module

        with self.client.session_transaction() as s:
            sid = s["sid"]
        return app_module._SESSIONS[sid]["data"]

    def _ex(self, index=0):
        return self._current_data()["interview_state"]["exchanges"][index]

    def _state(self):
        return self._current_data()["interview_state"]

    # 1) AI 判断不需要追问 → 第一次作答后立即收尾
    def test_need_false_finishes_immediately(self):
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": False, "question": ""},
        ):
            r = self.client.post("/interview/answer", data={"answer": "我做了 A 方案，效果提升 30%"})
        self.assertEqual(r.status_code, 302)

        ex = self._ex()
        self.assertEqual(ex["rounds"], 0)
        self.assertFalse(ex["pending"])
        self.assertTrue(ex["followup_answered"])
        self.assertEqual(ex["followups"], [])
        self.assertEqual(ex["followup_prompt"], "")
        # 不再追问 → 自动进入下一题（不必再点「下一题」）
        self.assertEqual(self._state()["idx"], 1)

    # 2) AI 判断继续 → 追问一轮，turns 里多一条 assistant
    def test_need_true_asks_one_round(self):
        question = "你说的提升 30% 是怎么算出来的？"
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": question},
        ) as decide:
            self.client.post("/interview/answer", data={"answer": "我做了 A 方案，效果提升 30%"})

        ex = self._ex()
        self.assertEqual(ex["rounds"], 1)
        self.assertTrue(ex["pending"])
        self.assertFalse(ex["followup_answered"])
        self.assertEqual(ex["followup_prompt"], question)
        self.assertEqual(ex["followups"], [question])
        self.assertEqual(ex["turns"][-1], {"role": "assistant", "text": question})
        self.assertEqual(self._state()["idx"], 0)
        decide.assert_called_once()
        # 判定参数：完整对话、已问列表（此时为空）、剩余轮数（深度模式 5-0）
        _q, turns, asked, remaining = decide.call_args.args
        # call_args 持有的是同一份 turns 引用，此时末尾已追加了 assistant 追问
        self.assertEqual(turns[-2]["role"], "user")
        self.assertEqual(asked, [])
        self.assertEqual(remaining, FOLLOWUP_LIMITS["deep"])

    # 3) 深度模式：AI 一直想追，也只能追到第 5 轮，然后收尾
    def test_deep_mode_stops_at_five_rounds(self):
        calls = []

        def always_need(_q, _turns, _asked, _remaining):
            calls.append(1)
            return {"need": True, "question": f"第 {len(calls)} 轮追问？"}

        with mock.patch("services.interview.decide_followup", side_effect=always_need):
            self.client.post("/interview/answer", data={"answer": "第一次回答"})
            for _ in range(10):  # 防御性上限，状态机若没收尾不会死循环
                if not self._ex()["pending"]:
                    break
                self.client.post("/interview/followup_answer", data={"answer": "继续补充"})

        ex = self._ex()
        self.assertEqual(ex["rounds"], 5)
        self.assertEqual(len(ex["followups"]), 5)
        self.assertFalse(ex["pending"])
        self.assertTrue(ex["followup_answered"])
        self.assertEqual(ex["followup_prompt"], "")
        self.assertEqual(len([t for t in ex["turns"] if t["role"] == "assistant"]), 5)
        self.assertEqual(len(calls), 5)  # 第 5 轮答完后不再请模型判断
        # 追满 5 轮后收尾并自动进入下一题
        self.assertEqual(self._state()["idx"], 1)

    # 4) 快速模式：第 1 轮之后就停
    def test_fast_mode_stops_after_one_round(self):
        self._seed(mode="fast")
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "再具体一点？"},
        ) as decide:
            self.client.post("/interview/answer", data={"answer": "第一次回答"})
            self.assertEqual(self._ex()["rounds"], 1)
            self.assertTrue(self._ex()["pending"])

            self.client.post("/interview/followup_answer", data={"answer": "补充回答"})

        ex = self._ex()
        self.assertEqual(ex["rounds"], 1)
        self.assertFalse(ex["pending"])
        self.assertTrue(ex["followup_answered"])
        self.assertEqual(decide.call_count, 1)  # 第 2 轮不再触发判断

    # 5) 「够了，进入下一题」：收尾并推进
    def test_skip_followup_finishes_and_advances(self):
        with mock.patch(
            "services.interview.decide_followup",
            return_value={"need": True, "question": "再具体一点？"},
        ):
            self.client.post("/interview/answer", data={"answer": "第一次回答"})
            self.assertTrue(self._ex()["pending"])

        r = self.client.post("/interview/skip_followup")
        self.assertEqual(r.status_code, 302)

        ex = self._ex()
        self.assertFalse(ex["pending"])
        self.assertTrue(ex["followup_answered"])
        self.assertEqual(ex["followup_prompt"], "")
        self.assertEqual(ex["turns"][-1]["text"], "（结束追问，进入下一题）")
        self.assertEqual(self._state()["idx"], 1)

    # 6) 模式切换：只接受 fast/deep
    def test_mode_switch_accepts_only_fast_and_deep(self):
        self._seed(mode="fast")
        self.client.post("/interview/mode", data={"mode": "deep"})
        self.assertEqual(self._current_data()["followup_mode"], "deep")

        self.client.post("/interview/mode", data={"mode": "turbo"})
        self.assertEqual(self._current_data()["followup_mode"], "deep")  # 非法值保持原设置

        self.client.post("/interview/mode", data={"mode": "fast"})
        self.assertEqual(self._current_data()["followup_mode"], "fast")

    # 7) 旧数据兼容：没有 followups / rounds 时时间线不报错
    def test_timeline_accepts_legacy_exchanges(self):
        exchanges = [
            {
                "q": "旧会话里的题",
                "category": "行为面",
                "turns": [{"role": "user", "text": "旧回答"}],
                "followup_prompt": "旧版单轮追问？",
            },
            {"q": "从未追问的题", "category": "专业面", "turns": []},
        ]
        svg = followup_timeline(exchanges)
        ElementTree.fromstring(svg)  # 能解析 = 没有结构错误
        self.assertIn("追问×1", svg)
        self.assertIn("旧版单轮追问？", svg)
        self.assertIn("未追问", svg)

    # 附：跳过首题不做追问判断
    def test_skip_answer_does_not_decide_followup(self):
        with mock.patch("services.interview.decide_followup") as decide:
            self.client.post("/interview/answer", data={"skip": "1"})
        self.assertEqual(decide.call_count, 0)
        ex = self._ex()
        self.assertFalse(ex["pending"])
        self.assertEqual(ex["turns"][0]["text"], "（这题先跳过）")
        self.assertEqual(self._state()["idx"], 1)

    # 附：决策函数自身异常时按「不追问」处理
    def test_decide_followup_exception_returns_no_need(self):
        with mock.patch("services.interview.chat", side_effect=RuntimeError("boom")):
            result = decide_followup(_QUESTIONS[0], [{"role": "user", "text": "回答"}], [], 5)
        self.assertEqual(result, {"need": False, "question": ""})

    # 附：原样重复上一轮追问不算新角度
    def test_decide_followup_dedupes_exact_repeat(self):
        raw = '{"need": true, "question": "再具体一点？"}'
        with mock.patch("services.interview.chat", return_value=raw):
            result = decide_followup(
                _QUESTIONS[0], [{"role": "user", "text": "回答"}], ["再具体一点？"], 4
            )
        self.assertEqual(result, {"need": False, "question": ""})


if __name__ == "__main__":
    unittest.main()
