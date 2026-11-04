# -*- coding: utf-8 -*-
"""回归：反馈链路的三处收口。

1. 总览首屏要让"有 N 条反馈等着分析"露出来（它不进工单，不露就看不见）；
2. 开演自检要有「反馈池」一项，空池子要提醒演示会没东西可点；
3. 用户侧要能看到判定理由——只给一个状态，提交人不知道自己的问题被怎么理解。
"""
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_dir = os.environ.get("ZT_DATA_DIR")
        self._old_dev = os.environ.get("ZT_DEV")
        self._old_demo = os.environ.get("ZT_DEMO")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_fb3_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        for key, old in (("ZT_DATA_DIR", self._old_dir), ("ZT_DEV", self._old_dev),
                         ("ZT_DEMO", self._old_demo)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _dev_page(page: str, seed: bool = False) -> str:
    """控制台页面只能在 --dev 下渲染，所以开子进程跑（同 test_dev_empty_states 的做法）。"""
    code = textwrap.dedent(
        """
        import os, sys
        sys.path.insert(0, %r)
        import app as m
        if %r:
            from store import feedback
            feedback.create("bug", "上传卡住", "一直转圈")
        sys.stdout.write(m.app.test_client().get(%r).get_data(as_text=True))
        """
        % (str(ROOT), seed, page)
    )
    env = dict(os.environ)
    env.update({"ZT_DEV": "1", "PYTHONIOENCODING": "utf-8",
                "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_devpage_")})
    env["USERPROFILE"] = env["ZT_DATA_DIR"]
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=180)
    assert proc.returncode == 0, proc.stderr[-600:]
    return proc.stdout


class OverviewShowsPendingTest(_Base):
    def test_pending_feedback_is_visible_on_first_screen(self):
        html = _dev_page("/__dev", seed=True)
        self.assertIn("条用户反馈等着分析", html)

    def test_no_noise_when_pool_is_empty(self):
        html = _dev_page("/__dev", seed=False)
        self.assertNotIn("条用户反馈等着分析", html)


class DemoCheckFeedbackTest(_Base):
    def test_item_exists_and_warns_on_empty_pool(self):
        from services import demo_check

        result = demo_check.run_all(verify_key=False)
        item = [i for i in result["items"] if i["key"] == "feedback"][0]
        self.assertEqual(item["level"], "warn")
        self.assertTrue(item["hint"], "空池子必须给出怎么准备")

    def test_ok_when_samples_exist(self):
        from services import demo_check
        from store import feedback

        feedback.create("bug", "上传卡住", "一直转圈")
        item = [i for i in demo_check.run_all(verify_key=False)["items"]
                if i["key"] == "feedback"][0]
        self.assertEqual(item["level"], "ok")
        self.assertIn("待分析", item["detail"])


class SubmitterSeesVerdictTest(_Base):
    def test_reason_is_shown_after_analysis(self):
        import app as m
        from store import feedback

        c = m.app.test_client()
        c.post("/feedback/submit", data={"kind": "bug", "title": "上传卡住", "detail": "一直转圈"})
        row = feedback.list_items()[0]
        feedback.mark_analyzed(row["id"], "阻塞", "主流程卡死，用户无法继续")
        html = c.get("/feedback").get_data(as_text=True)
        self.assertIn("已判定为「阻塞」", html)
        self.assertIn("主流程卡死，用户无法继续", html)

    def test_no_verdict_line_before_analysis(self):
        import app as m

        c = m.app.test_client()
        c.post("/feedback/submit", data={"kind": "bug", "title": "上传卡住", "detail": "一直转圈"})
        html = c.get("/feedback").get_data(as_text=True)
        self.assertNotIn("已判定为「", html)


class SourcePageTest(_Base):
    """自测时发现的真 bug：来源页被记成反馈页自己。"""

    def test_footer_link_carries_current_path(self):
        import app as m

        html = m.app.test_client().get("/resume").get_data(as_text=True)
        self.assertIn("/feedback?from=/resume", html)

    def test_hidden_field_records_the_page(self):
        import app as m
        from store import feedback

        c = m.app.test_client()
        c.post("/feedback/submit", data={
            "kind": "bug", "title": "来自报告页的问题", "detail": "点下一步没反应",
            "page": "http://127.0.0.1:5000/interview",
        })
        self.assertEqual(feedback.list_items()[0]["page"], "http://127.0.0.1:5000/interview")


class PrecheckWordingTest(_Base):
    """池子里有记录、只是都处理完了，不能说成「池子是空的」。"""

    def test_processed_pool_is_not_called_empty(self):
        from services import demo_check
        from store import feedback

        row = feedback.create("bug", "老问题", "早就处理完了")
        feedback.mark_analyzed(row["id"], "一般", "不影响")
        item = [x for x in demo_check.run_all(verify_key=False)["items"] if x["key"] == "feedback"][0]
        self.assertEqual(item["level"], "ok")
        self.assertIn("都处理完了", item["detail"])
        self.assertNotIn("池子是空的", item["detail"])


class NoMarkdownStarsTest(_Base):
    def test_page_copy_has_no_literal_double_asterisk(self):
        """HTML 不渲染 Markdown：页面文案里不能出现 **粗体** 的星号。"""
        import app as m

        html = m.app.test_client().get("/feedback").get_data(as_text=True)
        self.assertNotIn("**", html)


if __name__ == "__main__":
    unittest.main()
