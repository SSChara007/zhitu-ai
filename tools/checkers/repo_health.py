# -*- coding: utf-8 -*-
"""仓库健康检查器：把命令行版 workplan.py 的六项检查接进控制台。

为什么单独一个模块：这几项里"跑一遍单元测试"要好几秒，不能混进每次
`--dev` 启动都跑的那四个轻量检查器里；它由「完整自检」按钮按需触发。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

NAME = "repo_health"
TITLE = "仓库健康（完整自检）"
PRIORITY = "P0"


def run(root: Path):
    # tools/workplan.py 里已经写好了这六项，这里只做"翻译"：
    # 不复制第二份实现，避免两边判据漂移。
    repo_root = Path(root).resolve()
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    tools_dir = str(repo_root / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)

    import workplan as cli  # tools/workplan.py

    # ZT_FAST_HEALTH=1 时跳过"跑单元测试"这一步。
    # 用途：在测试套件里调用完整自检时，否则会让测试套件递归地跑自己
    # （一次 5 分钟起步，且结论无意义）。
    fast = os.environ.get("ZT_FAST_HEALTH") == "1"
    health = cli.collect_health(Path(root), with_tests=not fast)
    items: list[dict] = []

    tests = health.get("tests") or {}
    # error="skipped" 是 --no-tests 的结果，不是"测试失败"；不能报成问题。
    if not tests.get("ok") and tests.get("error") != "skipped":
        tail = (tests.get("output") or "").strip().splitlines()[-6:]
        items.append({
            "title": "单元测试没有全过",
            "detail": f"{tests.get('ran', 0)} 条里失败 {tests.get('failed', 0)} 条。"
                      + ("\n" + "\n".join(tail) if tail else ""),
            "files": ["tests/unit/"],
            "verify": "python -m unittest discover -s tests/unit -t .",
            "priority": "P0",
        })

    version = health.get("version") or {}
    # 真实字段是 app / readme / consistent（不是 ok / config），照着猜会天天误报。
    if version and not version.get("consistent"):
        items.append({
            "title": "版本号不一致",
            "detail": f"config={version.get('app')} / README={version.get('readme')}",
            "files": ["config.py", "README.md"],
            "verify": "python tools\\workplan.py --print --no-tests",
            "priority": "P1",
        })

    secrets = health.get("secrets") or []
    if secrets:
        items.append({
            "title": f"疑似敏感信息 {len(secrets)} 处",
            "detail": "、".join(str(s) for s in secrets[:5]),
            "files": [str(s) for s in secrets[:5]],
            "verify": "python tools\\workplan.py --print --no-tests",
            "priority": "P0",
        })

    leaks = health.get("leaks") or []
    if leaks:
        items.append({
            "title": f"源码目录里有产物泄漏 {len(leaks)} 处",
            "detail": "、".join(str(s) for s in leaks[:5]),
            "files": [str(s) for s in leaks[:5]],
            "verify": "git status --porcelain",
            "priority": "P1",
        })

    todos = health.get("todos") or []
    if todos:
        files = sorted({p for p, _, _ in todos})
        items.append({
            "title": f"还有 {len(todos)} 处 TODO/FIXME",
            "detail": "、".join(files[:5]),
            "files": files[:5],
            "verify": "python tools\\workplan.py --print --no-tests",
            "priority": "P2",
        })

    git = health.get("git") or {}
    # dirty 是改动文件数（整数），不是布尔。
    dirty_count = int(git.get("dirty") or 0)
    if dirty_count:
        items.append({
            "title": "工作区有未提交改动",
            "detail": f"{dirty_count} 处改动 / {int(git.get('untracked') or 0)} 个未跟踪文件",
            "files": [],
            "verify": "git status --porcelain",
            "priority": "P2",
        })

    if fast:
        # 不能只返回 []：那会让调用方把「没跑测试」当成「测试没问题」。
        # 用 skipped 明确说明哪一项没判定，其余五项仍然是真跑过的。
        return {
            "items": items,
            "skipped": "本次没跑单元测试（ZT_FAST_HEALTH=1），其余五项已检查",
        }
    return items
