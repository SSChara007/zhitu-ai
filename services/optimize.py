# -*- coding: utf-8 -*-
"""简历优化：一键重写关键段落，使其更匹配目标岗位 JD。"""
from llm import chat, LLMError
from resume_parser import JD_JOINT_LIMIT, RESUME_JOINT_LIMIT

SYSTEM_PROMPT = """你是资深简历优化顾问。根据目标岗位 JD，重写求职者的简历，使其更匹配岗位要求。

铁律：
1. 绝不编造经历/技能/数据。基于简历中真实存在的内容进行改写：把空泛表达改具体，
   把没有量化的经历补上"如果原文可推断的量化指标"（例如原文写了规模/人数/时间可以算出来的），
   没有原文依据的量化不得无中生有。
2. 保留简历全部真实事实（教育、经历、项目、技能、联系方式），只优化表达与结构。
3. 重写重点：经历/项目段落的 STAR 化（情境-任务-行动-结果）、关键词对齐 JD 中的技能术语、
   技能栏对 JD 要求的关键词做映射式呈现。
4. 输出优化后的完整简历全文（纯文本，不要 markdown 标题符号，可直接复制投递），
   并保留原文没有但可推理补充的部分用【】括起来提示用户人工核对。
5. 输出控制在 2500 字以内，只重写值得改的段落，不要整篇重写废话。
"""


def optimize_resume(resume_text: str, jd: str) -> str:
    """优化简历，返回优化后的全文。失败抛 LLMError。"""
    if not resume_text.strip():
        raise LLMError("简历为空，无法优化。", kind="error")
    user = (
        "=== 原始简历 ===\n"
        + (resume_text[:RESUME_JOINT_LIMIT])
        + "\n\n=== 目标岗位 JD ===\n"
        + (jd[:JD_JOINT_LIMIT] if jd.strip() else "（未提供 JD，按通用求职优化）")
    )
    raw = chat(SYSTEM_PROMPT, user, json_mode=False, max_tokens=2000, temperature=0.4)
    text = raw.strip()
    if not text:
        raise LLMError("AI 优化结果为空，请重试。", kind="error")
    return text
