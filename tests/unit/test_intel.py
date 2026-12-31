# -*- coding: utf-8 -*-
"""行业情报（采集 → 规则筛选 → 一次模型摘要）的离线测试。

全部用固定 XML 样本 / file:// / mock 模型，不访问真实外网：
- 解析与去重是纯函数，直接喂样本；
- refresh 的缓存、降级用 mock 替换 fetch_all / summarize；
- 页面用临时 ZT_DATA_DIR 里的缓存文件驱动。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import services.intel as intel  # noqa: E402
import services.workplan as workplan  # noqa: E402
import web.opc  # noqa: E402
from llm import LLMError  # noqa: E402


def _ensure_dev_routes():
    """测试进程通常以 DEV_MODE=0 导入 app；补注册一次开发者路由。

    和 test_opc_extra 用同一个检查：Flask 一旦处理过请求就不能再加路由，
    所以必须在模块 import 期（discover 收齐所有模块、尚未跑用例）完成。
    """
    if "dev_intel_home" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_ensure_dev_routes()


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Career Feed</title>
    <item>
      <title>面试时如何谈薪资</title>
      <link>https://example.com/rss/interview</link>
      <pubDate>Mon, 02 Nov 2026 08:00:00 GMT</pubDate>
      <description><![CDATA[<p>面试 谈薪 的三个准备</p>]]></description>
    </item>
    <item>
      <title>Write a better resume</title>
      <link>https://example.com/rss/resume</link>
      <pubDate>Sun, 01 Nov 2026 09:30:00 GMT</pubDate>
      <description>resume tips for internship applicants</description>
    </item>
  </channel>
</rss>
"""

ATOM_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Hiring Trends</title>
  <entry>
    <title>2026 internship hiring trends</title>
    <link rel="self" href="https://example.com/atom/entry-1/self"/>
    <link rel="alternate" href="https://example.com/atom/entry-1"/>
    <published>2026-11-02T10:00:00Z</published>
    <summary>Hiring is recovering for internship roles.</summary>
  </entry>
  <entry>
    <title>How to prepare for a job interview</title>
    <link href="https://example.com/atom/entry-2"/>
    <updated>2026-11-01T10:00:00Z</updated>
    <content>interview preparation checklist</content>
  </entry>
</feed>
"""


def _candidates(count: int = 3) -> list[dict]:
    return [
        {
            "title": f"求职 面试 技巧 {i}",
            "link": f"https://example.com/item/{i}",
            "source": "Local",
            "summary": "简历 实习 招聘",
        }
        for i in range(count)
    ]


def _fetched(items: list[dict], mode: str = "live") -> dict:
    return {
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "sources": [{"name": "Local", "ok": True, "count": len(items), "error": ""}],
        "items": items,
    }


class TestParsing(unittest.TestCase):
    def test_rss2_fields(self):
        rows = intel.parse_feed(RSS_SAMPLE)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "面试时如何谈薪资")
        self.assertEqual(rows[0]["link"], "https://example.com/rss/interview")
        self.assertIn("Mon, 02 Nov 2026", rows[0]["published"])
        self.assertIn("面试", rows[0]["summary"])

    def test_atom_fields_and_alternate_link(self):
        rows = intel.parse_feed(ATOM_SAMPLE)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "2026 internship hiring trends")
        # rel=self 不能当文章链接；必须选 alternate。
        self.assertEqual(rows[0]["link"], "https://example.com/atom/entry-1")
        self.assertEqual(rows[0]["published"], "2026-11-02T10:00:00Z")
        # 第二条没有 rel、用 published 之外的 updated，也要能读出来。
        self.assertEqual(rows[1]["link"], "https://example.com/atom/entry-2")
        self.assertEqual(rows[1]["published"], "2026-11-01T10:00:00Z")

    def test_html_page_is_not_mistaken_for_empty_feed(self):
        # 有的站点会把 HTML 页面当 feed 返回；良构 HTML 能骗过 ET，
        # 但绝不能显示成「成功抓到 0 条」。
        with self.assertRaises(ValueError):
            intel.parse_feed("<html><body><p>not a feed</p></body></html>")

    def test_missing_fields_are_skipped_without_raising(self):
        sample = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item><title>只有标题</title></item>
          <item><link>https://example.com/no-title</link></item>
          <item><title> </title><link>https://example.com/blank</link></item>
          <item><title>javascript</title><link>javascript:alert(1)</link></item>
          <item><title>完整</title><link>https://example.com/ok</link></item>
        </channel></rss>"""
        rows = intel.parse_feed(sample)
        self.assertEqual([row["title"] for row in rows], ["完整"])
        self.assertEqual(rows[0]["published"], "")
        self.assertEqual(rows[0]["summary"], "")


class TestScoringAndDedup(unittest.TestCase):
    def test_dedup_by_link_query_and_normalized_title(self):
        rows = intel.score(
            [
                {"title": "面试技巧", "link": "https://a.com/x?utm=1"},
                {"title": "面试技巧", "link": "https://a.com/x?utm=2"},
                {"title": "Resume Tips", "link": "https://b.com/1"},
                {"title": "  resume   tips ", "link": "https://b.com/2"},
                {"title": "求职市场", "link": "https://c.com/1"},
            ]
        )
        self.assertEqual(len(rows), 3)

    def test_job_keywords_rank_first(self):
        rows = intel.score(
            [
                {"title": "React 19 发布了", "link": "https://e.com/tech", "summary": ""},
                {"title": "面试时怎么讲项目", "link": "https://e.com/interview", "summary": ""},
                {
                    "title": "2026 实习招聘趋势",
                    "link": "https://e.com/internship",
                    "summary": "校招 岗位",
                },
                {"title": "写简历的三个坑", "link": "https://e.com/resume", "summary": ""},
            ]
        )
        self.assertEqual(rows[0]["title"], "2026 实习招聘趋势")
        self.assertEqual(rows[-1]["title"], "React 19 发布了")
        self.assertGreaterEqual(
            [row["score"] for row in rows],
            [0, 0, 0, 0],
        )
        self.assertEqual([row["score"] for row in rows], sorted(
            [row["score"] for row in rows], reverse=True
        ))


class TestSummarize(unittest.TestCase):
    def test_invalid_json_returns_error_without_raising(self):
        with mock.patch.object(intel.llm, "chat", return_value="这不是 JSON"):
            rows, brief, error = intel.summarize(_candidates())
        self.assertEqual(rows, [])
        self.assertEqual(brief, "")
        self.assertTrue(error)

    def test_no_api_key_returns_error_without_raising(self):
        error = LLMError("尚未配置 API Key", kind="no_key")
        with mock.patch.object(intel.llm, "chat", side_effect=error):
            rows, brief, message = intel.summarize(_candidates())
        self.assertEqual(rows, [])
        self.assertIn("no_key", message)

    def test_valid_model_output_maps_back_to_real_links(self):
        payload = json.dumps(
            {
                "brief": "今天最值得看的是面试题和简历写法。",
                "items": [
                    {"index": 1, "why": "这条能帮你在面试里讲清项目", "theme": "简历面试"}
                ],
            },
            ensure_ascii=False,
        )
        with mock.patch.object(intel.llm, "chat", return_value=payload):
            rows, brief, error = intel.summarize(_candidates())
        self.assertEqual(error, "")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["link"], "https://example.com/item/0")
        self.assertEqual(rows[0]["source"], "Local")
        self.assertLessEqual(len(rows[0]["why"]), 40)
        self.assertEqual(rows[0]["theme"], "简历面试")
        self.assertIn("面试题", brief)


class TestRefreshOffline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_intel_")
        self._env = mock.patch.dict(
            os.environ,
            {"ZT_DATA_DIR": self.tmp, "ZT_INTEL_AUTOFETCH": "0"},
            clear=False,
        )
        self._env.start()
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()

    def tearDown(self):
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_summarize_failure_falls_back_to_rule_top_six(self):
        items = _candidates(8)
        with mock.patch.object(intel, "fetch_all", return_value=_fetched(items)), \
                mock.patch.object(intel, "summarize", return_value=([], "", "模型失败")):
            result = intel.refresh(force=True)

        self.assertEqual(result["mode"], "fallback")
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["items"]), 6)
        self.assertTrue(all(item["why"] == "" for item in result["items"]))
        self.assertIn("模型失败", result["error"])

    def test_same_day_cache_means_fetch_runs_once(self):
        calls = {"count": 0}

        def fake_fetch(with_network=True):
            calls["count"] += 1
            return _fetched(_candidates(3))

        with mock.patch.object(intel, "fetch_all", side_effect=fake_fetch), \
                mock.patch.object(intel, "summarize", return_value=([], "", "no model")):
            first = intel.refresh(force=True)
            second = intel.refresh()

        self.assertEqual(calls["count"], 1, "同一天第二次必须直接读缓存")
        self.assertEqual(first["items"], second["items"])
        self.assertIsNotNone(intel.cached())
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "intel_cache.json")))

    def test_force_ignores_today_cache(self):
        calls = {"count": 0}

        def fake_fetch(with_network=True):
            calls["count"] += 1
            return _fetched(_candidates(2))

        with mock.patch.object(intel, "fetch_all", side_effect=fake_fetch), \
                mock.patch.object(intel, "summarize", return_value=([], "", "no model")):
            intel.refresh(force=True)
            intel.refresh(force=True)

        self.assertEqual(calls["count"], 2)

    def test_dev_mode_off_writes_nothing_and_makes_no_request(self):
        with mock.patch.object(config, "DEV_MODE", False), \
                mock.patch.object(intel, "fetch_all") as fetch:
            result = intel.refresh(force=True)
        fetch.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "intel_cache.json")))
        self.assertFalse(result["ok"])

    def test_fetch_all_rejects_file_url_as_unsafe(self):
        """file:// 现在是明确拒绝的：读本机文件不能算「抓公开信息源」。

        真实联网的解析路径由 test_intel_sources 里的本地 http.server 覆盖；
        这里验证配置里混入 file:// 时，单源失败而整个阶段仍能返回结构化结果。
        """
        feed = os.path.join(self.tmp, "feed.xml")
        with open(feed, "w", encoding="utf-8") as f:
            f.write(RSS_SAMPLE)
        with open(os.path.join(self.tmp, "intel_sources.json"), "w", encoding="utf-8") as f:
            json.dump([{"name": "Local", "url": Path(feed).as_uri()}], f)

        result = intel.fetch_all()

        self.assertEqual(result["mode"], "live")
        self.assertFalse(result["sources"][0]["ok"])
        self.assertIn("http", result["sources"][0]["error"])
        self.assertEqual(result["items"], [])

    def test_broken_sources_config_falls_back_to_defaults(self):
        with open(os.path.join(self.tmp, "intel_sources.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(intel.load_sources(), intel.DEFAULT_SOURCES)


class TestWorkplanIntelSection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_intel_plan_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_markdown_has_intel_section_after_actions(self):
        run = workplan.run_all(
            root=self.tmp,
            intel={
                "items": [
                    {
                        "title": "面试趋势",
                        "link": "https://example.com/a",
                        "source": "The Muse",
                        "why": "帮你准备面试",
                    }
                ],
                "mode": "live",
            },
        )
        text = workplan.render_markdown(run)

        self.assertIn("## 行业动态（参考，不产生代码改动）", text)
        self.assertIn("[面试趋势](https://example.com/a)", text)
        self.assertIn("The Muse · 帮你准备面试", text)
        self.assertLess(text.index("要动手的事"), text.index("行业动态（参考"))
        self.assertLess(text.index("行业动态（参考"), text.index("## 说明"))

    def test_markdown_without_intel_still_has_section_and_says_so(self):
        run = workplan.run_all(root=self.tmp, intel=None)
        text = workplan.render_markdown(run)
        self.assertIn("## 行业动态（参考，不产生代码改动）", text)
        self.assertIn("（今天没有抓到行业动态）", text)
        self.assertEqual(run["intel"], None)


class TestIntelPages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_intel_page_")
        self._env = mock.patch.dict(
            os.environ,
            {"ZT_DATA_DIR": self.tmp, "ZT_INTEL_AUTOFETCH": "0"},
            clear=False,
        )
        self._env.start()
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()
        self.client = app_module.app.test_client()

    def tearDown(self):
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_cache(self, fetched_at: str) -> None:
        payload = {
            "ok": True,
            "fetched_at": fetched_at,
            "source_stats": [
                {"name": "The Muse", "ok": True, "count": 2, "error": ""},
                {"name": "Vault", "ok": False, "count": 0, "error": "timeout"},
            ],
            "items": [
                {
                    "title": "面试趋势",
                    "link": "https://example.com/intel",
                    "source": "The Muse",
                    "why": "和你准备面试有关",
                }
            ],
            "error": "",
            "mode": "live",
        }
        with open(os.path.join(self.tmp, "intel_cache.json"), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    def test_page_shows_cards_sources_and_scope_line(self):
        self._write_cache(time.strftime("%Y-%m-%d %H:%M:%S"))
        resp = self.client.get("/__dev/intel")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertIn("只作参考，不会自动变成代码改动", html)
        self.assertIn("不涉及你的简历、JD 或任何本地数据", html)
        self.assertIn("面试趋势", html)
        self.assertIn('target="_blank"', html)
        self.assertIn('rel="noopener"', html)
        self.assertIn("The Muse", html)
        self.assertIn("和你准备面试有关", html)
        self.assertIn("共 1 条", html)
        self.assertNotIn("这是旧数据", html)

    def test_stale_cache_shows_old_data_button(self):
        yesterday = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 86400)
        )
        self._write_cache(yesterday)
        html = self.client.get("/__dev/intel").get_data(as_text=True)
        self.assertIn("这是旧数据", html)
        self.assertIn("这是旧数据，重抓", html)

    def test_daily_page_bottom_has_same_intel(self):
        self._write_cache(time.strftime("%Y-%m-%d %H:%M:%S"))
        # 让 _DAILY_RUN 先存在（模拟启动时已 warm 过），再确认页面仍会挂上最新情报。
        web.opc.warm_daily()
        html = self.client.get("/__dev/daily").get_data(as_text=True)
        self.assertEqual(self.client.get("/__dev/daily").status_code, 200)
        self.assertIn("行业动态（参考）", html)
        self.assertIn("面试趋势", html)
        self.assertIn("和你准备面试有关", html)
        # 顶部四个检查器区域保持原样。
        self.assertIn("检查了什么", html)


class TestDevOff(unittest.TestCase):
    def test_intel_route_404_and_no_cache_file(self):
        tmp = tempfile.mkdtemp(prefix="zhitu_intel_off_")
        try:
            env = os.environ.copy()
            env.pop("ZT_DEV", None)
            env["ZT_DEV"] = "0"
            env["ZT_HEADLESS"] = "1"
            env["ZT_INTEL_AUTOFETCH"] = "0"
            env["ZT_DATA_DIR"] = tmp
            code = (
                "import os, app\n"
                "c = app.app.test_client()\n"
                "print(c.get('/__dev/intel').status_code)\n"
                "print(os.path.exists(os.path.join(os.environ['ZT_DATA_DIR'], 'intel_cache.json')))\n"
            )
            out = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            lines = [line for line in out.stdout.splitlines() if line.strip()]
            self.assertEqual(lines, ["404", "False"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestSsrfAndFetchSafety(unittest.TestCase):
    """抓取层的安全边界：SSRF、重定向、XML 声明与阶段超时。

    这里直接测 _validate_url/_read_url，不启动页面；需要「公网」的用例
    统一替换 _resolve_addresses，避免测试依赖真实 DNS。
    """

    def test_rejects_loopback_private_and_metadata_targets(self):
        for url in (
            "http://127.0.0.1:5000/feed",
            "http://localhost:8000/feed",
            "http://10.0.0.5/feed",
            "http://192.168.1.1/feed",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/feed",
            "http://0.0.0.0/feed",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://intranet.local/feed",
        ):
            with self.subTest(url=url):
                self.assertIn(
                    "本机或内网",
                    intel._validate_url(url),
                    "内网目标必须在发出请求前被拒绝",
                )

    def test_ipv4_mapped_ipv6_is_treated_as_its_ipv4_address(self):
        # ::ffff:127.0.0.1 在 ipaddress 里既不是 loopback 也不是 private，
        # 不拆开内嵌 IPv4 就会被当成公网地址。
        self.assertTrue(intel._blocked_address("::ffff:127.0.0.1"))
        self.assertTrue(intel._blocked_address("::ffff:10.0.0.5"))
        self.assertFalse(intel._blocked_address("::ffff:93.184.216.34"))

    def test_accepts_public_host_when_every_address_is_public(self):
        with mock.patch.object(
            intel, "_resolve_addresses", return_value=["93.184.216.34"]
        ):
            self.assertEqual(intel._validate_url("https://example.com/feed"), "")

    def test_rejects_when_dns_resolution_fails(self):
        with mock.patch.object(
            intel, "_resolve_addresses", side_effect=OSError("dns unavailable")
        ):
            self.assertIn("无法解析", intel._validate_url("https://no-such.invalid/"))

    def test_rejects_when_any_resolved_address_is_internal(self):
        with mock.patch.object(
            intel,
            "_resolve_addresses",
            return_value=["93.184.216.34", "10.0.0.5"],
        ):
            self.assertIn(
                "本机或内网", intel._validate_url("https://mixed.example/feed")
            )

    def test_rejects_file_scheme(self):
        self.assertIn("http", intel._validate_url("file:///C:/Windows/win.ini"))

    def test_redirect_to_loopback_is_rejected_before_following(self):
        def address_for(host, port):
            # 第一跳是公网（放行），第二跳是 IP 字面量，应被 _blocked_address 拦下。
            return ["93.184.216.34"] if host == "example.com" else [host]

        with mock.patch.object(intel, "_resolve_addresses", side_effect=address_for), \
                mock.patch.object(
                    intel,
                    "_open_once",
                    return_value=(None, "http://127.0.0.1:5000/feed"),
                ) as opener:
            with self.assertRaises(ValueError) as ctx:
                intel._read_url("https://example.com/feed")
        self.assertIn("跳转被拒绝", str(ctx.exception))
        self.assertEqual(opener.call_count, 1, "被拒绝的跳转不能真的发出去")

    def test_rejects_doctype_and_entity_declarations(self):
        for payload in (
            '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]><rss version="2.0"/>',
            '<!ENTITY x "y"><rss version="2.0"/>',
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError) as ctx:
                    intel.parse_feed(payload)
                self.assertIn("不是受支持", str(ctx.exception))

    def test_fetch_all_returns_at_stage_deadline_and_marks_timeout(self):
        source = {"name": "Slow", "url": "https://slow.example/feed"}
        release = threading.Event()

        def blocked_fetch(name, url, kind="rss"):
            # 模拟 DNS/连接卡住：单源没返回，但阶段不能等它。
            release.wait(3)
            return (
                {"name": name, "url": url, "ok": True, "count": 0, "error": ""},
                [],
            )

        try:
            with mock.patch.object(intel, "load_sources", return_value=[source]), \
                    mock.patch.object(intel, "_fetch_one", side_effect=blocked_fetch):
                started = time.monotonic()
                result = intel.fetch_all(timeout=0.05)
                elapsed = time.monotonic() - started
        finally:
            release.set()

        self.assertLess(elapsed, 0.5, "采集阶段必须到点就返回")
        self.assertEqual(result["mode"], "live")
        self.assertEqual(result["timed_out"], 1)
        self.assertEqual(result["items"], [])
        self.assertFalse(result["sources"][0]["ok"])
        self.assertTrue(result["sources"][0]["timed_out"])
        self.assertIn("超时", result["sources"][0]["error"])


if __name__ == "__main__":
    unittest.main()
