# -*- coding: utf-8 -*-
"""真实 API 全流程验收脚本：走完 P0 全部步骤，实测每步 AI 耗时。"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import re
import time

import app as app_module

c = app_module.app.test_client()

resume = open("examples/sample_resume.txt", encoding="utf-8").read()
jd = open("examples/sample_jd.txt", encoding="utf-8").read()

results = []


def step(name):
    def deco(fn):
        def wrapper():
            t0 = time.time()
            out = fn()
            dt = round(time.time() - t0, 1)
            results.append((name, dt))
            print(f"[{name}] {dt}s | {out}", flush=True)
        return wrapper
    return deco


# 1 上传+抽取
@step("1上传抽取")
def s1():
    r = c.post("/resume/process", data={"resume_text": resume}, follow_redirects=True)
    h = r.get_data(as_text=True)
    return ("姓名:" + ("✓" if "张三" in h else "✗")) + " 学校:" + ("✓" if "北京大学" in h else "✗")
s1()

# 2 诊断
@step("2诊断")
def s2():
    r = c.post("/resume/update", data={"resume_text": resume}, follow_redirects=True)
    h = r.get_data(as_text=True)
    m = re.search(r'score-ring">(\d+)', h)
    return "评分:" + (m.group(1) if m else "NA") + " 缺量化:" + ("✓" if "缺量化" in h else "✗")
s2()

# 3 JD匹配
@step("3匹配")
def s3():
    r = c.post("/jd/match", data={"jd": jd}, follow_redirects=True)
    h = r.get_data(as_text=True)
    m = re.search(r'score-ring">(\d+)', h)
    return "评分:" + (m.group(1) if m else "NA") + " 缺失关键词:" + ("✓" if "缺失的关键词" in h else "✗")
s3()

# 4 面试题
@step("4面试题")
def s4():
    r = c.get("/interview/start", follow_redirects=True)
    h = r.get_data(as_text=True)
    n = len(re.findall(r"qa-item", h))
    return "题数:" + str(n) + " 三类:" + ("✓" if ("行为面" in h and "压力面" in h) else "✗")
s4()

# 5 评估
@step("5评估")
def s5():
    data = {
        "answer_q1": "难点是并发性能，先看慢查询发现索引缺失，优化后响应大幅提升。",
        "answer_q2": "索引失效：隐式转换、函数、前导模糊。用EXPLAIN定位。",
        "answer_q3": "先拆优先级，跟产品确认核心目标再排期。",
    }
    r = c.post("/interview/submit", data=data, follow_redirects=True)
    h = r.get_data(as_text=True)
    m = re.search(r'score-ring">(\d+)', h)
    return "评分:" + (m.group(1) if m else "NA") + " 表达能力:" + ("✓" if "表达能力" in h else "✗") + " 逻辑漏洞:" + ("✓" if "逻辑漏洞" in h else "✗")
s5()

# 6 优化
@step("6优化")
def s6():
    r = c.get("/resume/optimize", follow_redirects=True)
    h = r.get_data(as_text=True)
    return "优化页:" + ("✓" if "优化后的简历" in h else "✗") + " 【占位:" + ("✓" if "【" in h else "✗")
s6()

# 7 下载
@step("7下载")
def s7():
    r = c.get("/resume/download")
    return "200:" + str(r.status_code) + " 免责:" + ("✓" if "仅供参考" in r.get_data(as_text=True) else "✗")
s7()

total = round(sum(dt for _, dt in results), 1)
print("\n各步骤耗时(AI耗时,不含用户输入):", results)
print(f"AI总耗时: {total} 秒 | 是否<=30s: {'✓' if total <= 30 else '✗'}")
sys.exit(0 if total <= 30 else 2)
