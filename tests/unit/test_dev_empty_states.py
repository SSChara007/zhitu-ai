# -*- coding: utf-8 -*-
"""回归：开发者端空数据不该给出结论。

- 出题质量：没有出题记录时，不能说"题库标签和你的岗位不搭"，也不能报 0 次失败；
- 报告页：仓库自带历史工单，全新机器上必须说清"今天还没有新工单"，否则
  观众看到一排旧文件会以为今天跑过。
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _dev_pages(paths: list[str]) -> dict[str, str]:
    code = textwrap.dedent(
        """
        import json, sys
        sys.path.insert(0, %r)
        import app as m
        c = m.app.test_client()
        out = {}
        for p in %r:
            out[p] = c.get(p, follow_redirects=True).get_data(as_text=True)
        sys.stdout.write(json.dumps(out))
        """
        % (str(ROOT), paths)
    )
    env = dict(os.environ)
    env.update({
        "ZT_DEV": "1", "ZT_DEMO": "1",
        "ZT_DATA_DIR": tempfile.mkdtemp(prefix="zhitu_empty_"),
        "PYTHONIOENCODING": "utf-8",
    })
    env["USERPROFILE"] = env["ZT_DATA_DIR"]
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    return json.loads(proc.stdout)


class EmptyQualityPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _dev_pages(["/__dev/quality"])["/__dev/quality"]

    def test_no_never_used_verdict_without_data(self):
        """没有出题记录时，"从没用上"是废话不是诊断。"""
        self.assertNotIn("题库标签可能和你的岗位不搭", self.html)

    def test_call_failed_shows_dash_without_data(self):
        self.assertIn("还没有出题记录", self.html)


class ReportsTodayTest(unittest.TestCase):
    def test_says_today_has_no_report_when_only_history(self):
        html = _dev_pages(["/__dev/reports"])["/__dev/reports"]
        # 仓库自带历史工单，全新数据目录下列表非空，必须点明"今天还没有"
        self.assertIn("今天还没有新工单", html)
        self.assertIn("是历史文件，不是今天跑出来的", html)


class QualityServiceTest(unittest.TestCase):
    def test_aggregate_returns_no_never_selected_without_rows(self):
        os.environ["ZT_DATA_DIR"] = tempfile.mkdtemp(prefix="zhitu_q_")
        from services import qaudit

        agg = qaudit.aggregate()
        self.assertEqual(agg.get("never_selected") or [], [])
        for row in agg.get("skeletons") or []:
            self.assertFalse(row.get("never_selected"), "空数据不该给每行打'从没用上'")


if __name__ == "__main__":
    unittest.main()
