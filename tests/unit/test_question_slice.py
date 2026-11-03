# -*- coding: utf-8 -*-
"""回归：出题要读得到简历后半段。

以前只把简历前 600 字交给模型，一页中文简历通常 800-1500 字，
排在后面的项目经历根本进不了题面——用户会奇怪"为什么面试官不问我的项目"。
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services import question_bank as qb  # noqa: E402

FILLER = (
    "教育背景：某大学 计算机科学与技术 本科，GPA 3.5/4.0，"
    "修过数据结构、操作系统、数据库、计算机网络等课程。"
) * 18
PROJECT = "项目经历：校园二手交易平台，基于 Flask + MySQL，实现用户认证与商品检索，优化慢查询使响应降低 40%。"


class ResumeSliceTest(unittest.TestCase):
    def test_project_beyond_600_chars_reaches_the_prompt(self):
        resume = FILLER + PROJECT
        self.assertGreater(len(FILLER), 600, "夹具本身要超过旧的 600 字上限")
        self.assertGreater(len(resume), 600)

        seen = {}

        def fake_chat(system, user, **kwargs):
            seen.setdefault("prompt", str(user) + str(system))
            return '{"questions": []}'

        with mock.patch("services.question_bank.chat", side_effect=fake_chat):
            qb.generate(resume, "后端开发实习生；要求 Python、Flask、MySQL")

        self.assertIn("校园二手", seen.get("prompt", ""), "简历后半段的项目没有进入出题提示词")

    def test_slice_constants_are_sane(self):
        self.assertGreaterEqual(qb.RESUME_SLICE, 1200)
        self.assertGreaterEqual(qb.JD_SLICE, 1000)


if __name__ == "__main__":
    unittest.main()
