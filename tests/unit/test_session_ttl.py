# -*- coding: utf-8 -*-
"""会话 TTL：按「最后活跃」判活，且永不删当前请求自己的会话。

旧实现用 _created_at（只在创建时写一次）判断过期，于是正在用的会话会在创建
满 30 分钟那一刻被回收；同步兜底路径紧接着继续往这个已经不在 _SESSIONS 里的
字典写数据，后续请求就看不到了。
"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import app as app_module  # noqa: E402
import config  # noqa: E402


class SessionTtlTest(unittest.TestCase):
    def setUp(self):
        app_module._SESSIONS.clear()

    def tearDown(self):
        app_module._SESSIONS.clear()

    def test_access_refreshes_last_seen(self):
        rec = app_module._new_session()
        old = time.time() - 1000
        rec["_last_seen"] = old
        app_module._SESSIONS["s1"] = rec
        with mock.patch.object(app_module, "flask_session", {"sid": "s1"}):
            app_module._get_session()
        self.assertGreater(app_module._SESSIONS["s1"]["_last_seen"], old)

    def test_cleanup_uses_last_seen_not_created_at(self):
        """创建很久但刚刚用过 → 不该被回收。"""
        rec = app_module._new_session()
        rec["_created_at"] = time.time() - 10_000          # 很久以前创建
        rec["_last_seen"] = time.time()                      # 刚刚用过
        app_module._SESSIONS["s2"] = rec
        with mock.patch.object(app_module, "flask_session", {"sid": "other"}):
            app_module._cleanup_expired()
        self.assertIn("s2", app_module._SESSIONS)

    def test_cleanup_removes_truly_idle_session(self):
        rec = app_module._new_session()
        rec["_created_at"] = rec["_last_seen"] = time.time() - config.SESSION_TTL_SECONDS - 5
        app_module._SESSIONS["s3"] = rec
        with mock.patch.object(app_module, "flask_session", {"sid": "other"}):
            app_module._cleanup_expired()
        self.assertNotIn("s3", app_module._SESSIONS)

    def test_current_session_is_never_deleted(self):
        """即使它看起来已经过期，当前请求自己的会话也必须留着。"""
        rec = app_module._new_session()
        rec["_created_at"] = rec["_last_seen"] = time.time() - config.SESSION_TTL_SECONDS - 5
        app_module._SESSIONS["s4"] = rec
        with mock.patch.object(app_module, "flask_session", {"sid": "s4"}):
            app_module._cleanup_expired()
        self.assertIn("s4", app_module._SESSIONS)

    def test_old_sessions_without_last_seen_still_work(self):
        """老会话（只有 _created_at）不能因为缺字段就永不过期。"""
        rec = {"_created_at": time.time() - config.SESSION_TTL_SECONDS - 5, "data": {}}
        app_module._SESSIONS["s5"] = rec
        with mock.patch.object(app_module, "flask_session", {"sid": "other"}):
            app_module._cleanup_expired()
        self.assertNotIn("s5", app_module._SESSIONS)


if __name__ == "__main__":
    unittest.main()
