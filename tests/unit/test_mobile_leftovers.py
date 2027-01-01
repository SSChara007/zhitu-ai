# -*- coding: utf-8 -*-
"""手机小遗留（2027-01-01）：简历编辑表单、复盘页、诊断「判断依据」在 390 下的收尾。

用 390px 的 iframe 视口实测过三页都没有整页横向溢出；这里锁住支撑它的三条规则：
- `/resume/result` 的 `.edit-fields`：手机上 label 上、输入框下（整行），不再横向滚动；
- 顶栏：有「面试复盘」徽章时品牌不拆词、标语独占一行；
- 输入框 16px（iOS Safari 聚焦 <16px 的输入框会自动放大页面）。
"""
import time
import unittest
from pathlib import Path

import app as app_module

ROOT = Path(__file__).resolve().parents[2]

_STRUCTURED = {
    "basic": {"name": "王小雨", "phone": "13800000000", "email": "wxy@example.com",
              "school": "某师范大学", "major": "新闻学", "degree": "本科", "graduation_year": "2026"},
    "education": [{"time": "2022.09-2026.06", "school": "某师范大学", "major": "新闻学"}],
    "experience": [{"time": "2024.07-2024.10", "org": "某文化传媒公司", "role": "运营实习生",
                    "detail": "负责公众号内容更新；用 Excel 统计报名数据"}],
    "projects": [{"time": "2025.03", "name": "校园二手平台", "role": "负责人", "detail": "两周 300 人进群"}],
    "skills": ["Excel", "文案"],
    "summary": "性格好、做事踏实。",
}


class MobileLeftoverCssTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")

    def test_edit_fields_become_stacked_on_phones(self):
        self.assertIn(".container table.edit-fields { display: block; width: 100%; overflow-x: visible; white-space: normal; }", self.css)
        self.assertIn(".edit-fields th { display: block; width: auto !important; padding: 2px 0 0; font-size: 12px; }", self.css)
        self.assertIn(".edit-fields input[type=\"text\"] { display: block; width: 100%; box-sizing: border-box; margin: 4px 0 0; }", self.css)

    def test_topbar_wraps_and_brand_never_breaks(self):
        self.assertIn(".topbar { flex-wrap: wrap; gap: 4px 10px; padding: 10px 16px; }", self.css)
        self.assertIn(".topbar .brand { white-space: nowrap; font-size: 18px; }", self.css)
        self.assertIn(".topbar .tagline { flex: 0 0 100%; order: 10; font-size: 12px; }", self.css)

    def test_inputs_are_16px_to_avoid_ios_zoom(self):
        self.assertIn("input[type=\"text\"], textarea { font-size: 16px; }", self.css)


class MobileLeftoverPageTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.sid = "ml-" + str(int(time.time() * 1000000))
        data = {"resume_plain": "王小雨 某师范大学 新闻学 本科", "resume_raw": "王小雨 某师范大学 新闻学 本科",
                "structured": _STRUCTURED}
        app_module._SESSIONS[self.sid] = {"_created_at": time.time(), "_last_seen": time.time(), "data": data}
        with self.client.session_transaction() as s:
            s["sid"] = self.sid

    def test_resume_edit_form_renders_every_field(self):
        html = self.client.get("/resume/result").get_data(as_text=True)
        self.assertGreaterEqual(html.count('class="edit-fields"'), 5)
        for name in ("name", "phone", "email", "school", "major", "degree", "graduation_year",
                     "edu_school[]", "exp_role[]", "proj_name[]", "skills[]"):
            self.assertIn('name="%s"' % name, html)
        self.assertIn("保存并去诊断", html)

    def test_history_page_renders_at_phone_width(self):
        from store import history

        history.delete_all()
        history.append_record({
            "job_title": "运营实习生",
            "questions": ["请讲一个你推动某件事的例子。"],
            "answers": ["我在社团里负责组织活动，完成 140 人报名。"],
            "report": {"overall_score": 62, "summary": "还行",
                       "per_question": [{"id": "q1", "score": 62, "comment": "可以", "strengths": [], "weaknesses": []}]},
        })
        self.addCleanup(history.delete_all)
        html = self.client.get("/interview/history").get_data(as_text=True)
        self.assertIn("面试复盘", html)
        self.assertIn("运营实习生", html)
        self.assertIn("查看我的回答", html)


if __name__ == "__main__":
    unittest.main()
