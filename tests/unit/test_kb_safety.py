# -*- coding: utf-8 -*-
"""知识库维护安全网：整库校验 + 自动备份 + 回滚 + 开发者端路由。

隔离方式与 test_kb.py 一致：把 config.resource_path 指到临时目录；
备份目录则通过 ZT_DATA_DIR 指到临时目录，绝不碰用户真实的 knowledge_base
或 %USERPROFILE%\\.zhitu_ai\\kb_backups。

备份是开发者模式功能（普通用户保存不产生额外目录），所以用例里显式
patch config.DEV_MODE=True；另有一条用例验证关闭时不写备份。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import config  # noqa: E402
from services import kb_admin  # noqa: E402


class KbSafetyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kb_safety_")
        self._orig_resource_path = config.resource_path
        config.resource_path = lambda rel: os.path.join(self.tmp, rel)

        self.data_dir = os.path.join(self.tmp, "data")
        self._env = mock.patch.dict(
            os.environ, {"ZT_DATA_DIR": self.data_dir}, clear=False
        )
        self._env.start()
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()

        os.makedirs(os.path.join(self.tmp, "knowledge_base"), exist_ok=True)
        self._seed()

    def tearDown(self):
        self._dev.stop()
        self._env.stop()
        config.resource_path = self._orig_resource_path
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 临时仓库 ----------

    def _lib_path(self, lib):
        return os.path.join(
            self.tmp, "knowledge_base", kb_admin.LIBS[lib]["filename"]
        )

    def _write(self, lib, data):
        with open(self._lib_path(lib), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _raw(self, lib):
        with open(self._lib_path(lib), "rb") as f:
            return f.read()

    def _seed(self):
        self._write(
            "pitfalls",
            {
                "version": "1.0",
                "description": "test",
                "pitfalls": [
                    {
                        "id": "p1",
                        "title": "缺少量化",
                        "keywords": ["负责"],
                        "advice": "补数字",
                    }
                ],
            },
        )
        self._write(
            "jd",
            {
                "version": "1.0",
                "description": "test",
                "categories": [
                    {
                        "id": "c1",
                        "label": "后端开发",
                        "keywords_hint": ["python"],
                        "keywords": ["Python"],
                    }
                ],
            },
        )
        self._write(
            "questions",
            {
                "version": "1.0",
                "description": "test",
                "questions": [
                    {
                        "id": "q1",
                        "category": "行为面",
                        "tags": ["项目"],
                        "q": "讲一个你主导的项目",
                        "focus": "STAR",
                    }
                ],
            },
        )

    def _backup_dir(self, lib="pitfalls"):
        return os.path.join(self.data_dir, "kb_backups", lib)


class TestValidateLibrary(KbSafetyCase):
    def test_list_key_not_list(self):
        self._write("pitfalls", {"version": "1.0", "pitfalls": "not-a-list"})
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertTrue(any("必须是列表" in e for e in errors), errors)

    def test_item_not_dict(self):
        self._write("pitfalls", {"version": "1.0", "pitfalls": ["oops"]})
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertTrue(any("第 1 条" in e and "对象" in e for e in errors), errors)

    def test_missing_required_field(self):
        self._write(
            "pitfalls",
            {"version": "1.0", "pitfalls": [{"id": "p1", "keywords": ["x"]}]},
        )
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertTrue(any("缺少必填字段 title" in e for e in errors), errors)

    def test_wrong_type_number_for_string(self):
        self._write(
            "pitfalls",
            {
                "version": "1.0",
                "pitfalls": [
                    {"id": "p1", "title": 123, "keywords": ["x"]}
                ],
            },
        )
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertTrue(
            any("字段 title 应为字符串" in e and "数字" in e for e in errors), errors
        )

    def test_list_field_contains_dict(self):
        self._write(
            "pitfalls",
            {
                "version": "1.0",
                "pitfalls": [
                    {"id": "p1", "title": "x", "keywords": ["ok", {"bad": 1}]}
                ],
            },
        )
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertTrue(any("字符串列表" in e and "第 2 项" in e for e in errors), errors)

    def test_top_level_not_dict(self):
        self._write("pitfalls", [{"id": "p1"}])
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertTrue(any("顶层" in e for e in errors), errors)

    def test_error_list_is_capped_at_twenty(self):
        self._write(
            "pitfalls",
            {"version": "1.0", "pitfalls": ["bad"] * 30},
        )
        ok, errors = kb_admin.validate_library("pitfalls")
        self.assertFalse(ok)
        self.assertEqual(len(errors), 20)


class TestSaveSafety(KbSafetyCase):
    def test_invalid_whole_library_blocks_write_and_backup(self):
        # 现有文件里已经有一条坏数据；新增一条合法条目也不能把整份文件写回去。
        self._write(
            "pitfalls",
            {
                "version": "1.0",
                "pitfalls": [
                    {"id": "broken", "title": 123, "keywords": ["x"]}
                ],
            },
        )
        before = self._raw("pitfalls")
        ok, errors = kb_admin.add_item(
            "pitfalls", {"id": "new1", "title": "新条目", "keywords": ["k"]}
        )
        self.assertFalse(ok)
        self.assertIsInstance(errors, list)
        self.assertTrue(any("title" in e for e in errors), errors)
        self.assertEqual(self._raw("pitfalls"), before, "校验失败时一个字节都不能写")
        self.assertFalse(os.path.exists(self._backup_dir()), "校验失败不应产生备份")

    def test_successful_save_creates_backup(self):
        ok, message = kb_admin.add_item(
            "pitfalls", {"id": "new1", "title": "新条目", "keywords": ["k"]}
        )
        self.assertTrue(ok, message)
        backups = kb_admin.list_backups("pitfalls")
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0]["name"].endswith(".json"))
        self.assertGreater(backups[0]["size"], 0)
        self.assertTrue(backups[0]["mtime"])

    def test_twelve_saves_keep_ten_backups(self):
        for index in range(12):
            ok, message = kb_admin.add_item(
                "pitfalls",
                {
                    "id": f"p{index}x",
                    "title": f"条目 {index}",
                    "keywords": ["k"],
                },
            )
            self.assertTrue(ok, message)
        backups = kb_admin.list_backups("pitfalls")
        self.assertEqual(len(backups), kb_admin.BACKUP_KEEP)
        self.assertEqual(len(backups), 10)

    def test_dev_off_writes_no_backup(self):
        with mock.patch.object(config, "DEV_MODE", False):
            ok, message = kb_admin.add_item(
                "pitfalls", {"id": "new1", "title": "新条目", "keywords": ["k"]}
            )
        self.assertTrue(ok, message)
        self.assertFalse(os.path.exists(self._backup_dir()))


class TestRestore(KbSafetyCase):
    def _one_backup(self):
        ok, message = kb_admin.add_item(
            "pitfalls", {"id": "new1", "title": "新条目", "keywords": ["k"]}
        )
        self.assertTrue(ok, message)
        backups = kb_admin.list_backups("pitfalls")
        self.assertTrue(backups)
        return backups[0]["name"]

    def test_restore_content_matches_backup(self):
        name = self._one_backup()
        backup_path = os.path.join(self._backup_dir(), name)
        with open(backup_path, "r", encoding="utf-8") as f:
            expected = json.load(f)

        # 再改一次，确保恢复确实覆盖了「当前」内容。
        kb_admin.add_item(
            "pitfalls", {"id": "new2", "title": "第二条", "keywords": ["k2"]}
        )
        ok, message = kb_admin.restore("pitfalls", name)
        self.assertTrue(ok, message)
        with open(self._lib_path("pitfalls"), "r", encoding="utf-8") as f:
            restored = json.load(f)
        self.assertEqual(restored, expected)

    def test_restore_rejects_invalid_backup(self):
        self._one_backup()
        before = self._raw("pitfalls")
        bad_path = os.path.join(self._backup_dir(), "bad.json")
        with open(bad_path, "w", encoding="utf-8") as f:
            json.dump({"version": "1.0", "pitfalls": [{"id": "x"}]}, f)

        ok, message = kb_admin.restore("pitfalls", "bad.json")
        self.assertFalse(ok)
        self.assertIn("校验失败", message)
        self.assertEqual(self._raw("pitfalls"), before)

        with open(bad_path, "w", encoding="utf-8") as f:
            f.write("{not-json")
        ok, message = kb_admin.restore("pitfalls", "bad.json")
        self.assertFalse(ok)
        self.assertIn("无法解析", message)
        self.assertEqual(self._raw("pitfalls"), before)

    def test_restore_rejects_traversal_names(self):
        self._one_backup()
        for name in (
            "../config.json",
            "..\\config.json",
            "sub/evil.json",
            "C:\\evil.json",
            "",
            ".",
            "not-json.txt",
        ):
            ok, message = kb_admin.restore("pitfalls", name)
            self.assertFalse(ok, name)
            self.assertIn("不合法", message, name)

    def test_restore_missing_backup_is_readable(self):
        ok, message = kb_admin.restore("pitfalls", "20260101-000000.json")
        self.assertFalse(ok)
        self.assertIn("备份不存在", message)


def _run_app(code: str, *, dev: bool, data_dir: str):
    env = os.environ.copy()
    env.pop("ZT_DEV", None)
    env["ZT_DEV"] = "1" if dev else "0"
    env["ZT_HEADLESS"] = "1"
    # 单测禁止真实外网：显式关掉开发者端启动时的情报抓取。
    env["ZT_INTEL_AUTOFETCH"] = "0"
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


class KbDevRoutes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._tmp.cleanup()

    def test_dev_off_kb_is_404(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "print(c.get('/__dev/kb').status_code)\n"
            "print(c.post('/__dev/kb/validate').status_code)\n"
        )
        out = _run_app(code, dev=False, data_dir=self._tmp.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["404", "404"])

    def test_dev_on_kb_page_renders(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "page = c.get('/__dev/kb')\n"
            "html = page.get_data(as_text=True)\n"
            "print(page.status_code)\n"
            "print('知识库维护' in html)\n"
            "print('/kb' in html)\n"
            "print(c.post('/__dev/kb/validate').status_code)\n"
        )
        out = _run_app(code, dev=True, data_dir=self._tmp.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["200", "True", "True", "302"])


if __name__ == "__main__":
    unittest.main()
