# -*- coding: utf-8 -*-
"""出题/评估质量采集与质量页测试（第 3 块）。

覆盖：
- collect=None 时 question_bank.generate 行为完全不变
- collect={} 时填出 skeletons / rejected / retried / fallback / call_failed
- 模型整次失败 → call_failed=True、fallback 等于骨架条数
- evaluate_answers 的按 id 对齐 / 编造 id / 按位置 / 重复 id 统计
- dev 关闭 → 不创建 qaudit.jsonl
- aggregate() 的兜底率、从未被选中、最常被打回三个指标
- /__dev/quality 的门控（关闭 404、开启 200 且含「改用原题」）

隔离：模型调用全部 mock；账本通过 ZT_DATA_DIR 指向临时目录。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import config  # noqa: E402
import services.interview as iv  # noqa: E402
import services.qaudit as qaudit  # noqa: E402
from llm import LLMError  # noqa: E402
from services import question_bank  # noqa: E402

RESUME = (
    "张三，北京大学计算机本科。校园二手交易平台后端负责人，"
    "使用 Flask + MySQL 编写接口，做过数据库表设计与索引优化。"
)
JD = "后端开发实习生：熟悉 Python、MySQL，负责接口开发与索引优化，需要良好的团队协作能力。"

GOOD_QUESTIONS = [
    "请结合校园二手平台的某次后端故障，说明你当时如何定位并修复？",
    "你提到负责数据库表设计，能不能讲一个索引取舍的具体例子？",
    "团队协作中你与前端联调遇到分歧时，最后是怎么解决的？",
    "这次实习里你做的接口，哪个设计事后觉得可以更好，为什么？",
    "如果上线前发现关键接口性能不达标，你会先做什么取舍？",
    "你为什么选择后端方向而不是其他技术方向，做过哪些准备？",
]


def _skeletons(n=6):
    return question_bank.select_skeletons(RESUME, JD, n=n)


def _json_questions(pairs):
    return json.dumps(
        {"questions": [{"id": qid, "q": q} for qid, q in pairs]},
        ensure_ascii=False,
    )


class GenerateCollectTest(unittest.TestCase):
    def test_collect_none_keeps_old_behavior(self):
        skeletons = _skeletons(6)
        raw = _json_questions(
            [(s["id"], GOOD_QUESTIONS[i]) for i, s in enumerate(skeletons)]
        )
        with mock.patch.object(question_bank, "chat", return_value=raw):
            questions = question_bank.generate(RESUME, JD, n=6)

        self.assertEqual(len(questions), 6)
        self.assertEqual([q["id"] for q in questions], [s["id"] for s in skeletons])
        for question in questions:
            for key in ("id", "q", "category", "focus", "followup"):
                self.assertIn(key, question)
            self.assertIn(question["q"], GOOD_QUESTIONS)

    def test_collect_fills_skeletons_rejections_and_fallback(self):
        skeletons = _skeletons(6)
        bad_index = 2
        pairs = []
        for i, skeleton in enumerate(skeletons):
            # 其中一条原样照抄骨架 → 第一轮被校验打回；补生成返回空 → 骨架兜底。
            text = skeleton["q"] if i == bad_index else GOOD_QUESTIONS[i]
            pairs.append((skeleton["id"], text))
        first = _json_questions(pairs)

        collect = {}
        with mock.patch.object(
            question_bank, "chat", side_effect=[first, "{}"]
        ) as chat:
            questions = question_bank.generate(RESUME, JD, n=6, collect=collect)

        self.assertEqual(chat.call_count, 2, "有不合格题时应补生成一次")
        self.assertEqual(collect["skeletons"], [s["id"] for s in skeletons])
        self.assertEqual(len(collect["skeletons"]), len(questions))
        self.assertEqual(collect["retried"], 1)
        self.assertEqual(collect["fallback"], 1)
        self.assertFalse(collect["call_failed"])
        self.assertGreaterEqual(collect["elapsed_ms"], 0)
        self.assertEqual(len(collect["rejected"]), 1)
        self.assertEqual(collect["rejected"][0]["id"], skeletons[bad_index]["id"])
        self.assertIn("个性化", collect["rejected"][0]["reason"])
        self.assertEqual(questions[bad_index]["q"], skeletons[bad_index]["q"])

    def test_model_failure_marks_call_failed_and_full_fallback(self):
        skeletons = _skeletons(6)
        collect = {}
        with mock.patch.object(
            question_bank, "chat", side_effect=LLMError("模型超时", kind="timeout")
        ):
            questions = question_bank.generate(RESUME, JD, n=6, collect=collect)

        self.assertEqual(len(questions), 6)
        self.assertTrue(collect["call_failed"])
        self.assertEqual(collect["fallback"], 6)
        self.assertEqual(collect["retried"], 0)
        self.assertEqual(collect["rejected"], [], "整次失败不该冒充 6 次校验打回")
        self.assertEqual(len(collect["skeletons"]), len(questions))


QUESTIONS = [
    {"id": "q1", "q": "题一", "category": "行为面"},
    {"id": "q2", "q": "题二", "category": "专业面"},
    {"id": "q3", "q": "题三", "category": "压力面"},
]
ANSWERS = [{"turns": [{"role": "user", "text": "答"}]} for _ in QUESTIONS]


def _eval_with(per_question, collect):
    payload = {"overall_score": 60, "summary": "x", "per_question": per_question}
    raw = json.dumps(payload, ensure_ascii=False)
    with mock.patch.object(iv, "chat", return_value=raw):
        return iv.evaluate_answers(QUESTIONS, ANSWERS, collect=collect)


class EvaluateCollectTest(unittest.TestCase):
    def test_scrambled_ids_and_unknown_id_are_counted(self):
        collect = {}
        report = _eval_with(
            [
                {"id": "q2", "score": 72, "comment": "二的"},
                {"id": "q1", "score": 31, "comment": "一的"},
                {"id": "q9", "score": 99, "comment": "编造的"},
            ],
            collect,
        )

        self.assertEqual([p["score"] for p in report["per_question"]], [31, 72, 0])
        self.assertEqual(collect, {
            "questions": 3,
            "aligned_by_id": 2,
            "positional": 0,
            "unknown_id_dropped": 1,
            "duplicate_id": 0,
            "zero_filled": 1,
            "retried": 0,
        })

    def test_positional_and_duplicate_are_counted(self):
        collect = {}
        _eval_with(
            [
                {"id": "q1", "score": 31},
                {"id": "q1", "score": 99},
                {"score": 22},
            ],
            collect,
        )
        self.assertEqual(collect["aligned_by_id"], 1)
        self.assertEqual(collect["duplicate_id"], 1)
        self.assertEqual(collect["positional"], 1)
        self.assertEqual(collect["zero_filled"], 1)


class QauditStorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_qaudit_")
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self.tmp}, clear=False)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self):
        return os.path.join(self.tmp, "qaudit.jsonl")

    def test_dev_off_writes_nothing(self):
        with mock.patch.object(config, "DEV_MODE", False):
            qaudit.record_questions({"skeletons": ["b1"], "fallback": 0})
            qaudit.record_evaluate({"questions": 1})
        self.assertEqual(os.listdir(self.tmp), [], "dev 关闭时连目录内容都不该多")
        self.assertFalse(os.path.exists(self.path()))

    def test_record_keeps_only_whitelisted_fields(self):
        with mock.patch.object(config, "DEV_MODE", True):
            qaudit.record_questions({
                "skeletons": ["b1", "p1"],
                "rejected": [{"id": "b1", "reason": "太长", "q": "题面正文"}],
                "retried": 1,
                "fallback": 0,
                "call_failed": False,
                "elapsed_ms": 1234,
                "resume": "绝不能落盘的简历正文",
            })
        rows = qaudit.load(kind="questions")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "questions")
        self.assertEqual(rows[0]["skeletons"], ["b1", "p1"])
        self.assertEqual(rows[0]["rejected"], [{"id": "b1", "reason": "太长"}])
        self.assertNotIn("resume", rows[0])
        self.assertNotIn("q", rows[0]["rejected"][0])
        self.assertRegex(rows[0]["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_aggregate_hand_computed(self):
        with mock.patch.object(config, "DEV_MODE", True):
            qaudit.record_questions({
                "skeletons": ["b1", "p1", "s1", "b2", "p2", "s2"],
                "rejected": [
                    {"id": "b1", "reason": "太长"},
                    {"id": "b1", "reason": "与已出题目重复"},
                    {"id": "p1", "reason": "空话题"},
                ],
                "retried": 3,
                "fallback": 2,
                "call_failed": False,
                "elapsed_ms": 100,
            })
            qaudit.record_questions({
                "skeletons": ["b1", "p1", "s1", "b2", "p2", "s2"],
                "rejected": [{"id": "p1", "reason": "太长"}],
                "retried": 1,
                "fallback": 1,
                "call_failed": True,
                "elapsed_ms": 200,
            })
            qaudit.record_questions({
                "skeletons": ["b1", "p1", "s1"],
                "rejected": [],
                "retried": 0,
                "fallback": 0,
                "call_failed": False,
                "elapsed_ms": 300,
            })
            qaudit.record_evaluate({
                "questions": 6,
                "aligned_by_id": 5,
                "positional": 1,
                "unknown_id_dropped": 2,
                "duplicate_id": 0,
                "zero_filled": 1,
                "retried": 1,
            })

        agg = qaudit.aggregate()
        # 兜底率 = (2 + 1 + 0) / (6 + 6 + 3) = 3 / 15 = 20.0%
        self.assertEqual(agg["skeleton_total"], 15)
        self.assertEqual(agg["fallback_total"], 3)
        self.assertEqual(agg["fallback_rate"], 20.0)
        self.assertEqual(agg["avg_elapsed_ms"], 200)
        self.assertEqual(agg["call_failed"], 1)

        # 最常被打回：b1=2、p1=2 并列，按 id 升序稳定输出。
        self.assertEqual(
            [(item["id"], item["count"]) for item in agg["most_rejected"][:2]],
            [("b1", 2), ("p1", 2)],
        )
        self.assertEqual(agg["most_rejected_ids"], ["b1", "p1"])
        # 页面显示可读标签（题干），不是 b1/p1 这种内部编号
        for item in agg["most_rejected"]:
            self.assertTrue(item["label"])
            self.assertNotEqual(item["label"], item["id"])

        # 12 个骨架 - 出现过的 6 个 = 6 个从未被选中。
        self.assertEqual(
            agg["never_selected"], ["b3", "b4", "p3", "p4", "s3", "s4"]
        )

        rows = {row["id"]: row for row in agg["skeletons"]}
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows["b1"]["selected"], 3)
        self.assertEqual(rows["b1"]["rejected"], 2)
        self.assertEqual(rows["b1"]["avg_ms"], 200)
        self.assertTrue(rows["b3"]["never_selected"])

        self.assertEqual(agg["evaluate"]["runs"], 1)
        self.assertEqual(agg["evaluate"]["aligned_by_id"], 5)
        self.assertEqual(agg["evaluate"]["unknown_id_dropped"], 2)


def _run_isolated(code: str, *, dev: bool, data_dir: str):
    """在干净子进程里跑一段代码（DEV_MODE 是 import 期常量，必须换进程）。"""
    env = os.environ.copy()
    env.pop("ZT_DEV", None)
    env["ZT_DEV"] = "1" if dev else "0"
    env["ZT_HEADLESS"] = "1"
    # 单测禁止真实外网：显式关掉开发者端启动时的情报抓取。
    env["ZT_INTEL_AUTOFETCH"] = "0"
    env["ZT_DATA_DIR"] = data_dir
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )


class QualityRouteGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_quality_gate_")

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dev_off_returns_404(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "print(c.get('/__dev/quality').status_code)\n"
        )
        out = _run_isolated(code, dev=False, data_dir=self.tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["404"])

    def test_dev_on_returns_page_with_fallback_rate(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "r = c.get('/__dev/quality')\n"
            "print(r.status_code)\n"
            "html = r.get_data(as_text=True)\n"
            "print('改用原题' in html)\n"
            "print('题库里每道题' in html)\n"
        )
        out = _run_isolated(code, dev=True, data_dir=self.tmp)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["200", "True", "True"])


if __name__ == "__main__":
    unittest.main()
