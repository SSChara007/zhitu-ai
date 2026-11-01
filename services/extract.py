# -*- coding: utf-8 -*-
"""简历结构化抽取：把简历纯文本交给 AI 抽取为结构化 JSON。"""
import json

from llm import chat, extract_json, LLMError
from resume_parser import SERVICE_INPUT_LIMIT
from services.schema import as_list_of_dict, as_list_of_str

# 结构错的统一提示：route 只捕获 LLMError，若这里放任 AttributeError/TypeError
# 冒出去就会变成 500 错误页；统一成 LLMError 才能走「flash + 跳回上一步」。
BAD_SHAPE = "AI 返回的内容格式不对，请重试一次"

SYSTEM_PROMPT = """你是资深简历解析助手。你的任务是把一份简历的纯文本抽取为标准结构化字段。

铁律：
1. 只依据给定文本中的事实抽取，绝不编造、绝不补全简历里不存在的信息；缺失的字段填 null。
2. 教育背景、实习经历、项目经历、技能、自我评价等信息要尽量保留原文关键表达，便于后续人工核对。
3. 输出必须是一个合法的 JSON 对象，不要包含任何解释文字或代码块标记。

输出 JSON 结构：
{
  "basic": {"name": "姓名，缺失则null", "phone": "电话，缺失则null", "email": "邮箱，缺失则null", "school": "学校，缺失则null", "major": "专业，缺失则null", "degree": "学历，缺失则null", "graduation_year": "毕业年份，缺失则null"},
  "education": [{"time": "时间", "school": "学校", "major": "专业", "detail": "原文要点"}],
  "experience": [{"time": "时间", "org": "公司/组织", "role": "职位", "detail": "原文要点"}],
  "projects": [{"time": "时间", "name": "项目名", "role": "担任角色", "detail": "原文要点"}],
  "skills": ["技能1", "技能2"],
  "summary": "自我评价原文（若有），没有则null"
}
"""


def extract_structured(resume_text: str) -> dict:
    """抽取简历结构化字段。失败时抛 LLMError。"""
    if not resume_text or not resume_text.strip():
        raise LLMError("简历内容为空，请先上传或粘贴简历文本。", kind="error")
    # 控制输入长度，避免超长简历撑爆上下文（阈值见 resume_parser.SERVICE_INPUT_LIMIT）
    user = "请抽取以下简历的结构化信息：\n\n" + resume_text[:SERVICE_INPUT_LIMIT]
    raw = chat(SYSTEM_PROMPT, user, json_mode=True, max_tokens=900, temperature=0.1)
    data = extract_json(raw)
    if data is None:
        raise LLMError("AI 抽取结果解析失败，请重试。", kind="error")
    # 顶层必须是对象：模型偶尔返回裸数组/字符串，format_plain 会直接 AttributeError。
    if not isinstance(data, dict):
        raise LLMError(BAD_SHAPE, kind="error")
    # basic 允许缺失或 null（在 format_plain 里按空对象处理），但一旦给了值
    # 就必须是对象；否则后面 basic.get(...) 一定崩。
    basic = data.get("basic")
    if basic is None:
        basic = {}
    elif not isinstance(basic, dict):
        raise LLMError(BAD_SHAPE, kind="error")

    # 列表字段只做「尽量收敛」：整体类型错 → 空列表；元素类型错 → 丢掉坏元素。
    # 这样一份字段类型错乱的简历仍能展示能用的部分，而不是整单失败。
    data = dict(data)
    data["basic"] = basic
    data["education"] = as_list_of_dict(data.get("education"))
    data["experience"] = as_list_of_dict(data.get("experience"))
    data["projects"] = as_list_of_dict(data.get("projects"))
    data["skills"] = as_list_of_str(data.get("skills"))
    return data


def format_plain(data: dict) -> str:
    """把结构化 JSON 转回人类可读文本（用于编辑页/诊断页展示）。"""
    lines = []
    basic = data.get("basic") or {}
    if basic.get("name"):
        lines.append(f"姓名：{basic['name']}")
    if basic.get("phone"):
        lines.append(f"电话：{basic['phone']}")
    if basic.get("email"):
        lines.append(f"邮箱：{basic['email']}")
    if basic.get("school"):
        lines.append(f"学校：{basic['school']}")
    if basic.get("major"):
        lines.append(f"专业：{basic['major']}")
    if basic.get("degree"):
        lines.append(f"学历：{basic['degree']}")
    if lines:
        lines.insert(0, "【基本信息】")
        lines.append("")

    def _section(title, items, keys):
        if not items:
            return
        lines.append(f"【{title}】")
        for it in items:
            parts = []
            for k in keys:
                v = it.get(k)
                if v:
                    parts.append(str(v))
            if parts:
                lines.append(" | ".join(parts))
        lines.append("")

    _section("教育背景", data.get("education") or [], ["time", "school", "major"])
    _section("实习经历", data.get("experience") or [], ["time", "org", "role", "detail"])
    _section("项目经历", data.get("projects") or [], ["time", "name", "role", "detail"])

    skills = data.get("skills") or []
    if skills:
        lines.append("【技能】")
        lines.append("、".join(str(s) for s in skills))
        lines.append("")

    summary = data.get("summary")
    if summary:
        lines.append("【自我评价】")
        lines.append(str(summary))
        lines.append("")

    return "\n".join(lines)
