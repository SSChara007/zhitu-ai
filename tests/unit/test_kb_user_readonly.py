# -*- coding: utf-8 -*-
"""回归：用户端知识库可以改，也必须能退回去。

（这个文件的前身断言的是"用户端只读"。作者决定让用户也能编辑——条目本身是
AI 的判断依据，用户有权修正；风险用「恢复默认」兜底，而不是靠不给改。）

现在锁住的是：
1. 用户端能新增（接口不挡）；
2. 用户端不出现开发者话术（文件路径、kb.py、JSON 文件名）；
3. 用户端有「恢复默认」按钮，点下去有可读结果（不是点了没反应）；
4. 开发者端也有「恢复默认」。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self._old_dev = os.environ.get("ZT_DEV")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_kbuser_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ.pop("ZT_DEV", None)

    def tearDown(self):
        for key, old in (("ZT_DATA_DIR", self._old), ("ZT_DEV", self._old_dev)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class UserCanEditTest(_Base):
    def test_write_api_is_open(self):
        import app as m
        import config

        # 这条测试会**真的写**知识库。源码模式下的写路径是仓库里的
        # knowledge_base/，不隔离的话每跑一次测试就往种子库里多塞一条
        # 「测试硬伤条目」——历史上已经这样攒了 34 条，混进了正式数据。
        # 所以指到临时副本上，再断言真的多了一条。
        copy = os.path.join(self.tmp, "seed_resume_pitfalls.json")
        with open(os.path.join(ROOT, "knowledge_base", "seed_resume_pitfalls.json"),
                  "rb") as src, open(copy, "wb") as dst:
            dst.write(src.read())

        c = m.app.test_client()
        # 页面 JS 用 JSON 发请求（_kb_handle 读 request.get_json）
        with mock.patch.object(config, "knowledge_base_write_path", return_value=copy), \
             mock.patch.object(config, "knowledge_base_read_path", return_value=copy):
            r = c.post("/kb/api/pitfalls/add", json={
                "title": "测试硬伤条目", "keywords": "测试", "advice": "改掉",
            })
        self.assertEqual(r.status_code, 200)
        self.assertTrue((r.get_json() or {}).get("ok"), "用户端应该能新增")
        with open(copy, encoding="utf-8") as f:
            data = json.load(f)
        self.assertTrue(
            any(i.get("title") == "测试硬伤条目" for i in data.get("pitfalls", [])),
            "写必须真的落到盘上")

    def test_no_developer_jargon(self):
        import app as m

        html = m.app.test_client().get("/kb").get_data(as_text=True)
        for junk in ("knowledge_base/", "kb.py", "seed_resume_pitfalls", "当前文件"):
            self.assertNotIn(junk, html, f"用户页不该出现 {junk}")


class ResetButtonTest(_Base):
    def test_user_page_has_reset_button(self):
        import app as m

        html = m.app.test_client().get("/kb").get_data(as_text=True)
        self.assertIn("恢复默认", html)
        self.assertIn("/kb/reset", html)

    def test_user_page_shows_a_result_after_reset(self):
        """点了要有回执——这一页以前没有 flash 区，动作成功也像没反应。"""
        import app as m

        body = m.app.test_client().post("/kb/reset", follow_redirects=True).get_data(as_text=True)
        self.assertIn('style="margin:0 0 var(--space-3)"', body, "必须有提示区")
        self.assertIn("开发版运行", body, "源码运行时要说清为什么没恢复")

    def test_reset_restores_in_packaged_mode(self):
        """打包环境：删掉本机副本，内容回到内置版本。"""
        import app
        import config
        from services import kb_admin

        user_dir = os.path.join(self.tmp, "knowledge_base")
        os.makedirs(user_dir, exist_ok=True)
        copy = os.path.join(user_dir, "seed_resume_pitfalls.json")
        with open(copy, "w", encoding="utf-8") as f:
            f.write('{"version": "1.0", "pitfalls": []}')

        def fake_read(name):
            return copy if os.path.exists(copy) else str(ROOT / "knowledge_base" / name)

        with mock.patch.object(config, "is_frozen", return_value=True), \
             mock.patch.object(config, "knowledge_base_write_path", return_value=copy), \
             mock.patch.object(config, "knowledge_base_read_path", side_effect=fake_read):
            body = app.app.test_client().post(
                "/kb/reset", follow_redirects=True).get_data(as_text=True)

        self.assertFalse(os.path.exists(copy), "本机副本应被删掉")
        self.assertIn("已恢复", body)
        with mock.patch.object(config, "knowledge_base_read_path", side_effect=fake_read):
            self.assertGreater(
                len(kb_admin.read_library("pitfalls").get("pitfalls") or []), 0,
                "恢复后应读回内置内容")


class DevSideAlsoHasResetTest(_Base):
    def test_dev_kb_page_has_reset(self):
        import subprocess

        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "import app as m\n"
            "print(m.app.test_client().get('/__dev/kb').get_data(as_text=True))" % str(ROOT)
        )
        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_devkb2_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertIn("恢复默认", proc.stdout)


if __name__ == "__main__":
    unittest.main()
