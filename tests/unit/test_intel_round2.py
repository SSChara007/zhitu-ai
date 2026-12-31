# -*- coding: utf-8 -*-
"""回归：情报第二轮（中文来源 + 速览/主题 + 长期留存 + 周报 + 自动跑）。

锁住用户确认过的边界：
1. 这一轮默认来源全部免登录、中文为主（五个 Google News 主题 + 牛客 + GitHub）；
2. 「每日速览」与主题只来自模型/规则的输出，不再编造；
3. 情报按天长期留存；周报是确定性统计（没有模型调用）；
4. 每天自动跑是两条 Windows 任务计划 + 当天去重，测试里绝不真的建任务。
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _ts(days_ago=0, hour=12):
    parts = time.localtime(time.time() - days_ago * 86400)
    return time.mktime((parts[0], parts[1], parts[2], hour, 0, 0, 0, 0, -1))


def _day(days_ago=0):
    return time.strftime("%Y-%m-%d", time.localtime(_ts(days_ago)))


def _item(title, theme="简历面试", link=None, why="为什么"):
    return {
        "title": title,
        "link": link or f"https://example.com/{abs(hash(title))}",
        "source": "S",
        "why": why,
        "theme": theme,
    }


def _payload(date_str, items, brief="", raw=10):
    return {
        "fetched_at": f"{date_str} 09:00:00",
        "brief": brief,
        "items": items,
        "source_stats": [
            {"name": "S", "url": "https://s.example/feed", "ok": True, "count": 3, "error": ""}
        ],
        "raw_count": raw,
        "candidate_count": raw,
        "mode": "live",
    }


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_data = os.environ.get("ZT_DATA_DIR")
        self._old_reports = os.environ.get("ZT_OPC_REPORTS_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_intel2_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ["ZT_OPC_REPORTS_DIR"] = self.tmp

    def tearDown(self):
        for key, old in (
            ("ZT_DATA_DIR", self._old_data),
            ("ZT_OPC_REPORTS_DIR", self._old_reports),
        ):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(self.tmp, ignore_errors=True)


class SourcesTest(_Base):
    def test_defaults_are_chinese_and_login_free(self):
        from services import intel

        names = [s["name"] for s in intel.DEFAULT_SOURCES]
        self.assertEqual(sum(1 for n in names if "Google News" in n), 5, names)
        self.assertTrue(any("牛客" in n for n in names), names)
        self.assertEqual(sum(1 for n in names if "GitHub" in n), 2, names)
        for old in ("ResumeWorded", "ResumeGenius", "CareerSidekick", "Coursera", "Glassdoor"):
            self.assertFalse(any(old in n for n in names), f"旧英文源还在：{old}")
        kinds = {s.get("kind", "rss") for s in intel.DEFAULT_SOURCES}
        self.assertEqual(kinds, {"rss", "nowcoder", "github_new", "github_search"})
        urls = [s["url"] for s in intel.DEFAULT_SOURCES]
        self.assertEqual(len(urls), len(set(urls)))
        self.assertTrue(all(u.startswith("https://") for u in urls))

    def test_kind_survives_save_and_load(self):
        from services import intel

        ok, message = intel.save_sources(
            [
                {"name": "G", "url": "https://api.github.com/search/repositories", "kind": "github_new"},
                {"name": "R", "url": "https://example.com/feed"},
            ]
        )
        self.assertTrue(ok, message)
        loaded = intel.load_sources()
        self.assertEqual(loaded[0]["kind"], "github_new")
        self.assertNotIn("kind", loaded[1])

    def test_unknown_kind_is_rejected(self):
        from services import intel

        ok, message = intel.save_sources(
            [{"name": "X", "url": "https://example.com/feed", "kind": "web_robot"}]
        )
        self.assertFalse(ok)
        self.assertIn("不支持", message)

    def test_parse_github_search(self):
        from services import intel

        data = json.dumps(
            {
                "items": [
                    {
                        "full_name": "a/b",
                        "html_url": "https://github.com/a/b",
                        "description": "system design",
                        "stargazers_count": 100,
                    }
                ]
            }
        ).encode("utf-8")
        rows = intel._parse_github_search(data)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "a/b")
        self.assertIn("★100", rows[0]["summary"])
        with self.assertRaises(ValueError):
            intel._parse_github_search(b"not json")

    def test_parse_nowcoder_dedupes_title_links(self):
        from services import intel

        html = (
            '<a href="/discuss/1?sourceSSR=search" class="tw-cursor-pointer po">标题一</a>'
            '<a href="/discuss/1?sourceSSR=search" class="tw-cursor-pointer po">标题一</a>'
            '<a href="/discuss/2" class="foo">正文链接</a>'
        ).encode("utf-8")
        rows = intel._parse_nowcoder(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "标题一")
        self.assertTrue(rows[0]["link"].startswith("https://www.nowcoder.com/discuss/1"))

    def test_fetch_rows_dispatches_by_kind(self):
        from services import intel

        with mock.patch.object(
            intel, "_read_url", return_value=b'{"items":[]}'
        ) as reader:
            with self.assertRaises(ValueError):
                intel._fetch_rows("https://api.github.com/search/repositories", "github_search")
        reader.assert_called_once()


class ThemeTest(unittest.TestCase):
    def test_theme_by_rules(self):
        from services import intel

        cases = {
            "2027 届校招时间线发布": "校招政策",
            "简历怎么写才有面试机会": "简历面试",
            "行业趋势与岗位变化": "行业岗位",
            "毕业生平均工资数据报告": "薪资就业",
            "大厂扩招实习岗位": "公司招聘",
        }
        for text, want in cases.items():
            self.assertEqual(intel.theme_by_rules({"title": text}), want, text)

    def test_unknown_theme_falls_back_to_rules(self):
        from services import intel

        pool = [
            {"title": "简历技巧", "link": "https://e.example/1", "source": "S", "summary": ""}
        ]
        row = intel._coerce_entry(
            {"index": 1, "why": "有用", "theme": "胡编的主题"}, pool
        )
        self.assertEqual(row["theme"], "简历面试")


class HistoryTest(_Base):
    def test_record_then_by_day_takes_last(self):
        from services import intel_history

        intel_history.record(_payload(_day(1), [_item("甲")]))
        intel_history.record(_payload(_day(0), [_item("旧")]))
        intel_history.record(_payload(_day(0), [_item("新")]))
        days = intel_history.by_day(days=7)
        self.assertEqual([d["date"] for d in days], [_day(1), _day(0)])
        self.assertEqual(days[-1]["items"][0]["title"], "新")

    def test_demo_is_not_recorded(self):
        from services import intel_history

        with mock.patch.object(__import__("config"), "DEMO_MODE", True):
            intel_history.record(_payload(_day(0), [_item("快照")]))
        self.assertFalse(os.path.exists(intel_history.history_path()))

    def test_weekly_fields(self):
        from services import intel_history, iteration_log

        # 上一个 7 天窗口里只有「公司招聘」；本窗口有「简历面试」「校招政策」
        intel_history.record(_payload(_day(9), [_item("大厂招聘", "公司招聘")]))
        intel_history.record(
            _payload(_day(2), [_item("2027 校招时间线发布", "校招政策"), _item("简历技巧", "简历面试")])
        )
        intel_history.record(_payload(_day(0), [_item("简历技巧", "简历面试")]))
        iteration_log.record(
            {"merged": [{"title": "2027 校招时间线核对", "priority": "P1"}]},
            at=_ts(0),
        )

        report = intel_history.weekly(themes=("校招政策", "简历面试", "行业岗位", "薪资就业", "公司招聘"))
        self.assertTrue(report["has_data"])
        self.assertEqual(len(report["days"]), 2)
        self.assertEqual(report["days"][-1]["selected"], 1)
        repeated = {t["theme"]: t for t in report["repeated_themes"]}
        self.assertIn("简历面试", repeated)
        self.assertEqual(repeated["简历面试"]["days"], 2)
        self.assertTrue(report["has_previous"])
        self.assertIn("校招政策", report["new_themes"])
        self.assertIn("公司招聘", report["gone_themes"])
        self.assertTrue(report["relations"], "工单与情报有词面重合时应该能配对上")
        self.assertGreaterEqual(report["workorder_total"], 1)

    def test_weekly_and_report_file(self):
        from services import intel_history

        empty = intel_history.weekly(themes=("简历面试",))
        self.assertFalse(empty["has_data"])
        self.assertIsNone(intel_history.write_report(empty))

        intel_history.record(_payload(_day(0), [_item("简历技巧", "简历面试")]))
        report = intel_history.weekly(themes=("简历面试",))
        path = intel_history.write_report(report)
        self.assertTrue(path and path.endswith(".md"))
        text = Path(path).read_text(encoding="utf-8")
        for needle in ("每天抓了多少", "反复出现的主题", "新出现 / 消失的主题", "值得关注的条目", "和工单的关系"):
            self.assertIn(needle, text)


class AutorunTest(_Base):
    def test_command_shape(self):
        from services import autorun

        with mock.patch.object(sys, "frozen", False, create=True):
            cmd = autorun.command()
        self.assertIn("--run-once --dev", cmd)
        self.assertIn("app.py", cmd)

    def test_enable_registers_two_tasks(self):
        from services import autorun

        calls = []

        def fake_run(*args):
            calls.append(args)
            return 0, "SUCCESS"

        with mock.patch.object(autorun, "_run", side_effect=fake_run), \
             mock.patch.object(autorun.os, "name", "nt"):
            ok, message = autorun.enable()
        self.assertTrue(ok, message)
        self.assertEqual(len(calls), 2)
        self.assertIn("ONLOGON", calls[0])
        self.assertIn("DAILY", calls[1])
        self.assertIn("08:00", calls[1])
        self.assertTrue(autorun.status()["enabled"])

    def test_enable_failure_is_reported(self):
        from services import autorun

        with mock.patch.object(autorun, "_run", return_value=(1, "拒绝访问")), \
             mock.patch.object(autorun.os, "name", "nt"):
            ok, message = autorun.enable()
        self.assertFalse(ok)
        self.assertIn("拒绝访问", message)
        self.assertFalse(autorun.status()["enabled"])

    def test_disable_deletes_tasks_and_clears_state(self):
        from services import autorun

        with mock.patch.object(autorun, "_run", return_value=(0, "SUCCESS")) as run, \
             mock.patch.object(autorun.os, "name", "nt"):
            ok, _ = autorun.enable()
            self.assertTrue(ok)
            ok, message = autorun.disable()
        self.assertTrue(ok, message)
        self.assertFalse(autorun.status()["enabled"])


class RunOnceTest(_Base):
    def test_has_today_record(self):
        from services import iteration_log

        self.assertFalse(iteration_log.has_today_record())
        iteration_log.record({"merged": []}, at=time.time())
        self.assertTrue(iteration_log.has_today_record())

    def test_skips_when_already_ran_today(self):
        import app
        from services import iteration_log, pipeline_run

        iteration_log.record({"merged": []}, at=time.time())
        with mock.patch.object(pipeline_run, "start_run") as start:
            code = app._run_once_main()
        self.assertEqual(code, 0)
        start.assert_not_called()

    def test_runs_pipeline_when_not_run(self):
        import app
        from services import pipeline_run

        state = {"stages": {"ticket": {"state": "done", "headline": "x", "detail": "y"}}}
        with mock.patch.object(pipeline_run, "start_run") as start, \
             mock.patch.object(pipeline_run, "wait_idle", return_value=True), \
             mock.patch.object(pipeline_run, "status", return_value=state):
            code = app._run_once_main()
        self.assertEqual(code, 0)
        start.assert_called_once()

    def test_template_has_brief_and_weekly(self):
        intel_html = (ROOT / "templates" / "opc_intel.html").read_text(encoding="utf-8")
        self.assertIn("今日速览", intel_html)
        self.assertIn("最近 7 天情报周报", intel_html)
        self.assertIn("反复出现的主题", intel_html)
        daily_html = (ROOT / "templates" / "opc_daily.html").read_text(encoding="utf-8")
        self.assertIn("intel.brief", daily_html)
        opc_html = (ROOT / "templates" / "opc.html").read_text(encoding="utf-8")
        self.assertIn("开启自动跑", opc_html)


if __name__ == "__main__":
    unittest.main()
