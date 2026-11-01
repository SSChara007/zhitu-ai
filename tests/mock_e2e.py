# -*- coding: utf-8 -*-
"""Mock LLM 驱动的端到端测试：无需真实 API Key，验证全流程路由 + 模板 + 会话逻辑。

用法：python tests/mock_e2e.py
原理：把 llm.chat 替换为确定性假实现（按 system prompt 特征返回对应 JSON），
     用 Flask test_client 走完 P0 全流程，断言每一步页面渲染关键内容。
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import llm as llm_module

# ---------- mock 数据 ----------
FAKE_RESUME = """姓名：张三
电话：13800000000
邮箱：zhangsan@example.com

【教育背景】
北京大学 · 计算机科学与技术 · 本科 · 2026届
GPA 3.4/4.0

【实习经历】
2025.06-2025.09 某科技有限公司 后端开发实习生
- 负责公司内部管理系统的后端接口开发
- 参与数据库设计

【项目经历】
2024.10-2025.01 校园二手交易平台
- 负责后端 API 编写
- 使用 Flask + MySQL

【技能】
Python, Flask, MySQL, Git

【自我评价】
本人学习能力强，做事认真负责，希望不断提升自己。
"""

FAKE_JD = """岗位：后端开发实习生
职责：参与公司核心业务后端接口设计与开发；负责数据存储方案设计与优化。
要求：熟悉 Python 与 Flask/FastAPI；了解 MySQL 等关系型数据库；具有良好的团队协作与沟通能力。
"""

MOCK_STRUCTURED = {
    "basic": {"name": "张三", "phone": "13800000000", "email": "zhangsan@example.com",
              "school": "北京大学", "major": "计算机科学与技术", "degree": "本科", "graduation_year": "2026"},
    "education": [{"time": "2022-2026", "school": "北京大学", "major": "计算机科学与技术", "detail": "GPA 3.4/4.0"}],
    "experience": [{"time": "2025.06-2025.09", "org": "某科技有限公司", "role": "后端开发实习生",
                    "detail": "负责公司内部管理系统的后端接口开发；参与数据库设计"}],
    "projects": [{"time": "2024.10-2025.01", "name": "校园二手交易平台", "role": "后端开发",
                  "detail": "负责后端 API 编写；使用 Flask + MySQL"}],
    "skills": ["Python", "Flask", "MySQL", "Git"],
    "summary": "本人学习能力强，做事认真负责。",
}

MOCK_DIAGNOSIS = {
    "summary": "简历缺少量化成果，经历描述空泛，缺少岗位相关关键词。",
    "score": 62,
    "issues": [
        {"category": "缺量化", "quote": "负责公司内部管理系统的后端接口开发",
         "issue": "没有量化成果", "advice": "补充接口数量、系统支撑用户数等数据"},
        {"category": "关键词", "quote": "负责后端 API 编写",
         "issue": "缺少岗位关键词", "advice": "补充数据库优化、接口性能等术语"},
        {"category": "表达", "quote": "本人学习能力强", "issue": "自我评价空泛",
         "advice": "用具体事例替代空话"},
    ],
}

MOCK_MATCH = {
    "score": 78, "rating": "较好", "score_reason": "后端技能与 JD 匹配，但缺少架构和性能优化关键词。",
    "matched_keywords": ["Python", "Flask", "MySQL"],
    "missing_keywords": ["FastAPI", "数据库优化", "接口性能测试"],
    "improvements": ["补充 FastAPI 使用经历（可与现项目对接）", "在项目经历中补充索引优化内容"],
}

MOCK_QUESTIONS = [
    {"id": "q1", "category": "行为面", "q": "请讲讲你在校园二手交易平台项目中遇到的最大技术难点。",
     "followup": "追问：最终如何解决？", "focus": "问题解决能力"},
    {"id": "q2", "category": "专业面", "q": "MySQL 索引失效的场景有哪些？",
     "followup": "追问：如何定位失效？", "focus": "数据库基础"},
    {"id": "q3", "category": "压力面", "q": "如果产品需求每周变一次，你会怎么应对？",
     "followup": "追问：具体举个例子", "focus": "抗压与应变"},
]

MOCK_REPORT = {
    "overall_score": 72, "summary": "整体回答有条理，但部分题缺少具象论据。",
    "per_question": [
        {"id": "q1", "score": 78, "comment": "有项目背景介绍",
         "strengths": ["提到了解决过程"], "weaknesses": ["缺结果量化"]},
        {"id": "q2", "score": 65, "comment": "答出了部分场景",
         "strengths": ["方向正确"], "weaknesses": ["不够完整"]},
        {"id": "q3", "score": 74, "comment": "有应对思路",
         "strengths": ["思路清晰"], "weaknesses": ["例子不具体"]},
    ],
    "expression": "表达总体流畅，条理尚可。",
    "logic_issues": ["第二题说全答对了但列举不完整，前后矛盾。"],
    "professional_advice": ["注意 STAR 结构", "补充数据库性能优化知识"],
    "improvement_plan": ["每天练一题 STAR 回答", "复习索引失效场景"],
}

MOCK_OPTIMIZED = """张三 · 13800000000 · zhangsan@example.com

【教育背景】
北京大学 · 计算机科学与技术 · 本科 · 2026届

【实习经历】
某科技有限公司 · 后端开发实习生（2025.06-2025.09）
- 参与公司内部管理系统后端接口开发，独立完成【N】个 RESTful API
- 参与数据库设计，优化查询语句，响应时间下降【X】%
【】内为待人工核实数据。

【项目经历】
校园二手交易平台 · 后端开发（2024.10-2025.01）
- 使用 Flask + MySQL 搭建后端服务

【技能】
Python / Flask / MySQL / Git
"""

# ---------- mock chat 实现 ----------
def _mock_chat(system, user, **kwargs):
    # 按 system prompt 特征返回不同的假数据
    if "简历解析助手" in system:
        return json.dumps(MOCK_STRUCTURED, ensure_ascii=False)
    if "简历顾问" in system:
        return json.dumps(MOCK_DIAGNOSIS, ensure_ascii=False)
    if "岗位匹配分析师" in system:
        return json.dumps(MOCK_MATCH, ensure_ascii=False)
    if "资深面试官" in system:
        return json.dumps(MOCK_QUESTIONS, ensure_ascii=False)
    if "模拟面试评估官" in system:
        return json.dumps(MOCK_REPORT, ensure_ascii=False)
    if "简历优化顾问" in system:
        return MOCK_OPTIMIZED
    return '{"ok": true}'


llm_module.chat = _mock_chat  # 全局替换

# ---------- 测试 ----------
import app as app_module
c = app_module.app.test_client()

passed, failed = 0, 0

def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")

# 1) 上传简历（粘贴文本模式）
r = c.post("/resume/process", data={"resume_text": FAKE_RESUME}, follow_redirects=True)
h = r.get_data(as_text=True)
check("上传文本 → 抽取页 200", r.status_code == 200)
check("抽取页展示姓名", "张三" in h)
check("抽取页展示学校", "北京大学" in h)
check("抽取页展示耗时", "耗时" in h)

# 2) 保存并去诊断
r = c.post("/resume/update", data={"resume_text": FAKE_RESUME}, follow_redirects=True)
h = r.get_data(as_text=True)
check("保存后跳转诊断 200", r.status_code == 200)
check("诊断页有评分", "62" in h)
check("诊断页有问题列表", "缺量化" in h)
check("诊断页有原文引用", "负责公司内部管理系统" in h)
check("诊断页有免责提示", "仅供参考" in h)

# 3) 粘贴 JD → 匹配
r = c.post("/jd/match", data={"jd": FAKE_JD}, follow_redirects=True)
h = r.get_data(as_text=True)
check("JD 匹配页 200", r.status_code == 200)
check("匹配评分展示", "78" in h)
check("缺失关键词", "FastAPI" in h)
check("改进方向", "索引优化" in h)

# 4) 生成面试题 → 提交回答 → 报告
r = c.get("/interview/start", follow_redirects=True)
h = r.get_data(as_text=True)
check("面试题页 200", r.status_code == 200)
check("行为面", "行为面" in h)
check("压力面", "压力面" in h)
data = {"answer_q1": "遇到难点是索引失效，后来分析执行计划解决。",
        "answer_q2": "索引失效场景包括隐式类型转换、函数操作等。",
        "answer_q3": "我会先拆解需求，分优先级推进。"}
r = c.post("/interview/submit", data=data, follow_redirects=True)
h = r.get_data(as_text=True)
check("评估报告 200", r.status_code == 200)
check("综合评分", "72" in h)
check("表达能力", "表达总体流畅" in h)
check("逻辑可以补强的地方", "前后矛盾" in h)

# 5) 优化 → 下载
r = c.get("/resume/optimize", follow_redirects=True)
h = r.get_data(as_text=True)
check("优化页 200", r.status_code == 200)
check("优化版有【】占位", "【" in h)
r = c.get("/resume/download")
check("下载 200", r.status_code == 200)
check("下载内容含免责", "仅供参考" in r.get_data(as_text=True))

print(f"\n结果：{passed} 通过 / {failed} 失败")
if failed:
    sys.exit(1)
