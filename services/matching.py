# -*- coding: utf-8 -*-
"""岗位匹配分析：简历 vs JD，输出匹配度评分、缺失关键词、改进方向。"""
from llm import chat, extract_json, LLMError
from kb import build_jd_keywords_block as _kb_jd_block
from resume_parser import JD_JOINT_LIMIT, RESUME_JOINT_LIMIT

SYSTEM_PROMPT = """你是招聘岗位匹配分析师。把求职者的简历和岗位 JD 做对比，输出结构化匹配分析。
铁律：
1. 只依据简历与 JD 中实际出现的内容判断，不臆测。
2. 匹配度分数要给出理由，不是拍脑袋。
3. 缺失关键词逐条映射到“简历可以怎么补充”（基于用户真实经历的方向，不是教用户造假）。
4. 输出必须是合法的 JSON 对象，不要输出解释文字或代码块标记。

输出 JSON 结构：
{
  "score": 0-100 整数,
  "score_reason": "打分的理由，150字内",
  "rating": "差/一般/较好/很匹配",
  "matched_keywords": ["简历中已体现且JD要求的技能/经历"],
  "missing_keywords": ["JD要求但简历没体现的关键词"],
  "improvements": ["改进方向，每条针对一个缺失点"]
}
"""


def match_jd(resume_text: str, jd: str) -> dict:
    """对比简历与 JD，返回匹配分析。失败抛 LLMError。"""
    if not jd or not jd.strip():
        raise LLMError("岗位 JD 为空，请粘贴 JD 后重试。", kind="error")
    # 注入本地知识库检索到的岗位品类关键词参考（无命中返回空串，不影响主流程）
    kb_block = _kb_jd_block(jd)
    user = (
        "=== 求职者简历 ===\n"
        + (resume_text[:RESUME_JOINT_LIMIT])
        + "\n\n=== 目标岗位 JD ===\n"
        + (jd[:JD_JOINT_LIMIT])
        + ("\n\n" + kb_block if kb_block else "")
    )
    # 输出预算：匹配度 + 缺失关键词 + 改进方向，700 在 DeepSeek 官网会返回空串
    raw = chat(SYSTEM_PROMPT, user, json_mode=True, max_tokens=1800, temperature=0.3)
    data = extract_json(raw)
    if data is None:
        raise LLMError("AI 匹配分析结果解析失败，请重试。", kind="error")
    for k in ("matched_keywords", "missing_keywords", "improvements"):
        if not isinstance(data.get(k), list):
            data[k] = []
    return data
