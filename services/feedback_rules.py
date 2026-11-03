# -*- coding: utf-8 -*-
"""反馈内容的准入规则：隐私扫描。

规矩沿用试点导入那条：**命中隐私就整条拒绝，不偷偷删改后收下**。
静默清洗会让用户以为"我贴的简历被处理干净了"，而实际上它曾经进过系统。

提交时**不定性**（严重度由分析动作判定），所以这里只做三件事：
1. 长度与空值校验；
2. 隐私扫描（简历/回答正文、手机号、邮箱）；
3. 生成"页面"字段的兜底值。
"""
from __future__ import annotations

import re

TITLE_MIN = 2
TITLE_MAX = 80
DETAIL_MAX = 2000

# 简历/JD/回答正文的典型小标题：出现两个以上就当作"贴了正文"。
_RESUME_HEADERS = re.compile(
    r"(教育背景|实习经历|工作经历|项目经历|自我评价|求职意向|技能特长|主修课程|"
    r"校园经历|获奖经历|个人简历|基本信息)",
)
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# 用户在报告页会看到"你的回答"，粘进来时通常带这类引导语。
_ANSWER_HINTS = re.compile(r"(我的回答[:：]|回答内容[:：]|面试回答[:：])")

# 超过这个长度基本是整段粘贴，而不是在描述一个 bug。
PASTE_LIMIT = 1200


def scan_privacy(text: str) -> str:
    """返回拒绝原因；没问题返回空串。"""
    text = text or ""
    headers = set(_RESUME_HEADERS.findall(text))
    if len(headers) >= 2:
        return "这段内容看起来是简历或 JD 正文（出现了「%s」等小标题）。反馈里请不要带个人材料。" % "、".join(
            list(headers)[:3]
        )
    if _PHONE.search(text) or _EMAIL.search(text):
        return "这段内容里有手机号或邮箱。反馈只需要描述问题，不用留联系方式。"
    if _ANSWER_HINTS.search(text):
        return "这段内容看起来包含你的面试回答原文，请不要贴进反馈。"
    if len(text) > PASTE_LIMIT:
        return "内容太长了（%d 字），像是整段粘贴。请只写问题本身，800 字以内足够。" % len(text)
    return ""


def validate(title: str, detail: str) -> tuple[str, str]:
    """返回 (清洗后的标题, 清洗后的描述)；不合法时抛 ValueError（消息可直接展示）。"""
    title = (title or "").strip()
    detail = (detail or "").strip()
    if len(title) < TITLE_MIN:
        raise ValueError("请用一句话说明问题（至少 %d 个字）。" % TITLE_MIN)
    if len(title) > TITLE_MAX:
        raise ValueError("标题太长了，%d 字以内即可。" % TITLE_MAX)
    if not detail:
        raise ValueError("再补充一点细节吧：你在哪一步、看到什么、期望是什么。")
    if len(detail) > DETAIL_MAX:
        raise ValueError("描述太长了（%d 字），%d 字以内即可。" % (len(detail), DETAIL_MAX))
    reason = scan_privacy(title + "\n" + detail)
    if reason:
        raise ValueError(reason)
    return title, detail
