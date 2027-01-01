# -*- coding: utf-8 -*-
"""审核修复（2027-01-01）第 1 批：会话清理可达 + 重置改 POST + 跨站/Host 门控。

背景（Claude Code 审核报告 P1-1 / P1-4）：
- `_cleanup_expired()` 以前只在两个同步路由里调，而它们在前端都被 data-async
  拦到 `/api/analyze`——正常使用永远走不到清理，`_SESSIONS` / 缓存单调增长；
- `/api_key/reset`、`/reset` 是 GET 且不需要 cookie，任意网页一个 `<img>` 就能触发；
- 跨站门控只看主机名不看端口，也没有校验 Host（DNS 重绑定）。
"""
import time
import unittest
from pathlib import Path
from unittest import mock

import app as app_module
import config
from services import cache_util

ROOT = Path(__file__).resolve().parents[2]


class CleanupReachableTest(unittest.TestCase):
    def setUp(self):
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()
        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module._SESSIONS.clear()
        cache_util._CACHE.clear()

    def test_any_session_access_cleans_expired(self):
        """以前只有同步 /resume/process 会清理；现在随便访问一个页面就行。"""
        old = "sid-old-" + str(time.time())
        app_module._SESSIONS[old] = {
            "_created_at": time.time() - 7200,
            "_last_seen": time.time() - 7200,
            "data": {"resume_plain": "旧简历"},
        }
        cache_util.put(old, "k", 1)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(old, app_module._SESSIONS, "过期会话没被清理（清理不可达）")
        self.assertNotIn(old, cache_util._CACHE, "过期会话的缓存成了孤儿")

    def test_current_session_is_never_cleaned(self):
        sid = "sid-cur-" + str(time.time())
        app_module._SESSIONS[sid] = {
            "_created_at": time.time(),
            "_last_seen": time.time() - 7200,   # 装作很久没动，但它就是本次请求的会话
            "data": {"resume_plain": "现在用的"},
        }
        with self.client.session_transaction() as s:
            s["sid"] = sid
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(sid, app_module._SESSIONS, "当前请求自己的会话不能被清掉")


class ResetIsPostTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def test_get_reset_is_rejected(self):
        for path in ("/reset", "/api_key/reset"):
            r = self.client.get(path)
            self.assertGreaterEqual(r.status_code, 400, path)
            self.assertNotIn(r.status_code, (200, 301, 302), path)

    def test_templates_use_post_forms(self):
        for name in ("base.html", "optimized.html", "progress.html"):
            html = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertNotIn("href=\"{{ url_for('reset') }}\"", html, name)
            self.assertNotIn("href=\"{{ url_for('api_key_reset') }}\"", html, name)
        base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("action=\"{{ url_for('api_key_reset') }}\" method=\"post\"", base)


class OriginAndHostTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def test_origin_on_other_local_port_is_rejected(self):
        r = self.client.post("/reset", headers={"Origin": "http://127.0.0.1:8080"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("别的网页", r.get_data(as_text=True))

    def test_origin_on_app_port_is_allowed(self):
        with mock.patch.object(config, "SILICONFLOW_API_KEY", "sk-test"):
            r = self.client.post("/reset", headers={"Origin": "http://127.0.0.1:5000"})
        self.assertLess(r.status_code, 400)

    def test_foreign_host_header_is_rejected(self):
        r = self.client.get("/", headers={"Host": "evil.example.com"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("只在本机运行", r.get_data(as_text=True))

    def test_get_pages_still_work_without_origin(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main()
