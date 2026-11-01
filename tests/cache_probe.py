# -*- coding: utf-8 -*-
"""同步路径缓存提速探针：同一会话连跑两次 /resume/diagnosis，打印两次耗时。

为什么单独一个脚本：单元测试用 mock 只能证明“compute 没被调用”，证明不了
真实路由上的观感。这里走真实模型，第一次是正常诊断耗时，第二次应接近 0 秒。

用法：python tests/cache_probe.py [--resume examples/sample_resume.txt]
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同步诊断缓存提速探针")
    parser.add_argument("--resume", default="examples/sample_resume.txt")
    args = parser.parse_args(argv)

    resume = (ROOT / args.resume).read_text(encoding="utf-8")
    client = app_module.app.test_client()

    up = client.post("/resume/process", data={"resume_text": resume}, follow_redirects=True)
    if up.status_code != 200:
        print(f"上传简历失败：status={up.status_code}")
        return 1

    timings = []
    for label in ("第一次（未命中，调模型）", "第二次（命中缓存）"):
        t0 = time.time()
        resp = client.get("/resume/diagnosis")
        dt = time.time() - t0
        timings.append(dt)
        print(f"{label}: {dt:.3f}s status={resp.status_code}")

    first, second = timings
    speedup = first / second if second else float("inf")
    print(f"第二次提速：{speedup:.1f}x（节省 {first - second:.3f}s）")
    ok = second < first / 5
    print("判定：", "通过（第二次明显更快）" if ok else "未通过（第二次没有明显提速）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
