# -*- coding: utf-8 -*-
"""回归：行业动态 → 产品建议（模型提的，单独一栏，待确认）。

锁住的边界：
1. 建议只来自「今天的情报 + 今天的工单现状」，不臆造；模型失败/无动态/演示模式
   一律返回空 + 原因，不抛异常；
2. 建议单独一栏在工单 Markdown 里，**不会进「要动手的事」**；
3. 点「写进工单」= 反馈池里建一条建议并排队，重跑后才会以「用户建议」身份进表；
4. 周报里「0 条待办」和「没有工单记录」是两句话。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _intel():
    return {
        "brief": "大厂 2027 届实习集中在 AI 岗。",
        "items": [
            {"title": "某大厂启动 2027 届实习招聘", "why": "AI 岗占比 80%", "theme": "公司招聘", "link": "https://e.example/1"},
            {"title": "校招全流程攻略", "why": "从投递到面试", "theme": "简历面试", "link": "https://e.example/2"},
        ],
    }


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in ("ZT_DATA_DIR", "ZT_OPC_REPORTS_DIR")}
        self.tmp = tempfile.mkdtemp(prefix="zhitu_sug_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ["ZT_OPC_REPORTS_DIR"] = self.tmp

    def tearDown(self):
        for key, old in self._old.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(self.tmp, ignore_errors=True)


class GenerateTest(_Base):
    def test_generate_parses_valid_suggestions_only(self):
        from services import intel_suggest

        raw = json.dumps(
            {
                "suggestions": [
                    {"title": "补一条 AI 实习提醒", "why": "依据：某大厂 AI 岗 80%", "files": ["templates/index.html"], "verify": "首页出现提醒"},
                    {"title": "没有依据的", "why": "", "files": [], "verify": ""},
                    {"title": "补一条 AI 实习提醒", "why": "重复标题", "files": [], "verify": ""},
                    {"title": "校招攻略做个入口", "why": "依据：校招全流程攻略", "files": "待定", "verify": ""},
                ]
            },
            ensure_ascii=False,
        )
        with mock.patch("services.intel_suggest.llm.chat", return_value=raw) as chat:
            out, err = intel_suggest.generate(_intel(), {"merged": [{"priority": "P1", "title": "知识库优化"}]})
        self.assertEqual(err, "")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["title"], "补一条 AI 实习提醒")
        self.assertEqual(out[0]["files"], ["templates/index.html"])
        self.assertEqual(out[1]["files"], ["待定"], "files 是字符串时也接受")
        prompt = chat.call_args.args[1]
        self.assertIn("某大厂启动 2027 届实习招聘", prompt)
        self.assertIn("知识库优化", prompt)
        self.assertIn("今日方向", prompt)

    def test_generate_returns_reason_when_model_fails(self):
        from services import intel_suggest

        with mock.patch("services.intel_suggest.llm.chat", side_effect=RuntimeError("boom")):
            out, err = intel_suggest.generate(_intel(), {"merged": []})
        self.assertEqual(out, [])
        self.assertIn("RuntimeError: boom", err)

    def test_generate_without_intel_does_not_call_model(self):
        from services import intel_suggest

        with mock.patch("services.intel_suggest.llm.chat") as chat:
            out, err = intel_suggest.generate({"items": []}, {"merged": []})
        self.assertEqual(out, [])
        self.assertIn("没有可用的行业动态", err)
        chat.assert_not_called()

    def test_demo_mode_skips_model(self):
        from services import intel_suggest

        with mock.patch("services.intel_suggest.llm.chat") as chat, \
             mock.patch("services.intel_suggest.config.DEMO_MODE", True):
            out, err = intel_suggest.generate(_intel(), {"merged": []})
        self.assertEqual((out, err), ([], ""))
        chat.assert_not_called()


class SnapshotTest(_Base):
    def test_save_current_accept_roundtrip(self):
        from services import intel_suggest

        rows = [{"title": "甲", "why": "依据", "files": [], "verify": ""},
                {"title": "乙", "why": "依据", "files": [], "verify": ""}]
        path = intel_suggest.save(rows)
        self.assertTrue(path and path.endswith("intel_suggestions.json"))
        snap = intel_suggest.current()
        self.assertEqual([r["title"] for r in snap["suggestions"]], ["甲", "乙"])
        self.assertEqual(snap["error"], "")
        taken = intel_suggest.accept(0)
        self.assertEqual(taken["title"], "甲")
        self.assertEqual([r["title"] for r in intel_suggest.current()["suggestions"]], ["乙"])
        self.assertIsNone(intel_suggest.accept(1))
        self.assertIsNone(intel_suggest.accept(-1))

    def test_yesterday_snapshot_is_ignored(self):
        from services import intel_suggest

        intel_suggest.save([{"title": "旧的", "why": "依据"}], now=time.time() - 86400)
        self.assertIsNone(intel_suggest.current())


class MarkdownTest(_Base):
    def test_suggestions_stay_out_of_the_action_table(self):
        from services import workplan

        run = {
            "generated_at": "2027-01-01 10:00:00",
            "results": {},
            "merged": [],
            "intel": _intel(),
            "intel_suggestions": [
                {"title": "补一条 AI 实习提醒", "why": "依据：某大厂 AI 岗 80%", "files": ["templates/index.html"], "verify": "首页出现提醒"}
            ],
            "intel_suggestions_error": "",
        }
        text = workplan.render_markdown(run)
        self.assertIn("## 行业动态带来的建议（模型提的，待开发者确认，未进上表）", text)
        self.assertIn("补一条 AI 实习提醒", text)
        self.assertIn("依据：某大厂 AI 岗 80%", text)
        # 行动表里没有它：表格那一行写的是「今天没有必须做的事」
        self.assertIn("今天没有必须做的事", text)
        self.assertLess(text.index("## 行业动态"), text.index("行业动态带来的建议"))
        self.assertLess(text.index("行业动态带来的建议"), text.index("## 说明"))

    def test_error_is_reported_honestly(self):
        from services import workplan

        run = {
            "generated_at": "2027-01-01 10:00:00",
            "results": {},
            "merged": [],
            "intel": _intel(),
            "intel_suggestions": [],
            "intel_suggestions_error": "invalid: 模型超时",
        }
        text = workplan.render_markdown(run)
        self.assertIn("这次没生成建议：invalid: 模型超时", text)


class WeeklyWordingTest(_Base):
    def test_zero_todos_is_not_no_records(self):
        from services import intel_history, iteration_log

        intel_history.record(
            {
                "fetched_at": time.strftime("%Y-%m-%d") + " 09:00:00",
                "brief": "方向",
                "items": [{"title": "简历技巧", "link": "https://e.example/1", "source": "S", "why": "w", "theme": "简历面试"}],
                "source_stats": [], "raw_count": 1, "candidate_count": 1, "mode": "live",
            }
        )
        report = intel_history.weekly(themes=("简历面试",))
        self.assertEqual(report["workorder_days"], 0)
        self.assertIn("最近 7 天没有工单记录", intel_history.render_markdown(report))

        iteration_log.record({"merged": []}, at=time.time())
        report = intel_history.weekly(themes=("简历面试",))
        self.assertEqual(report["workorder_total"], 0)
        self.assertEqual(report["workorder_days"], 1)
        text = intel_history.render_markdown(report)
        self.assertIn("1 天工单记录，但都是 0 条待办", text)
        self.assertNotIn("最近 7 天没有工单记录", text)


class AcceptRouteTest(unittest.TestCase):
    def test_accept_route_creates_and_queues_feedback(self):
        tmp = tempfile.mkdtemp(prefix="zhitu_sug_route_")
        code = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "import app\n"
            "from services import intel_suggest\n"
            "from store import feedback\n"
            "intel_suggest.save([{'title': '来自情报的建议', 'why': '依据：某大厂 AI 岗 80%%', 'files': ['templates/index.html'], 'verify': '首页出现提醒'}])\n"
            "c = app.app.test_client()\n"
            "before = c.get('/__dev/daily').get_data(as_text=True)\n"
            "print('shown', '来自情报的建议' in before, '待你确认' in before)\n"
            "r = c.post('/__dev/daily/suggest/accept', data={'index': '0'})\n"
            "print('post', r.status_code)\n"
            "rows = feedback.queued_items()\n"
            "print('queued', len(rows), rows[0]['title'] if rows else '')\n"
            "print('source', rows[0]['source'] if rows else '')\n"
            "after = c.get('/__dev/daily').get_data(as_text=True)\n"
            "print('removed', '依据：某大厂 AI 岗 80%%' not in after)\n"
        ) % str(ROOT)
        env = dict(os.environ)
        env.update(
            {
                "ZT_DEV": "1",
                "ZT_HEADLESS": "1",
                "PYTHONIOENCODING": "utf-8",
                "ZT_INTEL_AUTOFETCH": "0",
                "ZT_DATA_DIR": tmp,
                "ZT_OPC_REPORTS_DIR": tmp,
                "USERPROFILE": tmp,
            }
        )
        try:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=env, timeout=180,
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        out = proc.stdout
        self.assertIn("shown True True", out)
        self.assertIn("post 302", out)
        self.assertIn("queued 1 来自情报的建议", out)
        self.assertIn("source dev", out)
        self.assertIn("removed True", out)


if __name__ == "__main__":
    unittest.main()
