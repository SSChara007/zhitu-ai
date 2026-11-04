# -*- coding: utf-8 -*-
"""补上剩下三处零覆盖的写操作，以及「问卷生成简历 → 去诊断」这条整链路。"""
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
        self.tmp = tempfile.mkdtemp(prefix="zhitu_cold_")
        os.environ["ZT_DATA_DIR"] = self.tmp
        os.environ["ZT_DEV"] = "1"      # 备份只在开发者模式产生

    def tearDown(self):
        for key, old in (("ZT_DATA_DIR", self._old), ("ZT_DEV", self._old_dev)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class QualityClearTest(_Base):
    """清空出题/评估记录：清了就没了，必须先确认它真的清干净。"""

    def test_clear_empties_the_ledger(self):
        import config
        from services import qaudit

        # qaudit.enabled() 看的是 config.DEV_MODE；环境变量在模块导入后才改没有用。
        with mock.patch.object(config, "DEV_MODE", True):
            self._record_and_clear(qaudit)

    def _record_and_clear(self, qaudit):
        qaudit.record_questions({"skeletons": ["b1"], "rejected": [], "fallback": False,
                                 "elapsed_ms": 100, "call_failed": False})
        self.assertGreaterEqual(len(qaudit.load("questions")), 1)

        import app as m

        body = m.app.test_client().post("/__dev/quality/clear", follow_redirects=True).get_data(as_text=True)
        self.assertIn("已清空出题/评估质量账本", body)
        self.assertEqual(qaudit.load("questions"), [])
        self.assertEqual(qaudit.aggregate().get("recent_runs") or 0, 0)


class KbRestoreTest(_Base):
    def test_unknown_lib_is_refused(self):
        from services import kb_admin

        ok, message = kb_admin.restore("不存在的库", "x.json")
        self.assertFalse(ok)
        self.assertIn("未知库", message)

    def test_path_traversal_is_refused(self):
        from services import kb_admin

        ok, message = kb_admin.restore("pitfalls", "../../config.json")
        self.assertFalse(ok)
        self.assertIn("不合法", message)

    def test_backup_then_restore_roundtrip(self):
        """备份 → 改坏 → 恢复：恢复后内容必须回到备份那一版。"""
        from services import kb_admin

        import config

        lib = "pitfalls"
        # backup() 只在开发者模式产出；同样要 patch config 而不是靠环境变量。
        with mock.patch.object(config, "DEV_MODE", True):
            before = kb_admin.read_library(lib)
            name = kb_admin.backup(lib)
        self.assertTrue(name, "开发者模式下应该能生成备份")

        # 删掉第一条，制造一份"改坏了"的库
        items = list(before.get("pitfalls") or [])
        self.assertTrue(items, "题库应有内容，否则这条测试没意义")
        broken = dict(before)
        broken["pitfalls"] = items[1:]
        ok, problems = kb_admin.save_library(lib, broken)
        self.assertTrue(ok, problems)
        self.assertNotEqual(kb_admin.read_library(lib).get("pitfalls"), items)

        ok2, message = kb_admin.restore(lib, os.path.basename(name))
        self.assertTrue(ok2, message)
        self.assertEqual(kb_admin.read_library(lib).get("pitfalls"), items,
                         "恢复后应与备份那一刻一致")


class KbRestoreRouteTest(unittest.TestCase):
    """知识库「恢复」按钮本身：路由要不要把结果说清楚。

    service 的合并/校验单独测过了；这里测的是「点下去 → 有反馈 → 库真的变了」。
    路由只在 --dev 注册，所以开子进程。
    """

    SCRIPT = r"""
import json, os, sys
sys.path.insert(0, %(root)r)
import config
config.DEV_MODE = True
import app as m
from services import kb_admin

lib = "pitfalls"
before = kb_admin.read_library(lib)["pitfalls"]
name = kb_admin.backup(lib)
kb_admin.save_library(lib, dict(kb_admin.read_library(lib), pitfalls=before[1:]))
c = m.app.test_client()

bad = c.post("/__dev/kb/restore", data={"lib": lib, "name": "../../config.json"},
             follow_redirects=True).get_data(as_text=True)
good = c.post("/__dev/kb/restore", data={"lib": lib, "name": os.path.basename(name)},
              follow_redirects=True).get_data(as_text=True)
print(json.dumps({
    "bad_refused": ("不合法" in bad or "拒绝" in bad),
    "good_ok": "恢复" in good,
    "restored": kb_admin.read_library(lib)["pitfalls"] == before,
}, ensure_ascii=False))
"""

    def test_route_reports_and_restores(self):
        import json
        import subprocess

        env = dict(os.environ)
        env.update({"ZT_DEV": "1", "PYTHONIOENCODING": "utf-8",
                    "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_kbroute_")})
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run([sys.executable, "-c", self.SCRIPT % {"root": str(ROOT)}],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
        got = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(got["bad_refused"], "越界的备份名必须被拒绝并说明")
        self.assertTrue(got["good_ok"], "正常恢复要给出提示")
        self.assertTrue(got["restored"], "点了恢复，库内容要真的退回去")


class IntelRefreshTest(_Base):
    def test_refresh_uses_snapshot_in_demo_mode(self):
        """演示模式不该联网：把抓取函数换成炸弹，刷新仍要正常返回。"""
        import config
        from services import intel

        with mock.patch.object(config, "DEMO_MODE", True), \
             mock.patch.object(intel, "fetch_all",
                               side_effect=AssertionError("演示模式不该联网")):
            import app as m

            r = m.app.test_client().post("/__dev/intel/refresh", follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def test_refresh_failure_is_reported(self):
        from services import intel

        with mock.patch.object(intel, "refresh", side_effect=RuntimeError("断网")):
            import app as m

            body = m.app.test_client().post("/__dev/intel/refresh",
                                            follow_redirects=True).get_data(as_text=True)
        self.assertIn("抓取失败", body)


class BuildFlowTest(_Base):
    """问卷生成简历 → 结果页 → 去诊断：这条用户路径之前没有任何测试走过。"""

    ANSWERS = {
        "basic": "张三，男，某大学计算机专业 2026 届",
        "education": "某大学 计算机科学与技术 本科 2022-2026",
        "experience": "某公司后端实习 3 个月，做过商品检索接口",
        "skills": "Python / Flask / MySQL",
        "awards": "",
        "summary": "主动性强，喜欢把东西做完",
    }

    def test_empty_form_is_refused(self):
        import app as m

        body = m.app.test_client().post("/resume/build/submit", data={},
                                       follow_redirects=True).get_data(as_text=True)
        self.assertIn("请至少填写一个板块", body)

    def test_build_puts_text_on_result_page(self):
        import app as m

        fake = "张三\n教育背景\n某大学 计算机科学与技术 本科\n实习经历\n某公司后端实习"
        with mock.patch("services.build_resume.build_resume", return_value=fake):
            body = m.app.test_client().post("/resume/build/submit", data=self.ANSWERS,
                                            follow_redirects=True).get_data(as_text=True)
        self.assertIn("教育背景", body, "生成的简历要显示在结果页")

    def test_generated_resume_can_go_to_diagnosis(self):
        """生成完必须能接着诊断，否则这条路等于断在半截。"""
        import app as m

        fake = "张三 某大学 计算机 本科；实习：某公司后端；技能：Python / Flask / MySQL"
        with mock.patch("services.build_resume.build_resume", return_value=fake):
            c = m.app.test_client()
            c.post("/resume/build/submit", data=self.ANSWERS, follow_redirects=True)
            body = c.post("/resume/process",
                          data={"resume_text": fake, "jd": "后端开发实习生"},
                          follow_redirects=True).get_data(as_text=True)
        self.assertNotIn("请先上传简历", body, "生成过简历就不该被要求重新上传")


if __name__ == "__main__":
    unittest.main()
