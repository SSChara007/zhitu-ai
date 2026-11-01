# -*- coding: utf-8 -*-
"""从 JD 里取岗位名的边界情况。

分数轨迹只存一个岗位标识（不存 JD 正文），它来自 JD 首行。真实粘贴的 JD
首行五花八门：带标签、用半角冒号、甚至先来一个项目符号。取错了复盘页就会
出现「岗位·岗位：xxx」或者一个孤零零的「-」。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from web.common import job_title_from_jd  # noqa: E402


class JobTitleTest(unittest.TestCase):
    def test_plain_first_line(self):
        self.assertEqual(job_title_from_jd("后端开发实习生\n职责：..."), "后端开发实习生")

    def test_strips_full_width_label(self):
        self.assertEqual(job_title_from_jd("岗位：后端开发实习生"), "后端开发实习生")

    def test_strips_half_width_colon(self):
        self.assertEqual(job_title_from_jd("职位名称: 数据分析师"), "数据分析师")

    def test_strips_label_with_dash(self):
        self.assertEqual(job_title_from_jd("岗位 - 测试工程师"), "测试工程师")

    def test_skips_blank_lines(self):
        self.assertEqual(job_title_from_jd("\n\n  前端开发工程师  \n"), "前端开发工程师")

    def test_skips_bullet_only_line(self):
        self.assertEqual(job_title_from_jd("- \n\n  前端开发工程师"), "前端开发工程师")

    def test_strips_leading_bullet(self):
        self.assertEqual(job_title_from_jd("• 产品经理（校招）"), "产品经理（校招）")

    def test_empty_input(self):
        self.assertEqual(job_title_from_jd(""), "")
        self.assertEqual(job_title_from_jd(None), "")

    def test_truncates(self):
        self.assertEqual(len(job_title_from_jd("岗" * 100)), 40)


if __name__ == "__main__":
    unittest.main()
