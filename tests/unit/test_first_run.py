# -*- coding: utf-8 -*-
"""回归：首次运行体验（2027-01-01，P0-1）。

1. 没有 Key 的首页：三步拿到 Key 的引导 + 「示例体验」入口；
2. 示例体验页：不用 Key 也能看（静态手写样例：一份诊断 + 一段追问），并写明「不是 AI 现场生成」；
3. 示例数据（examples/sample_experience.json）结构与 example.html 渲染；
4. 没有 Key 的报错提示指向示例体验；
5. 诊断结果页的 <style> 不能再被 {% block title %} 吞掉（真实 bug：标题里带出 CSS）。
"""
import json
import unittest
from pathlib import Path
from unittest import mock

import config

ROOT = Path(__file__).resolve().parents[2]


class FirstRunHomeTest(unittest.TestCase):
    def setUp(self):
        self.client = __import__("app").app.test_client()

    def test_home_without_key_has_three_steps_and_sample_link(self):
        with mock.patch.object(config, "SILICONFLOW_API_KEY", ""):
            html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="firstrun-steps"', html)
        for needle in ("创建一把 API Key", "复制那串", "粘贴到下面", "示例体验", "不用 Key"):
            self.assertIn(needle, html)
        self.assertIn("粘贴你的 API Key", html)

    def test_example_page_works_without_key(self):
        with mock.patch.object(config, "SILICONFLOW_API_KEY", ""):
            r = self.client.get("/example")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for needle in (
            "示例体验",
            "不是 AI 现场跑出来的",
            "简历综合评分",
            "第 1/5 轮追问",
            "第 2/5 轮追问",
            "本题已完成",
            "去首页粘贴 Key",
            "隐私说明",
        ):
            self.assertIn(needle, html)

    def test_no_key_hint_points_to_example(self):
        with mock.patch.object(config, "SILICONFLOW_API_KEY", ""), \
             mock.patch.object(config, "PROVIDER", "siliconflow"):
            ok, hint = config.check_api_key()
        self.assertFalse(ok)
        self.assertIn("示例体验", hint)


class SampleDataTest(unittest.TestCase):
    def test_sample_json_shape(self):
        path = config.resource_path("examples/sample_experience.json")
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        diag = data["diagnosis"]
        self.assertIsInstance(diag["score"], int)
        self.assertTrue(diag["summary"])
        self.assertGreaterEqual(len(diag["issues"]), 3)
        for issue in diag["issues"]:
            for key in ("category", "issue", "quote", "advice"):
                self.assertTrue(str(issue.get(key) or "").strip(), key)
        self.assertTrue(diag["basis"])
        interview = data["interview"]
        self.assertTrue(interview["turns"])
        self.assertEqual(interview["turns"][0]["role"], "assistant")
        self.assertTrue(any(t.get("round") for t in interview["turns"]))
        self.assertTrue(interview["closing"])

    def test_loader_returns_the_sample(self):
        from web import home

        data = home._load_sample_experience()
        self.assertIsInstance(data, dict)
        self.assertIn("diagnosis", data)


class DiagnosisTemplateHeadTest(unittest.TestCase):
    def test_title_block_does_not_swallow_style(self):
        html_text = (ROOT / "templates" / "diagnosis.html").read_text(encoding="utf-8")
        self.assertIn("{% block title %}简历诊断{% endblock %}", html_text)
        self.assertLess(
            html_text.index("{% block content %}"), html_text.index("<style>"),
            "样式要放进 content 块里，不能再卡在 title 块",
        )

    def test_rendered_head_has_no_style_junk(self):
        import app as m

        diag = {"score": 60, "summary": "还行", "issues": []}
        with m.app.test_request_context("/resume/diagnosis"):
            html = m.render_template("diagnosis.html", diagnosis=diag, elapsed=1.0, kb_hits=[])
        head = html[: html.find("</head>")]
        self.assertNotIn(".basis", head, "CSS 不能落在 <title> 里")
        self.assertIn("简历诊断", head)
        self.assertIn(".basis", html, "样式本身还在页面里")


if __name__ == "__main__":
    unittest.main()
