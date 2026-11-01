# -*- coding: utf-8 -*-
"""简历诊断：找出简历问题，输出结构化的问题清单。"""
from llm import chat, extract_json, LLMError
from resume_parser import SERVICE_INPUT_LIMIT
from kb import build_pitfalls_block as _kb_pitfalls_block
from services.schema import as_int, as_list_of_dict, as_str

# 结构错的统一提示：路由只捕获 LLMError，不能让字段类型错变成 500。
BAD_SHAPE = "AI 返回的内容格式不对，请重试一次"

# 模型有时会把类别写成「表达空泛」「技能模糊」「自我评价空话」等变体，
# 直接按类别统计会漏。这里统一收敛到提示词约定的 5 类；顺序即匹配优先级。
CATEGORY_RULES = (
    (("量化", "数字", "成果", "结果"), "缺量化"),
    (("关键词", "匹配", "岗位"), "关键词"),
    (("排版", "结构", "格式", "顺序", "逻辑"), "排版"),
    (("表达", "空泛", "空话", "模糊", "口头", "措辞"), "表达"),
)
NORMALIZED_CATEGORIES = ("缺量化", "关键词", "排版", "表达", "其他")


def normalize_category(raw: str) -> str:
    """把模型返回的问题类别归一化到固定 5 类；未知/空值归入「其他」。"""
    text = str(raw or "").strip()
    for keywords, category in CATEGORY_RULES:
        if any(kw in text for kw in keywords):
            return category
    return "其他"


SYSTEM_PROMPT = """你是资深简历顾问。针对用户提供的简历文本，找出具体问题并给出可执行的修改建议。

铁律：
1. 只依据简历中实际存在的内容诊断，不要凭空猜测用户没有的信息。
2. 每条问题必须引用简历中的原文片段（quote），并给出 1-2 句可落地的改进建议（advice）。
3. 覆盖常见简历病：缺少量化成果、排版/结构混乱、缺乏岗位关键词、表达空泛（如“负责”“协助”无结果）、
   经历时间顺序混乱、技能表述模糊、自我评价流于空话等。
4. 找出 4-8 条最重要的问题，不要凑数。
5. 输出必须是合法的 JSON 对象，不要输出解释文字或代码块标记。

输出 JSON 结构：
{
  "summary": "一句话总结这份简历的核心短板",
  "score": 0-100 的整数评分,
  "issues": [
    {
      "category": "问题类别（缺量化/排版/关键词/表达/其他）",
      "quote": "简历原文引用",
      "issue": "问题是什么",
      "advice": "怎么改"
    }
  ]
}
"""


def diagnose(resume_text: str) -> dict:
    """诊断简历，返回结构化问题清单。失败抛 LLMError。"""
    if not resume_text or not resume_text.strip():
        raise LLMError("简历内容为空，请先上传或粘贴简历。", kind="error")
    # 注入本地知识库检索到的简历硬伤参考（无命中则返回空串，不影响主流程）
    kb_block = _kb_pitfalls_block(resume_text)
    user = "请诊断这份简历：\n\n" + (kb_block + "\n\n" if kb_block else "") + resume_text[:SERVICE_INPUT_LIMIT]
    # 输出预算：8 条问题 + 每条 quote/issue/advice，中文约 2000 字。
    # 给足 2600：基线给小了会走 llm.chat 的"截断→翻倍重试"，反而把单步拖到 30 秒。
    raw = chat(SYSTEM_PROMPT, user, json_mode=True, max_tokens=2600, temperature=0.3)
    data = extract_json(raw)
    if data is None:
        raise LLMError("AI 诊断结果解析失败，请重试。", kind="error")
    if not isinstance(data, dict):
        raise LLMError(BAD_SHAPE, kind="error")

    data = dict(data)
    # score 允许是 "85" / 85.7；issues 里只保留 dict 条目，其余元素直接丢掉。
    data["score"] = as_int(data.get("score"), 0, 0, 100)
    issues = as_list_of_dict(data.get("issues"))
    # 返回前收敛字段并归一化类别，保证下游模板与按类别统计（体检卡等）口径一致。
    for issue in issues:
        issue["category"] = normalize_category(issue.get("category"))
        for key in ("quote", "issue", "advice"):
            issue[key] = as_str(issue.get(key))
    data["issues"] = issues
    return data
