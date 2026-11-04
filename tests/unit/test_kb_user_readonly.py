# -*- coding: utf-8 -*-
"""回归：用户端知识库只能是「查」，不能是「改」。

背景：knowledge_base 是 AI 判断依据本身，不是展示层。
用户端页面如果允许编辑，改掉的直接是产品行为，而且用户没有能力判断
某条规则该不该删。所以：
1. 页面只留检索预览：不出现文件路径、ID 字段、增删改按钮；
2. 接口层把写操作关掉（403），不能只靠界面不画按钮；
3. 读接口仍然可用，命中结果能拿到。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self._old_dev = os.environ.get("ZT_DEV")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_kbsep_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ.pop("ZT_DEV", None)   # 普通用户视角

    def tearDown(self):
        for key, old in (("ZT_DATA_DIR", self._old), ("ZT_DEV", self._old_dev)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class UserPageIsReadOnlyTest(_Base):
    def _html(self) -> str:
        import app as m

        return m.app.test_client().get("/kb").get_data(as_text=True)

    def test_no_editor_furniture(self):
        html = self._html()
        # 注意别用裸 ".json" 做断言：页面里的 r.json() 是 JS 的响应解析，不是文件路径。
        for junk in ("知识库管理", "knowledge_base/", "seed_resume_pitfalls",
                     "＋ 新增", "当前文件", "上移", "下移"):
            self.assertNotIn(junk, html, f"用户页不该出现 {junk}")

    def test_explains_what_it_answers(self):
        html = self._html()
        self.assertIn("它凭什么这么判断", html)
        self.assertIn("这一页回答", html)

    def test_has_a_search_box(self):
        html = self._html()
        self.assertIn("kbsepText", html)
        self.assertIn("/kb/api", html)

    def test_says_it_is_read_only(self):
        html = self._html()
        self.assertIn("只看不改", html)


class WriteActionsAreRefusedTest(_Base):
    def test_read_actions_work(self):
        import app as m

        c = m.app.test_client()
        for action, query in (("list", ""), ("search", "?text=负责")):
            r = c.get("/kb/api/pitfalls/%s%s" % (action, query))
            self.assertEqual(r.status_code, 200)
            self.assertTrue((r.get_json() or {}).get("ok"))

    def test_write_actions_are_403(self):
        import app as m

        c = m.app.test_client()
        for action in ("add", "update", "delete", "move"):
            r = c.post("/kb/api/pitfalls/%s" % action, data={"idx": "0", "title": "x"})
            self.assertEqual(r.status_code, 403, f"{action} 必须被拒绝")
            self.assertFalse((r.get_json() or {}).get("ok"))

    def test_writes_do_not_touch_the_file(self):
        """拒绝之后，库内容必须一字未变。"""
        from services import kb_admin
        import app as m

        before = kb_admin.read_library("pitfalls")
        m.app.test_client().post("/kb/api/pitfalls/delete", data={"idx": "0"})
        self.assertEqual(kb_admin.read_library("pitfalls"), before)


class DevConsoleStillEditsTest(_Base):
    def test_dev_kb_page_still_has_editor(self):
        """编辑能力没有丢：开发者端照样能改。"""
        import subprocess

        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "import app as m\n"
            "print(m.app.test_client().get('/__dev/kb').get_data(as_text=True))" % str(ROOT)
        )
        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_devkb_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertIn("知识库维护", proc.stdout)
        self.assertIn("新增", proc.stdout)


if __name__ == "__main__":
    unittest.main()
