# -*- coding: utf-8 -*-
"""回归：开发者端模板的整洁度与两个已踩过的坑。

1. 「这一页回答：…」导语栏已按作者要求从所有模板删掉（不要再加回去）；
2. 反馈收件箱模板里 `<script>` 曾经被贴进 `{% block scene_mode %}` / `{% block title %}`，
   把 `<body data-scene="calm<script>…` 写坏、`class="dev-page"` 漏成页面正文、导航失去样式——
   这两个 block 必须干净收尾，脚本只保留一份且放在 content 里。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class DevTemplatesTest(unittest.TestCase):
    def test_no_page_question_bar_left(self):
        for tpl in sorted((ROOT / "templates").glob("*.html")):
            text = tpl.read_text(encoding="utf-8")
            self.assertNotIn('class="page-q"', text, tpl.name)
            self.assertNotIn("这一页回答：", text, tpl.name)

    def test_feedback_blocks_are_clean(self):
        text = (ROOT / "templates" / "opc_feedback.html").read_text(encoding="utf-8")
        self.assertIn("{% block scene_mode %}calm{% endblock %}", text)
        self.assertIn("{% block title %}反馈收件箱{% endblock %}", text)
        self.assertNotRegex(
            text, r"\{% block (scene_mode|title) %\}[^\n]*<script"
        )
        self.assertEqual(
            text.count("getElementById('fbStats')"), 1, "脚本只应保留一份"
        )

    def test_dev_pages_send_proper_body_class(self):
        """渲染出的 body 标签必须完整带 class="dev-page"（不止是模板字符串）。"""
        import os
        import subprocess
        import sys
        import tempfile

        code = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "import app\n"
            "c = app.app.test_client()\n"
            "for path in ('/__dev', '/__dev/feedback', '/__dev/daily', '/__dev/intel'):\n"
            "    html = c.get(path).get_data(as_text=True)\n"
            "    ok = '<body data-scene=\"calm\" class=\"dev-page\">' in html\n"
            "    print(path, 'devpage', ok)\n"
        ) % str(ROOT)
        env = dict(os.environ)
        env.update(
            {
                "ZT_DEV": "1",
                "ZT_HEADLESS": "1",
                "PYTHONIOENCODING": "utf-8",
                "ZT_INTEL_AUTOFETCH": "0",
                "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_devtpl_"),
            }
        )
        env["USERPROFILE"] = env["ZT_DATA_DIR"]
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 4, proc.stdout)
        for line in lines:
            self.assertTrue(line.endswith(" devpage True"), line)


if __name__ == "__main__":
    unittest.main()
