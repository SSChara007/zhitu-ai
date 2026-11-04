# -*- coding: utf-8 -*-
"""回归：知识库要能回到出厂状态。

打包版里用户副本（%USERPROFILE% 下的 .zhitu_ai/knowledge_base/）优先于 exe 内置文件；
那份一旦坏了，备份又只在开发者模式存在，就再没有任何界面能还原。
reset_to_default 是唯一的出口，所以三条行为都要锁住：
1. 打包环境：删掉本机副本，读取回落到内置文件；
2. 本机副本本来就不存在：如实说"无需恢复"，不假装做了什么；
3. 源码运行：没有内置副本可退，给出指引而不是假成功。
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
        self.tmp = tempfile.mkdtemp(prefix="zhitu_kbreset_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ["ZT_DEV"] = "1"

    def tearDown(self):
        for key, old in (("ZT_DATA_DIR", self._old), ("ZT_DEV", self._old_dev)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class ResetToDefaultTest(_Base):
    def test_source_mode_says_where_default_lives(self):
        """源码运行没有内置副本：不许假装删掉了什么。"""
        import config
        from services import kb_admin

        with mock.patch.object(config, "is_frozen", return_value=False):
            ok, message = kb_admin.reset_to_default("pitfalls")
        self.assertFalse(ok)
        self.assertIn("git", message, "要给出真实可行的还原办法")

    def test_frozen_mode_removes_the_user_copy(self):
        import config
        from services import kb_admin

        user_dir = os.path.join(self.tmp, "knowledge_base")
        os.makedirs(user_dir, exist_ok=True)
        copy = os.path.join(user_dir, "seed_resume_pitfalls.json")
        with open(copy, "w", encoding="utf-8") as f:
            json.dump({"version": "1.0", "pitfalls": []}, f)

        with mock.patch.object(config, "is_frozen", return_value=True), \
             mock.patch.object(config, "knowledge_base_write_path", return_value=copy):
            ok, message = kb_admin.reset_to_default("pitfalls")

        self.assertTrue(ok, message)
        self.assertIn("已恢复", message)
        self.assertFalse(os.path.exists(copy), "本机副本必须真的被删掉")

    def test_frozen_mode_without_copy_says_nothing_to_do(self):
        import config
        from services import kb_admin

        missing = os.path.join(self.tmp, "knowledge_base", "不存在.json")
        with mock.patch.object(config, "is_frozen", return_value=True), \
             mock.patch.object(config, "knowledge_base_write_path", return_value=missing):
            ok, message = kb_admin.reset_to_default("pitfalls")
        self.assertTrue(ok)
        self.assertIn("无需恢复", message)

    def test_unknown_lib_is_refused(self):
        from services import kb_admin

        ok, message = kb_admin.reset_to_default("不存在的库")
        self.assertFalse(ok)


class ResetRouteTest(unittest.TestCase):
    """路由层：点一下要有可读结果，而不是静默什么都没发生。"""

    SCRIPT = r"""
import json, sys
sys.path.insert(0, %(root)r)
import config
config.DEV_MODE = True
import app as m
from services import kb_admin

before = kb_admin.read_library("pitfalls")["pitfalls"]
body = m.app.test_client().post("/__dev/kb/reset", follow_redirects=True).get_data(as_text=True)
after = kb_admin.read_library("pitfalls")["pitfalls"]
print(json.dumps({
    "responded": ("恢复" in body or "内置版本" in body),
    "content_kept": after == before,   # 源码模式下不该动内容
}, ensure_ascii=False))
"""

    def test_route_reports_a_result(self):
        import subprocess

        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_kbreset_route_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", self.SCRIPT % {"root": str(ROOT)}],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(got["responded"], "按钮点下去要有可读结果")
        self.assertTrue(got["content_kept"], "源码模式下不能把仓库里的库删了")


class StaleLinkTest(_Base):
    """用户端 /kb 改成只读之后，开发者端不能还挂着「去 /kb 编辑」。"""

    def test_dev_kb_page_no_longer_points_to_kb_for_editing(self):
        import subprocess

        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "import app as m\n"
            "print(m.app.test_client().get('/__dev/kb').get_data(as_text=True))" % str(ROOT)
        )
        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_kblink_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        html = proc.stdout
        self.assertNotIn("去 /kb 编辑内容", html)
        self.assertNotIn("去编辑（/kb）", html)
        self.assertIn("预编辑知识库", html)


if __name__ == "__main__":
    unittest.main()
