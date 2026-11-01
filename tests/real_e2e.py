# -*- coding: utf-8 -*-
"""真实 API 全流程验收：走完产品 5 步，逐验收点断言，并记录每一步的真实耗时。

**会消耗 token**（大约 12 次模型调用），所以不放进单元测试。
用途有两个：发布前手验一次；决赛前当彩排脚本用（顺便产出页面快照）。

跟随 v3.0 的真实交互，不再假设「一次性出题 + 一次性提交」：

    上传 → 结构化 → 诊断 → 匹配 → 出题
      → 每题「作答(触发一次 AI 追问) → 答追问/跳过 → 下一题」
      → 评估报告 → 优化 → 下载

用法：
    python tests/real_e2e.py                    # 全部题目
    python tests/real_e2e.py --questions 2      # 只答 2 题，省 token
    python tests/real_e2e.py --snapshots D:\\tmp\\shots   # 顺便存每步页面快照
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402

QUESTIONS_DEFAULT = 0  # 0 = 按生成的全部题目走

# 一道题的示范回答（按技术岗样例准备；换成别套样例时只影响报告质量，不影响流程）
SAMPLE_ANSWERS = [
    "我负责订单系统的接口性能优化：先看慢查询日志定位到缺失索引，加了联合索引后 P99 从 800ms 降到 120ms。",
    "索引失效常见于隐式类型转换、对字段用函数、前导模糊匹配；我用 EXPLAIN 看执行计划确认。",
    "先拆分需求优先级，跟产品确认核心目标，再按依赖关系排期，风险项提前拉齐。",
    "我一般用 STAR 讲：情境是订单积压，任务是三天内止血，行动是加缓存和异步化，结果是峰值扛住了。",
    "遇到分歧我先摆数据，把方案的成本和收益列出来，让对方选，而不是争论谁对。",
    "复盘我会写下来：哪里判断错了、下次用什么信号更早发现，避免同一个坑踩两次。",
]


def _timed(results: list, name: str, fn):
    t0 = time.time()
    out = fn()
    dt = round(time.time() - t0, 1)
    results.append((name, dt))
    return out, dt


def _session_data(client) -> dict:
    """读当前测试客户端的会话数据（走 flask session 里的 sid）。"""
    with client.session_transaction() as sess:
        sid = sess.get("sid")
    if not sid:
        return {}
    return (app_module._SESSIONS.get(sid) or {}).get("data") or {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="真实 API 全流程验收")
    parser.add_argument("--questions", type=int, default=QUESTIONS_DEFAULT, help="只答前 N 题（0=全部）")
    parser.add_argument("--snapshots", default="", help="页面快照输出目录")
    parser.add_argument("--resume", default="examples/sample_resume.txt")
    parser.add_argument("--jd", default="examples/sample_jd.txt")
    args = parser.parse_args(argv)

    snap_dir = Path(args.snapshots).resolve() if args.snapshots else None
    if snap_dir:
        snap_dir.mkdir(parents=True, exist_ok=True)

    def save(name: str, resp):
        if snap_dir and resp is not None:
            (snap_dir / f"{name}.html").write_text(resp.get_data(as_text=True), encoding="utf-8")

    client = app_module.app.test_client()
    results: list[tuple[str, float]] = []
    failures: list[str] = []
    import config

    print(f"服务商: {config.PROVIDER} | 模型: {config.MODEL_NAME}")

    def check(label: str, ok: bool, detail: str = "") -> None:
        mark = "✓" if ok else "✗"
        print(f"    {label} {mark} {detail}".rstrip())
        if not ok:
            failures.append(f"{label} {detail}".strip())

    resume = (ROOT / args.resume).read_text(encoding="utf-8")
    jd = (ROOT / args.jd).read_text(encoding="utf-8")

    # 0 —— 首页（只为快照）
    home = client.get("/")
    save("01_home", home)

    # 1 —— 上传 + 结构化抽取
    r, dt = _timed(results, "1 上传+结构化", lambda: client.post(
        "/resume/process", data={"resume_text": resume}, follow_redirects=True))
    html = r.get_data(as_text=True)
    save("02_resume", r)
    print(f"[1 上传+结构化] {dt}s status={r.status_code}")
    check("结构化信息已渲染", "基本信息" in html)
    check("识别出姓名/学校", ("姓名" in html and "学校" in html))

    # 2 —— 简历诊断
    r, dt = _timed(results, "2 简历诊断", lambda: client.get("/resume/diagnosis", follow_redirects=True))
    html = r.get_data(as_text=True)
    save("03_diagnosis", r)
    print(f"[2 简历诊断] {dt}s")
    check("评分已渲染", "score-ring" in html)
    check("问题清单存在", "缺量化" in html or "问题" in html)

    # 3 —— JD 匹配
    r, dt = _timed(results, "3 岗位匹配", lambda: client.post(
        "/jd/match", data={"jd": jd}, follow_redirects=True))
    html = r.get_data(as_text=True)
    save("04_match", r)
    print(f"[3 岗位匹配] {dt}s")
    check("匹配度已渲染", "score-ring" in html)
    check("关键词区块存在", "关键词" in html)

    # 4 —— 面试出题
    r, dt = _timed(results, "4 面试出题", lambda: client.get("/interview/start", follow_redirects=True))
    questions = _session_data(client).get("questions") or []
    print(f"[4 面试出题] {dt}s 题数={len(questions)}")
    check("生成的题目数在 5-8 之间", 5 <= len(questions) <= 8, f"实际 {len(questions)}")

    # 5 —— 逐题作答（每题触发一次 AI 追问）
    limit = len(questions) if args.questions <= 0 else min(args.questions, len(questions))
    followups = 0
    for i in range(limit):
        answer = SAMPLE_ANSWERS[i % len(SAMPLE_ANSWERS)]
        t0 = time.time()
        r = client.post("/interview/answer", data={"answer": answer}, follow_redirects=True)
        dt = round(time.time() - t0, 1)
        results.append((f"5.{i + 1} 作答(Q{i + 1})", dt))

        state = _session_data(client).get("interview_state") or {}
        idx = min(int(state.get("idx") or 0), max(0, len(state.get("exchanges") or []) - 1))
        ex = (state.get("exchanges") or [{}])[idx] if state.get("exchanges") else {}
        has_followup = bool(ex.get("pending"))
        if has_followup:
            followups += 1
            # 多轮追问：一直补答到本题收尾（最多 5 轮，与 deep 模式上限一致），再点下一题。
            rounds = 0
            while ex.get("pending") and rounds < 5:
                client.post("/interview/followup_answer",
                            data={"answer": "追问的回答：按 STAR 补充了具体数据和取舍。"},
                            follow_redirects=True)
                state = _session_data(client).get("interview_state") or {}
                ex = (state.get("exchanges") or [{}])[idx]
                rounds += 1
        client.post("/interview/next", data={}, follow_redirects=True)
        print(f"[5.{i + 1} 作答] {dt}s 追问={'有' if has_followup else '无'} 轮数={rounds if has_followup else 0}")

    # 追问是自适应的：回答已经足够具体时 AI 会主动收手，所以不能要求"每题都有"。
    # 这里只验证机制真的在跑（至少两题追问过），避免把"AI 判断得准"当成失败。
    check("追问机制生效（至少 2 题触发）", followups >= 2, f"{followups}/{limit} 题有追问")
    play = client.get("/interview/play")
    save("05_interview", play)

    # 6 —— 评估报告
    r, dt = _timed(results, "6 评估报告", lambda: client.post("/interview/submit", data={}, follow_redirects=True))
    html = r.get_data(as_text=True)
    save("06_report", r)
    print(f"[6 评估报告] {dt}s")
    check("报告已生成", "score-ring" in html or "表达能力" in html)
    check("没有退回出题页", "请先进入模拟面试" not in html)

    # 6b —— 示范回答按需生成（报告页点开某题时才走这条）
    qid = (questions[0].get("id") if questions else None)
    if qid:
        r, dt = _timed(results, "6b 按需范文", lambda: client.post(f"/report/answer/{qid}"))
        payload = r.get_json() or {}
        print(f"[6b 按需范文] {dt}s status={r.status_code} 字数={len(payload.get('answer') or '')}")
        check("范文按需生成成功", r.status_code == 200 and len(payload.get("answer") or "") > 30)

    # 7 —— 优化
    r, dt = _timed(results, "7 简历优化", lambda: client.get("/resume/optimize", follow_redirects=True))
    html = r.get_data(as_text=True)
    save("07_optimized", r)
    print(f"[7 简历优化] {dt}s")
    check("优化结果已渲染", "优化后的简历" in html)

    # 8 —— 下载
    r, dt = _timed(results, "8 下载", lambda: client.get("/resume/download"))
    body = r.get_data(as_text=True)
    print(f"[8 下载] {dt}s status={r.status_code} bytes={len(body)}")
    check("下载成功且有内容", r.status_code == 200 and len(body.strip()) > 100)

    # —— 汇总
    print("\n各步耗时：")
    for name, dt in results:
        print(f"  {name:<16} {dt:>5}s")
    total = round(sum(dt for _, dt in results), 1)
    print(f"\n总耗时 {total}s（其中面试作答环节 "
          f"{round(sum(dt for n, dt in results if n.startswith('5.')), 1)}s）")

    if failures:
        print(f"\n✗ {len(failures)} 项未通过：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n✓ 全流程通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
