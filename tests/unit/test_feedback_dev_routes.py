# -*- coding: utf-8 -*-
"""补上两处「会落盘但零覆盖」的写操作。

1. 反馈收件箱的三个开发者路由（状态流转 / 分析 / 列表）；
2. 面试历史的保存与删除。

共同点：它们都改本机文件，出错时不会崩，只会静默写错或静默不写——
正是最需要自动化盯着的一类。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


class HistoryWriteTest(unittest.TestCase):
    """面试历史：保存 / 删除。不需要 --dev，直接在进程内测。"""

    def setUp(self):
        self._old = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_hist_")
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old

    def _client_with_report(self):
        import app as m

        data = {
            "report": {"overall_score": 70, "summary": "还行", "per_question": []},
            "questions": [{"id": "q1", "q": "自我介绍"}],
            "answers": [{"qid": "q1", "text": "我是张三", "answer": "我是张三"}],
            "resume_plain": "张三",
        }
        sid = "hist-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        return c

    def test_save_without_checkbox_writes_nothing(self):
        """没勾选「保存到本机」就不许写盘——这是隐私承诺，不是可选项。"""
        c = self._client_with_report()
        c.post("/interview/history/save", data={}, follow_redirects=True)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "history.json")))

    def test_save_without_report_is_refused(self):
        import app as m

        sid = "hist-empty-" + str(int(time.time() * 1000000))
        m._SESSIONS[sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": {}}
        c = m.app.test_client()
        with c.session_transaction() as s:
            s["sid"] = sid
        r = c.post("/interview/history/save", data={"enabled": "1"}, follow_redirects=True)
        self.assertIn("没有可保存的评估报告", r.get_data(as_text=True))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "history.json")))

    def test_save_then_delete(self):
        import json

        c = self._client_with_report()
        r = c.post("/interview/history/save", data={"enabled": "1"}, follow_redirects=True)
        self.assertIn("已保存到本机", r.get_data(as_text=True))

        path = os.path.join(self.tmp, "history.json")
        self.assertTrue(os.path.exists(path), "勾选了就必须真的写盘")
        with open(path, encoding="utf-8") as f:
            records = json.load(f)
        records = records if isinstance(records, list) else records.get("records", [])
        self.assertEqual(len(records), 1)

        # 字段白名单：只留复盘需要的，不夹带额外内容
        self.assertEqual(
            set(records[0]),
            {"id", "created_at", "questions", "answers", "report", "job_title"},
        )

        rid = records[0]["id"]
        c.post("/interview/history/delete", data={"id": rid}, follow_redirects=True)
        page = c.get("/interview/history").get_data(as_text=True)
        self.assertIn("还没有复盘记录", page)

    def test_delete_all(self):
        c = self._client_with_report()
        c.post("/interview/history/save", data={"enabled": "1"}, follow_redirects=True)
        c.post("/interview/history/delete", data={}, follow_redirects=True)
        self.assertIn("还没有复盘记录", c.get("/interview/history").get_data(as_text=True))


class FeedbackDevRoutesTest(unittest.TestCase):
    """反馈的三个开发者路由：只在 --dev 注册，所以开子进程跑。"""

    SCRIPT = r'''
import json, sys, time
sys.path.insert(0, %(root)r)
import app as m
from store import feedback

rows = {}
# 1) 造两条待分析记录
bug = feedback.create("bug", "上传卡住", "点了解析并诊断一直转圈")
idea = feedback.create("idea", "想导出成一张图", "报告太长，想发给同学看")

# 2) 列表页能打开且带出两条
c = m.app.test_client()
html = c.get("/__dev/feedback").get_data(as_text=True)
rows["list_ok"] = "/__dev/feedback" and ("上传卡住" in html and "想导出成一张图" in html)
rows["pending_badge"] = "待分析" in html

# 3) 状态流转
c.post("/__dev/feedback/%%s/status" %% bug["id"], data={"status": "已确认"})
rows["status_saved"] = feedback.get(bug["id"])["status"] == "已确认"
c.post("/__dev/feedback/%%s/status" %% bug["id"], data={"status": "瞎写"})
rows["status_rejects_bad"] = feedback.get(bug["id"])["status"] == "已确认"

# 4) 分析：把模型换成假的，验证「分类写回 + 建议结论写回 + 报告落盘」
import llm
def fake_chat(system, user, **kw):
    if "缺陷分诊" in system:
        return json.dumps({"items": [{"id": bug["id"], "severity": "阻塞", "reason": "主流程卡死"}]})
    return json.dumps({"summary": "值得做", "items": [{"id": idea["id"], "verdict": "做",
                        "why": "纯前端，成本低", "effort": "3 小时", "score_gain": "场景适配 +1"}]})
llm.chat = fake_chat

resp = c.post("/__dev/feedback/analyze", follow_redirects=True).get_data(as_text=True)
rows["analyze_flash"] = "已分析 1 条 bug" in resp
bug2 = feedback.get(bug["id"]); idea2 = feedback.get(idea["id"])
rows["bug_severity"] = bug2["severity"]
rows["bug_reason"] = bug2["reason"]
rows["idea_verdict"] = idea2["verdict"]
rows["idea_effort"] = idea2["effort"]
rows["idea_reviewed"] = bool(idea2["reviewed_at"])
import os
from store import paths
rep = [n for n in os.listdir(paths.reports_dir()) if n.startswith("suggestions_")]
rows["report_written"] = bool(rep)
rows["pending_after"] = len(feedback.pending_analysis())
print(json.dumps(rows, ensure_ascii=False))
'''

    def test_dev_routes(self):
        import json
        import subprocess

        env = dict(os.environ)
        env.update({
            "ZT_DEV": "1", "ZT_DEMO": "1", "PYTHONIOENCODING": "utf-8",
            "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_fbdev_"),
        })
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run(
            [sys.executable, "-c", self.SCRIPT % {"root": str(ROOT)}],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        got = json.loads(proc.stdout.strip().splitlines()[-1])

        self.assertTrue(got["list_ok"], "列表页要能带出记录")
        self.assertTrue(got["status_saved"], "状态要真的写回")
        self.assertTrue(got["status_rejects_bad"], "非法状态不能被写进去")
        self.assertTrue(got["analyze_flash"], "分析完要有结果提示")
        self.assertEqual(got["bug_severity"], "阻塞", "分类要写回记录")
        self.assertEqual(got["idea_verdict"], "做", "建议结论要写回记录")
        self.assertTrue(got["idea_reviewed"])
        self.assertTrue(got["report_written"], "报告要落盘")
        self.assertEqual(got["pending_after"], 0, "分析完待分析数要清零")


if __name__ == "__main__":
    unittest.main()
