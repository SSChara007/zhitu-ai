# -*- coding: utf-8 -*-
"""提问式简历生成：把用户逐块填写的散装回答，整理成一份规范、专业、格式美观的文本简历。

只做文本生成（不支持实时语音），单次 LLM 调用；产物存入会话 resume_plain，天然
无缝接入下游第 2 步（简历诊断）乃至整个流程。
"""
from llm import chat, LLMError

SYSTEM_PROMPT = """你是资深简历写作助手。用户会用一段「散装问答文本」给你他们求职的零散信息，你的任务是把这些信息整理成一份规范、专业、排版清晰的文本简历。

铁律：
1. 只使用用户文本中明确提供的信息，绝不编造任何经历、技能、奖项或数字；文本里没有的信息就省略对应板块，不要补写。
2. 可以做的事：把口语化、零碎的表达重写成书面、专业、精炼的措辞；把时间、学校、岗位等信息归类整理成清晰分段。
3. 输出必须是纯文本简历，用【】作为板块标题（例如【基本信息】【教育背景】【实习/项目经历】【技能】【奖项与证书】【自我评价】），每个板块内用简洁分点或行文，信息缺失的板块直接不出现。
4. 不要输出任何解释、开场白、结束语或 markdown 代码块，直接给简历文本即可。
"""


def build_resume(answers: dict) -> str:
    """把问卷问答 dict 整理为规范简历文本。answers 形如：
    {
      "basic": "...", "education": "...", "experience": "...",
      "skills": "...", "awards": "...", "summary": "..."
    }
    失败时抛 LLMError。
    """
    parts = []
    for key, label in (
        ("basic", "基本信息"),
        ("education", "教育背景"),
        ("experience", "实习与项目经历"),
        ("skills", "技能"),
        ("awards", "奖项与证书"),
        ("summary", "自我评价 / 求职意向"),
    ):
        val = (answers.get(key) or "").strip()
        if val:
            parts.append(f"【{label}】\n{val}")
    if not parts:
        raise LLMError("尚未填写任何内容，请至少填写一项后提交。", kind="error")

    user = "以下是用户逐块填写的散装信息，请整理成一份规范专业的文本简历：\n\n" + \
        "\n\n".join(parts)

    raw = chat(SYSTEM_PROMPT, user, json_mode=False, max_tokens=1200, temperature=0.3)
    text = (raw or "").strip()
    if not text:
        raise LLMError("AI 生成简历失败，请重试。", kind="error")
    return text
