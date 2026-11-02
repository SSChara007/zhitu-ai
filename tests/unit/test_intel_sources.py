# -*- coding: utf-8 -*-
"""自定义信息源（/__dev/intel 底部那一块）的离线测试。

覆盖：
- save_sources 的四类拒绝（空名称 / 非 http(s) / 重复 url / 超过 20 条），
  且拒绝时配置文件必须一个字节都不变；
- load_sources 在文件损坏时退回默认源，不抛异常；
- 添加 / 删除 / 恢复默认三个路由真的读写文件；
- test_source 的安全白名单与「本地 http.server 样本能解析出条数」。

唯一用到的网络是 127.0.0.1 上的临时 http.server；不访问外网。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import services.intel as intel  # noqa: E402
import web.opc  # noqa: E402


def _ensure_dev_routes():
    """测试进程可能以 DEV_MODE=0 导入 app；补注册一次开发者路由。

    Flask 处理过第一个请求后不允许再加路由，所以必须在模块 import 期完成。
    """
    if "dev_intel_source_add" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_ensure_dev_routes()


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Career Feed</title>
    <item>
      <title>面试时如何谈薪资</title>
      <link>https://example.com/rss/interview</link>
      <description>面试 谈薪 的三个准备</description>
    </item>
    <item>
      <title>Write a better resume</title>
      <link>https://example.com/rss/resume</link>
      <description>resume tips</description>
    </item>
  </channel>
</rss>
"""


class _QuietHandler(SimpleHTTPRequestHandler):
    """本地样本服务器：不要往测试输出里刷每一条 GET 日志。"""

    def log_message(self, *args):  # noqa: D401 —— 覆盖父类日志，签名由父类决定
        pass


class SourceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_sources_")
        self._env = mock.patch.dict(
            os.environ,
            {"ZT_DATA_DIR": self.tmp, "ZT_INTEL_AUTOFETCH": "0"},
            clear=False,
        )
        self._env.start()
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()
        # 这一组用例验证的是配置/路由，不验证 DNS；example.* 域名没有真实
        # 解析结果，若不替换，save_sources 会把「域名不存在」判成不安全。
        # 真正的内网拒绝在 test_intel.py 的 SSRF 用例里用真实解析验证。
        self._resolve = mock.patch.object(
            intel, "_resolve_addresses", return_value=["93.184.216.34"]
        )
        self._resolve.start()
        self.client = app_module.app.test_client()
        self.path = os.path.join(self.tmp, "intel_sources.json")

    def tearDown(self):
        self._resolve.stop()
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 小工具 ----------

    def _seed(self, items: list[dict]) -> None:
        ok, message = intel.save_sources(items)
        self.assertTrue(ok, message)

    def _read_bytes(self) -> bytes:
        with open(self.path, "rb") as f:
            return f.read()

    def _read_json(self) -> list:
        with open(self.path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _assert_rejected(self, items: list[dict], keyword: str) -> None:
        before = self._read_bytes()
        ok, message = intel.save_sources(items)
        self.assertFalse(ok, "不合格的配置必须整份拒绝")
        self.assertIn(keyword, message)
        self.assertEqual(self._read_bytes(), before, "拒绝时文件不能变")


class TestSaveSources(SourceTestCase):
    def test_accepts_valid_rows_and_writes_dict_shape(self):
        self._seed(
            [
                {"name": "Local Feed", "url": "https://example.com/feed.xml"},
                {"name": "Atom Feed", "url": "http://example.com/atom.xml"},
            ]
        )
        self.assertEqual(
            self._read_json(),
            [
                {"name": "Local Feed", "url": "https://example.com/feed.xml"},
                {"name": "Atom Feed", "url": "http://example.com/atom.xml"},
            ],
        )

    def test_rejects_empty_name(self):
        self._seed([{"name": "Base", "url": "https://base.example/feed"}])
        self._assert_rejected(
            [{"name": "  ", "url": "https://bad.example/feed"}],
            "名称不能为空",
        )

    def test_rejects_name_longer_than_30_chars(self):
        self._seed([{"name": "Base", "url": "https://base.example/feed"}])
        self._assert_rejected(
            [{"name": "名" * 31, "url": "https://bad.example/feed"}],
            "30",
        )

    def test_rejects_every_non_http_scheme(self):
        self._seed([{"name": "Base", "url": "https://base.example/feed"}])
        for bad in (
            "file:///C:/Windows/win.ini",
            "ftp://example.com/feed.xml",
            "javascript:alert(1)",
            "data:text/xml,<rss/>",
        ):
            with self.subTest(url=bad):
                self._assert_rejected(
                    [{"name": "Bad", "url": bad}],
                    "http",
                )

    def test_rejects_duplicate_url(self):
        self._seed([{"name": "Base", "url": "https://base.example/feed"}])
        self._assert_rejected(
            [
                {"name": "One", "url": "https://same.example/feed"},
                {"name": "Two", "url": "https://same.example/feed"},
            ],
            "重复",
        )

    def test_rejects_more_than_max_sources(self):
        self._seed([{"name": "Base", "url": "https://base.example/feed"}])
        too_many = [
            {"name": f"Feed {index}", "url": f"https://example.com/{index}.xml"}
            for index in range(intel.MAX_SOURCES + 1)
        ]
        self._assert_rejected(too_many, str(intel.MAX_SOURCES))

    def test_does_not_write_when_any_row_is_bad(self):
        self._seed([{"name": "Base", "url": "https://base.example/feed"}])
        # 第一条合法、第二条非法：整份都不写，不能留下「半套配置」。
        self._assert_rejected(
            [
                {"name": "Good", "url": "https://good.example/feed"},
                {"name": "Bad", "url": "ftp://bad.example/feed"},
            ],
            "第 2 条",
        )


class TestLoadSources(SourceTestCase):
    def test_broken_file_falls_back_to_defaults_without_raising(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(intel.load_sources(), intel.DEFAULT_SOURCES)

    def test_non_list_root_falls_back_to_defaults(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"name": "not a list"}, f)
        self.assertEqual(intel.load_sources(), intel.DEFAULT_SOURCES)

    def test_empty_list_is_respected_as_user_choice(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump([], f)
        self.assertEqual(intel.load_sources(), [])


class TestSourceRoutes(SourceTestCase):
    def test_add_route_writes_the_file(self):
        response = self.client.post(
            "/__dev/intel/source/add",
            data={"name": "My Feed", "url": "https://my.example/rss.xml"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已添加信息源", response.get_data(as_text=True))

        saved = intel.load_sources()
        self.assertIn(
            {"name": "My Feed", "url": "https://my.example/rss.xml"},
            saved,
        )
        # 首次添加基于默认清单，写盘后应保留默认 + 新增。
        self.assertEqual(len(saved), len(intel.DEFAULT_SOURCES) + 1)

    def test_invalid_add_flashes_reason_and_writes_nothing(self):
        response = self.client.post(
            "/__dev/intel/source/add",
            data={"name": "", "url": "https://bad.example/feed"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("名称不能为空", response.get_data(as_text=True))
        self.assertFalse(os.path.exists(self.path), "校验失败不能创建配置文件")

    def test_delete_route_removes_by_url(self):
        self._seed(
            [
                {"name": "Keep", "url": "https://keep.example/feed"},
                {"name": "Drop", "url": "https://drop.example/feed"},
            ]
        )
        response = self.client.post(
            "/__dev/intel/source/delete",
            data={"url": "https://drop.example/feed"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已删除信息源", response.get_data(as_text=True))
        self.assertEqual(
            self._read_json(),
            [{"name": "Keep", "url": "https://keep.example/feed"}],
        )

    def test_delete_unknown_url_leaves_file_unchanged(self):
        self._seed([{"name": "Keep", "url": "https://keep.example/feed"}])
        before = self._read_bytes()
        response = self.client.post(
            "/__dev/intel/source/delete",
            data={"url": "https://missing.example/feed"},
            follow_redirects=True,
        )
        self.assertIn("没有找到这个信息源", response.get_data(as_text=True))
        self.assertEqual(self._read_bytes(), before)

    def test_reset_route_restores_defaults(self):
        self._seed([{"name": "Custom", "url": "https://custom.example/feed"}])
        response = self.client.post(
            "/__dev/intel/source/reset", follow_redirects=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已恢复默认信息源", response.get_data(as_text=True))
        self.assertEqual(intel.load_sources(), intel.DEFAULT_SOURCES)
        self.assertEqual(len(self._read_json()), len(intel.DEFAULT_SOURCES))


class TestTestSource(SourceTestCase):
    def test_rejects_file_url_before_any_fetch(self):
        result = intel.test_source("file:///C:/Windows/win.ini")
        self.assertFalse(result["ok"])
        self.assertEqual(result["count"], 0)
        self.assertIn("http", result["error"])

    def test_rejects_other_unsafe_schemes(self):
        for bad in ("ftp://example.com/feed.xml", "javascript:alert(1)", "data:text/xml,x"):
            with self.subTest(url=bad):
                result = intel.test_source(bad)
                self.assertFalse(result["ok"])
                self.assertIn("http", result["error"])

    def test_counts_items_from_local_http_server(self):
        with open(os.path.join(self.tmp, "feed.xml"), "w", encoding="utf-8") as f:
            f.write(RSS_SAMPLE)

        handler = partial(_QuietHandler, directory=self.tmp)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/feed.xml"
            result = intel.test_source(url)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["error"], "")


if __name__ == "__main__":
    unittest.main()
