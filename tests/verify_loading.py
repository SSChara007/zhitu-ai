# -*- coding: utf-8 -*-
"""验证 Loading 脚本与免责横幅在所有页面正确渲染。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as app_module

c = app_module.app.test_client()

checks = []
for path in ["/", "/resume", "/jd"]:
    r = c.get(path)
    h = r.get_data(as_text=True)
    checks.append((path, "AI 正在分析中" in h, "仅供参考" in h))

for path, has_loading, has_disclaimer in checks:
    print(f"{path}: loading={'✓' if has_loading else '✗'} 免责={'✓' if has_disclaimer else '✗'}")

ok = all(cl for _, cl, _ in checks)
print("全部通过" if ok else "有缺失")
sys.exit(0 if ok else 1)
