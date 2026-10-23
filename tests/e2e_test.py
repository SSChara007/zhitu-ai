# -*- coding: utf-8 -*-
"""前端异步思考流「真实流程」诊断测试。

目的：回答用户这次的疑问——「fetch 发出后，后台线程是否真的在跑？轮询能不能拿到数据？」

做法：用 Flask test_client 走与浏览器完全相同的请求栈：
  1) POST /api/analyze            -> 后端 run_task 启动后台线程（真实线程）
  2) GET  /api/analyze/<task_id>  -> 以 800ms 间隔轮询（镜像前端 poll）
断言：POST 返回 task_id；后台线程真的把 task 从 running 推进到 done；
      期间能看到中间过渡态（读取后 step_index=1）；最终 step_index=3 + result_url。

不用真实 API Key：mock llm.chat，让抽取在 1s 左右返回确定性结果。
mock 注入时机在 import app 之前，后台线程运行时才调 llm.chat，故能拦截到。

用法：python tests/e2e_test.py   （源码 python 运行）
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------- mock llm.chat（确定性，无需 Key）----------
import llm as llm_module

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

FAKE_RESUME = """姓名：张三
电话：13800000000
邮箱：zhangsan@example.com

【教育背景】
北京大学 · 计算机科学与技术 · 本科 · 2026届
GPA 3.4/4.0

【技能】
Python, Flask, MySQL, Git
"""


def _mock_chat(system, user, **kwargs):
    # 模拟模型推理耗时 ~1s，给轮询留出观察中间态的时间窗（等同真实 AI 推理）
    if "简历解析助手" in system:
        time.sleep(1.0)
        return json.dumps(MOCK_STRUCTURED, ensure_ascii=False)
    return '{"ok": true}'


llm_module.chat = _mock_chat  # 全局替换，后台线程运行时走到的就是它

# ---------- 真实流程 ----------
import app as app_module

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


print("=" * 64)
print("前端异步思考流 · 真实 HTTP 流程诊断")
print("=" * 64)

c = app_module.app.test_client()

# 1) 与浏览器相同：POST /api/analyze，action=extract
r = c.post("/api/analyze", data={"action": "extract", "resume_text": FAKE_RESUME})
body = r.get_json()
check("POST /api/analyze 返回 200 + task_id", r.status_code == 200 and body.get("task_id"))

task_id = body["task_id"]
print(f"    后台返回 task_id = {task_id}")
print("    ─ 如果上面能打印 task_id，说明 POST 通了，问题在前端 JS 链 ─")

# 2) 镜像前端 poll()：800ms 间隔轮询，观察后台线程推进
print("\n── 轮询任务状态（后台线程是否真的在跑）──")
transitions = []
last = None
deadline = time.time() + 10
t0 = time.time()
while time.time() < deadline:
    s = c.get(f"/api/analyze/{task_id}").get_json()
    key = (s["status"], s["step_index"])
    if not transitions or transitions[-1]["key"] != key:
        transitions.append({"key": key, "stage": s.get("stage", ""),
                            "t": round(time.time() - t0, 2)})
    last = s
    if s["status"] in ("done", "error"):
        break
    time.sleep(0.8)

for tr in transitions:
    print(f"  t={tr['t']:>5.2f}s  status={tr['key'][0]:<8} step_index={tr['key'][1]}  {tr['stage']}")

print(f"\n── 断言 ──")
# 关键1：后台线程真的启动了（状态不是一直 pending，且最终走到 done/error）
check("后台线程启动：任务状态不再是初始 pending（出现 running/done）",
      any(tr["key"][0] in ("running", "done") for tr in transitions))
# 关键2：能看到中间过渡态——读取后在调模型前就地推进到 step_index=1
check("中间过渡态：先到 step_index=1（读取后、调模型前就地推进）",
      any(tr["key"][0] == "running" and tr["key"][1] == 1 for tr in transitions))
# 关键3：最终 done 且 step_index=3（不卡在阶段 1），并带 result_url
check("最终 done 且 step_index=3（状态机一致，不卡阶段1）",
      last and last.get("status") == "done" and last.get("step_index") == 3)
check("携带 result_url → /resume/result（前端据此跳转）",
      last and str(last.get("result_url") or "").endswith("/resume/result"))
check("轮询始终能拿到数据（无 404 / 无 None）", last is not None)

print(f"\n结果：{passed} 通过 / {failed} 失败")
if failed:
    sys.exit(1)
print("诊断结论：后台线程在跑、轮询拿得到数据、状态机推进正确。"
      "\n若浏览器仍卡，说明问题在前端 JS（看控制台 轮询返回: 日志）。")
