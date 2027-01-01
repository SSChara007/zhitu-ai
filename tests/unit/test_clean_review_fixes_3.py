# -*- coding: utf-8 -*-
"""干净验收评审（2027-01-02 第二轮）后的快修回归：
- base.html 的错误文案不再拼 innerHTML；
- 余额查询不跟随 30x（不把带 Authorization 的请求带到别处）；
- /api/analyze 的任何上传都先按大小预检再整块读入；
- 文档目录数字 / 占位文案 / demo 快照都是当前值。
"""
import http.server
import io
import json
import threading
import unittest
from pathlib import Path
from unittest import mock

import app as app_module

ROOT = Path(__file__).resolve().parents[2]


class ErrorTextEscapedTest(unittest.TestCase):
    def test_base_html_error_uses_text_content(self):
        src = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("errHead.textContent = '⚠️ 出错了';", src)
        self.assertIn("errLine.appendChild(document.createTextNode(" , src)
        self.assertNotIn("errLine.innerHTML = '<strong>⚠️ 出错了</strong> — '", src)


class BalanceNoRedirectTest(unittest.TestCase):
    def test_redirect_is_not_followed(self):
        from services import balance

        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/other")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with self.assertRaises(Exception):
                balance._get("http://127.0.0.1:%d/redirect" % port, "sk-secret", 2)
            self.assertEqual(hits, ["/redirect"], "30x 被跟随后，Key 会跟着 Authorization 发到别处")
        finally:
            srv.shutdown()
            srv.server_close()


class UploadSizePrecheckTest(unittest.TestCase):
    def test_any_action_rejects_too_large_upload_before_reading(self):
        import resume_parser

        client = app_module.app.test_client()
        with mock.patch.object(resume_parser, "MAX_UPLOAD_BYTES", 1000):
            r = client.post(
                "/api/analyze",
                data={"action": "match", "file": (io.BytesIO(b"x" * 2000), "jd.pdf")},
                content_type="multipart/form-data",
            )
        self.assertEqual(r.status_code, 400)
        self.assertIn("超过大小上限", (r.get_json() or {}).get("error", ""))


class DocsAndSnapshotConsistencyTest(unittest.TestCase):
    def test_architecture_directory_numbers_are_current(self):
        src = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        for needle in ("36 个 Jinja2 模板", "web/（11 个文件）", "services/（40 个文件）", "store/（6 个模块）"):
            self.assertIn(needle, src)
        self.assertNotIn("（23 个 Jinja2 模板）", src)

    def test_intel_placeholder_and_demo_snapshot_use_current_sources(self):
        placeholder = (ROOT / "templates" / "opc_intel.html").read_text(encoding="utf-8")
        self.assertNotIn("Glassdoor Blog", placeholder)
        snap = json.loads((ROOT / "demo" / "snapshot" / "intel_cache.json").read_text(encoding="utf-8"))
        names = [s["name"] for s in snap["source_stats"]]
        self.assertEqual(len(names), 4)
        self.assertEqual(snap["raw_count"], 34)
        self.assertEqual(len(snap["items"]), 6)
        for old in ("Glassdoor", "Coursera", "CareerSidekick"):
            self.assertFalse(any(old in n for n in names), old)


if __name__ == "__main__":
    unittest.main()
