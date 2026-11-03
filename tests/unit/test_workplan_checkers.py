# -*- coding: utf-8 -*-
"""每日工单检查器：判定逻辑、异常隔离、优先级排序与开发者端路由。

每个检查器都在临时仓库 / 临时 ZT_DATA_DIR 里跑，绝不去读用户真实数据。
路由用例用子进程隔离 config.DEV_MODE，和现有 dev 门禁测试同一套路。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import services.workplan as workplan  # noqa: E402
from tools.checkers import (  # noqa: E402
    data_shape,
    docs_stale,
    privacy_wording,
    repo_health,
    slow_calls,
)


class CheckerCase(unittest.TestCase):
    def setUp(self):
        self._repo = tempfile.TemporaryDirectory()
        self._data = tempfile.TemporaryDirectory()
        self.root = Path(self._repo.name)
        self.data_dir = Path(self._data.name)
        self._env = mock.patch.dict(
            os.environ, {"ZT_DATA_DIR": str(self.data_dir)}, clear=False
        )
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._repo.cleanup()
        self._data.cleanup()

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_data(self, name: str, data) -> Path:
        path = self.data_dir / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def write_runlog(self, rows) -> Path:
        path = self.data_dir / "runlog.jsonl"
        path.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
            encoding="utf-8",
        )
        return path


class TestDocsStale(CheckerCase):
    def test_stale_test_count_and_deleted_file(self):
        self.write(
            "README.md",
            "**Current baseline: 31 files / 93 tests.**\n"
            "路由在 `routes_main.py` 里。\n",
        )
        self.write(
            "tests/unit/test_a.py",
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_one(self): pass\n"
            "    def test_two(self): pass\n",
        )
        items = docs_stale.run(self.root)
        combined = " ".join(item["title"] + item["detail"] for item in items)
        self.assertIn("93 条", combined)
        self.assertIn("1 个文件 / 2 条用例", combined)
        self.assertIn("routes_main.py", combined)
        self.assertTrue(all(item["verify"] for item in items))

    def test_matching_counts_are_clean(self):
        self.write("README.md", "1 test files / 2 tests，全部通过。\n")
        self.write(
            "tests/unit/test_a.py",
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_one(self): pass\n"
            "    def test_two(self): pass\n",
        )
        self.assertEqual(docs_stale.run(self.root), [])

    def test_missing_readme_is_clean(self):
        self.write(
            "tests/unit/test_a.py",
            "def test_only(self): pass\n",
        )
        self.assertEqual(docs_stale.run(self.root), [])


class TestSlowCalls(CheckerCase):
    def _rows(self, count, duration, ok=True, cache_hit=False):
        return [
            {
                "ts": "2026-11-01T10:00:00",
                "action": "diagnose",
                "duration_ms": duration,
                "ok": ok,
                "cache_hit": cache_hit,
            }
            for _ in range(count)
        ]

    def test_slow_p90_is_reported(self):
        self.write_runlog(self._rows(20, 20_000))
        items = slow_calls.run(self.root)
        self.assertEqual(len(items), 1)
        self.assertIn("p90 20.0s", items[0]["detail"])
        self.assertIn("15s", items[0]["detail"])
        self.assertTrue(items[0]["verify"])

    def test_high_failure_rate_is_reported(self):
        rows = self._rows(14, 1_000) + self._rows(6, 1_000, ok=False)
        self.write_runlog(rows)
        items = slow_calls.run(self.root)
        self.assertEqual(len(items), 1)
        self.assertIn("失败率 30%", items[0]["detail"])

    def test_fast_and_stable_is_clean(self):
        self.write_runlog(self._rows(20, 800))
        self.assertEqual(slow_calls.run(self.root), [])

    def test_cache_hits_are_excluded_before_taking_recent(self):
        # 先写 20 条慢的缓存命中，再写 20 条快的真实调用。
        # 若先截最近 20 条再排除缓存，就会把这批快调用全丢掉、误报慢。
        self.write_runlog(
            self._rows(20, 60_000, cache_hit=True) + self._rows(20, 500)
        )
        self.assertEqual(slow_calls.run(self.root), [])

    def test_missing_runlog_is_clean(self):
        """没有账本 = 没有样本；必须显式声明「未判定」，不能返回空列表装成没问题。"""
        result = slow_calls.run(self.root)
        self.assertEqual(result["items"], [])
        self.assertIn("不判定", result["skipped"])


class TestPrivacyWording(CheckerCase):
    def test_absolute_claim_in_template_is_reported(self):
        self.write("templates/page.html", "<p>我们仅在本地处理您的简历。</p>\n")
        items = privacy_wording.run(self.root)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["files"], ["templates/page.html"])
        self.assertIn("仅在本地处理", items[0]["detail"])
        self.assertTrue(items[0]["verify"])

    def test_key_and_history_exemptions(self):
        self.write(
            "templates/page.html",
            "<p>API Key 只保存在本机，不会上传。</p>\n"
            "<p>历史记录不会上传。</p>\n",
        )
        self.assertEqual(privacy_wording.run(self.root), [])

    def test_data_claim_about_resume_is_reported(self):
        self.write("README.md", "数据不出本机，简历也不会被带走。\n")
        items = privacy_wording.run(self.root)
        self.assertEqual(len(items), 1)
        self.assertIn("数据不出本机", items[0]["detail"])

    def test_clean_wording_is_clean(self):
        self.write(
            "README.md",
            "本地优先，但简历正文会发送给你配置的模型接口。\n",
        )
        self.assertEqual(privacy_wording.run(self.root), [])


class TestDataShape(CheckerCase):
    def _complete_trail(self):
        return [
            {
                "event_id": f"e{index}",
                "created_at": "2026-11-01T10:00:00",
                "kind": "interview",
                "score": 80,
                "app_version": "3.0.0",
            }
            for index in range(2)
        ]

    def test_malformed_files_are_reported(self):
        self.write_data(
            "trail.json",
            [
                {
                    "event_id": "e1",
                    "created_at": "2026-11-01T10:00:00",
                    "kind": "interview",
                    "score": 80,
                },
                {
                    "event_id": "e2",
                    "created_at": "2026-11-01T11:00:00",
                    "kind": "diagnosis",
                },
                "not-a-point",
            ],
        )
        self.write_data(
            "history.json",
            [
                {
                    "id": "h1",
                    "created_at": "2026-11-01T10:00:00",
                    "questions": "not-a-list",
                    "answers": [],
                    "report": {},
                },
                {"id": "h2", "created_at": "2026-11-01T11:00:00"},
            ],
        )
        items = data_shape.run(self.root)
        titles = {item["title"] for item in items}
        self.assertIn("trail.json 有字段不完整的记录", titles)
        self.assertIn("历史数据版本未知", titles)
        self.assertIn("history.json 有字段不完整的记录", titles)
        self.assertTrue(all(item["verify"] for item in items))

    def test_legacy_point_with_id_but_no_event_id_is_not_incomplete(self):
        # v3.0 之前写入的点只有 id，没有 event_id；读层会补空串，
        # 不能把它们整片报成「字段不完整」。
        self.write_data(
            "trail.json",
            [
                {
                    "id": "old1",
                    "created_at": "2025-12-01T10:00:00",
                    "kind": "diagnosis",
                    "score": 60,
                    "app_version": "2.9.0",
                },
                {
                    "id": "old2",
                    "created_at": "2025-12-02T10:00:00",
                    "kind": "interview",
                    "score": 70,
                    "app_version": "2.9.0",
                },
            ],
        )
        self.assertEqual(data_shape.run(self.root), [])

    def test_clean_data_is_clean(self):
        self.write_data("trail.json", self._complete_trail())
        self.write_data(
            "history.json",
            [
                {
                    "id": "h1",
                    "created_at": "2026-11-01T10:00:00",
                    "questions": ["q"],
                    "answers": ["a"],
                    "report": {"overall_score": 80},
                }
            ],
        )
        self.assertEqual(data_shape.run(self.root), [])

    def test_missing_files_are_clean(self):
        self.assertEqual(data_shape.run(self.root), [])

    def test_over_limit_is_reported(self):
        points = self._complete_trail() * 251  # 502 条 > 500
        self.write_data("trail.json", points)
        titles = {item["title"] for item in data_shape.run(self.root)}
        self.assertIn("trail.json 条数超过上限", titles)


class _FakeChecker:
    def __init__(self, name, priority="P2", titles=(), boom=False, verify=True):
        self.NAME = name
        self.TITLE = name.title()
        self.PRIORITY = priority
        self._titles = list(titles)
        self._boom = boom
        self._verify = verify

    def run(self, root):
        if self._boom:
            raise RuntimeError("boom")
        items = []
        for title in self._titles:
            item = {"title": title, "detail": "d", "files": ["a.py"]}
            if self._verify:
                item["verify"] = f"python -c \"print('{title}')\""
            items.append(item)
        return items


class TestWorkplanMerge(unittest.TestCase):
    def test_one_checker_exception_is_isolated(self):
        fake = [
            _FakeChecker("boom", boom=True),
            _FakeChecker("good", titles=["好的行动"]),
        ]
        with mock.patch.object(workplan, "CHECKERS", fake):
            run = workplan.run_all(ROOT)
        self.assertFalse(run["results"]["boom"]["ok"])
        self.assertIn("RuntimeError: boom", run["results"]["boom"]["error"])
        self.assertTrue(run["results"]["good"]["ok"])
        self.assertEqual(len(run["merged"]), 1)
        self.assertEqual(run["merged"][0]["title"], "好的行动")

    def test_priority_sorting_is_stable(self):
        fake = [
            _FakeChecker("late", priority="P2", titles=["P2 的事"]),
            _FakeChecker("first", priority="P0", titles=["P0 的事"]),
            _FakeChecker("middle", priority="P1", titles=["P1 的事"]),
        ]
        with mock.patch.object(workplan, "CHECKERS", fake):
            run = workplan.run_all(ROOT)
        self.assertEqual(
            [item["priority"] for item in run["merged"]], ["P0", "P1", "P2"]
        )
        self.assertEqual(
            [item["id"] for item in run["merged"]], ["T-1", "T-2", "T-3"]
        )

    def test_same_priority_keeps_checker_order(self):
        fake = [
            _FakeChecker("one", priority="P0", titles=["先声明"]),
            _FakeChecker("two", priority="P0", titles=["后声明"]),
        ]
        with mock.patch.object(workplan, "CHECKERS", fake):
            run = workplan.run_all(ROOT)
        self.assertEqual(
            [item["title"] for item in run["merged"]], ["先声明", "后声明"]
        )

    def test_every_merged_item_has_non_empty_verify(self):
        fake = [
            _FakeChecker("missing_verify", titles=["没写复现命令"], verify=False),
            _FakeChecker("with_verify", titles=["写了复现命令"], verify=True),
        ]
        with mock.patch.object(workplan, "CHECKERS", fake):
            run = workplan.run_all(ROOT)
        self.assertEqual(len(run["merged"]), 2)
        for item in run["merged"]:
            self.assertTrue(item["verify"].strip())
        by_title = {item["title"]: item for item in run["merged"]}
        self.assertEqual(by_title["没写复现命令"]["verify"], workplan.DEFAULT_VERIFY)
        self.assertIn("写了复现命令", by_title["写了复现命令"]["verify"])

    def test_non_list_return_is_reported_not_raised(self):
        class Bad:
            NAME = "bad"
            TITLE = "bad"
            PRIORITY = "P2"

            def run(self, root):
                return "not-a-list"

        with mock.patch.object(workplan, "CHECKERS", [Bad()]):
            run = workplan.run_all(ROOT)
        self.assertFalse(run["results"]["bad"]["ok"])
        self.assertIn("TypeError", run["results"]["bad"]["error"])
        self.assertEqual(run["merged"], [])

    def test_render_markdown_contains_verify_and_title(self):
        fake = [_FakeChecker("one", priority="P0", titles=["行动 A"])]
        with mock.patch.object(workplan, "CHECKERS", fake):
            run = workplan.run_all(ROOT)
        text = workplan.render_markdown(run)
        self.assertIn("怎么自己验证", text)
        self.assertIn("行动 A", text)
        self.assertIn("每条都能直接照着做", text)

    # ---------- 诚实性：没判定 ≠ 没问题 ----------

    @staticmethod
    def _run(results, merged=None):
        return {
            "generated_at": "2026-11-02 10:00:00",
            "run_id": "20261102-100000-01",
            "results": results,
            "merged": merged or [],
        }

    @staticmethod
    def _result(ok=True, items=None, skipped="", error=""):
        return {
            "title": "检查器",
            "ok": ok,
            "items": items or [],
            "skipped": skipped,
            "error": error,
            "elapsed_ms": 1,
        }

    def test_skipped_checker_is_marked_undecided_not_green(self):
        run = self._run({"data_shape": self._result(skipped="样本不足，无法判定")})
        text = workplan.render_markdown(run)
        self.assertIn("⊘ 未判定", text)
        self.assertIn("样本不足", text)
        self.assertNotIn("✅ 无问题", text)
        self.assertIn("未判定：data_shape（样本不足，无法判定）", text)
        self.assertIn("本次运行：20261102-100000-01", text)

    def test_empty_actions_when_everything_clean(self):
        run = self._run({"docs_stale": self._result()})
        text = workplan.render_markdown(run)
        self.assertIn("今天没有必须做的事——适合补测试或打磨演示。", text)
        self.assertNotIn("未判定：", text)

    def test_empty_actions_when_some_checks_were_skipped(self):
        run = self._run({"data_shape": self._result(skipped="没有当天数据")})
        text = workplan.render_markdown(run)
        self.assertIn(
            "这次没有必须做的事，但有 1 项因为数据不足没判定", text
        )
        self.assertIn("不要当成", text)
        self.assertNotIn("今天没有必须做的事", text)

    def test_empty_actions_when_a_checker_errored(self):
        run = self._run({"slow_calls": self._result(ok=False, error="RuntimeError: boom")})
        text = workplan.render_markdown(run)
        self.assertIn("有 1 个检查器出错，这次的自查不完整", text)
        self.assertNotIn("今天没有必须做的事", text)

    def test_summarize_never_calls_skipped_ok(self):
        summary = workplan.summarize_results(
            {
                "docs_stale": self._result(),
                "data_shape": self._result(skipped="没有样本"),
            }
        )
        self.assertEqual(summary["level"], "warn")
        self.assertEqual(summary["problems"], 0)
        self.assertIn("未判定 1 项", summary["detail"])
        self.assertNotIn("无问题", summary["headline"])

    def test_real_checkers_all_return_lists(self):
        # 不 patch：四个真实检查器最多读仓库/临时数据目录，都不应抛异常。
        run = workplan.run_all(ROOT)
        # user_reports 读控制台反馈池里已判为「阻塞」的条目；它属于真实检查器。
        self.assertEqual(
            set(run["results"]),
            {"user_reports", "docs_stale", "slow_calls", "privacy_wording", "data_shape"},
        )
        for name, result in run["results"].items():
            self.assertTrue(result["ok"], f"{name}: {result['error']}")
            self.assertIsInstance(result["items"], list)


class TestRepoHealthFastMode(unittest.TestCase):
    def test_fast_mode_reports_tests_as_skipped(self):
        """ZT_FAST_HEALTH=1 不能只返回 []：那等于把「没跑」说成「没问题」。"""
        with mock.patch.dict(os.environ, {"ZT_FAST_HEALTH": "1"}):
            result = repo_health.run(Path(ROOT))
        self.assertIsInstance(result, dict)
        self.assertIn("没跑单元测试", result["skipped"])
        self.assertIsInstance(result["items"], list)


def _run_app(code: str, *, dev: bool, data_dir: str):
    env = os.environ.copy()
    env.pop("ZT_DEV", None)
    env["ZT_DEV"] = "1" if dev else "0"
    env["ZT_HEADLESS"] = "1"
    env["ZT_DATA_DIR"] = data_dir
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )


class DailyDevRoutes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._tmp.cleanup()

    def test_dev_off_daily_is_404(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "print(c.get('/__dev/daily').status_code)\n"
            "print(c.get('/__dev/daily.md').status_code)\n"
            "print(c.post('/__dev/daily/run').status_code)\n"
        )
        out = _run_app(code, dev=False, data_dir=self._tmp.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["404", "404", "404"])

    def test_dev_on_daily_page_and_markdown(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "page = c.get('/__dev/daily')\n"
            "html = page.get_data(as_text=True)\n"
            "print(page.status_code)\n"
            "print('每条都能直接照着做' in html)\n"
            "print('怎么自己验证' in html)\n"
            "md = c.get('/__dev/daily.md')\n"
            "print(md.status_code)\n"
            "print('怎么自己验证' in md.get_data(as_text=True))\n"
            "print(c.post('/__dev/daily/run').status_code)\n"
        )
        out = _run_app(code, dev=True, data_dir=self._tmp.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            out.stdout.split(),
            ["200", "True", "True", "200", "True", "302"],
        )


if __name__ == "__main__":
    unittest.main()
