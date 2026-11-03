# -*- coding: utf-8 -*-
"""仓库驱动工单生成器（OPC 流水线 · 本地版）。

每天跑一次，把这个仓库的**真实状态**变成一份可执行的工单：

    python tools/workplan.py                # 生成 opc_reports/workplan_YYYYMMDD.md
    python tools/workplan.py --print        # 只打印，不写文件
    python tools/workplan.py --no-tests     # 跳过跑测试（约 1 秒，默认会跑）

和旧版（2026-09 那套抓 RSS 新闻的 Agent 流水线）的区别：
旧版输入是「行业新闻」，产出的是"加个薪资谈判话术"这类泛建议；
本版输入是「测试结果 / 版本一致性 / 产物泄漏 / 未勾选清单 / TODO」，
产出的是"哪个文件、怎么验收"——决赛冲刺阶段只认这种。

设计约束：
- 零网络、零模型调用、零新增依赖：只用标准库，跑一次 1-2 秒。
- 只读仓库，不改任何文件（除了写自己的工单）。
- 每条行动都带「落点文件 + 验收方式」，能直接派活。
"""
from __future__ import annotations

import argparse
import re
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

# 以 `python tools/workplan.py` 运行时，sys.path[0] 是 tools/ 而不是仓库根，
# 直接 import services 会失败。先把自己所在仓库的根目录补进去。
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import services.workplan as workplan_service  # noqa: E402

# ---------- 常量 ----------

PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}

# RELEASE.md 各章未勾选项映射到优先级：合规/测试/打包是 P0，观感是 P1，发布动作是 P2
SECTION_PRIORITY = {
    "一": "P0",  # 版本与代码
    "二": "P0",  # 测试
    "三": "P1",  # README 与截图
    "四": "P0",  # 打包
    "五": "P0",  # 合规与许可
    "六": "P2",  # 发布动作
    "七": "P2",  # 发布后
}

SKIP_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    "node_modules",
    "licenses",
    "opc_reports",
    "docs",
    "examples",
}

TODO_SUFFIXES = {".py", ".html", ".js", ".css"}

SECRET_RE = re.compile(r"sk-[0-9A-Za-z]{20,}")
APP_VERSION_RE = re.compile(r'APP_VERSION\s*=\s*"([^"]+)"')
BADGE_RE = re.compile(r"version-(\d+\.\d+\.\d+)-")
# 必须是注释里的 TODO，避免把文档/字符串里"提到 TODO"当成待办
TODO_RE = re.compile(r"(?:^|[\s(])(?:#|//|<!--|/\*)\s*(TODO|FIXME|XXX)\b")


# ---------- 读文件 ----------


def read_text(path: Path) -> str:
    """读 UTF-8 文本；读不到就返回空串（工单不该因为一个文件挂掉）。"""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _child_env() -> dict:
    """给子进程的环境：把开发者端开关摘掉。

    真实踩过的坑：从控制台点「完整自检」时，子进程继承了 ZT_DEV/ZT_DEMO，
    于是测试套件在开发者端环境下又触发一次自检，递归跑到 300 秒超时，
    最后报出一句"单元测试没有全过（0 条里失败 0 条）"——测试其实根本没跑起来。
    """
    env = dict(os.environ)
    for key in ("ZT_DEV", "ZT_DEMO", "ZT_FAST_HEALTH"):
        env.pop(key, None)
    # 子进程跑测试时禁止再触发完整自检（防止任何形式的递归）
    env["ZT_FAST_HEALTH"] = "1"
    return env


def _run(cmd: list[str], cwd: Path, timeout: int = 60) -> subprocess.CompletedProcess:
    """跑子进程并强制 UTF-8 解码。

    Windows 上 subprocess(text=True) 默认按系统 locale（中文系统是 GBK）解码，
    而 git / unittest 的输出是 UTF-8，会直接抛 UnicodeDecodeError 把后台线程搞挂。
    """
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_child_env(),
    )


# ---------- 各项检查 ----------


def parse_app_version(root: Path) -> str:
    """config.py 里的 APP_VERSION。"""
    text = read_text(root / "config.py")
    m = APP_VERSION_RE.search(text)
    return m.group(1) if m else ""


def parse_readme_version(root: Path) -> str:
    """README 版本徽章里的版本号。"""
    text = read_text(root / "README.md")
    m = BADGE_RE.search(text)
    return m.group(1) if m else ""


def check_version(root: Path) -> dict:
    """版本号是否只有一个来源（config 与 README 徽章一致）。"""
    app = parse_app_version(root)
    readme = parse_readme_version(root)
    footer_ok = "{{ app_version }}" in read_text(root / "templates" / "base.html")
    consistent = bool(app) and app == readme and footer_ok
    return {"app": app, "readme": readme, "footer_ok": footer_ok, "consistent": consistent}


def release_items(root: Path) -> list[dict]:
    """解析 docs/RELEASE.md 的勾选项，返回未完成项（含所在章节）。"""
    text = read_text(root / "docs" / "RELEASE.md")
    items: list[dict] = []
    section = ""
    for line in text.splitlines():
        head = re.match(r"^##\s+([一二三四五六七八九十]+)、\s*(.+)$", line.strip())
        if head:
            section = head.group(1)
            continue
        m = re.match(r"^-\s+\[( |x|X)\]\s+(.+)$", line.strip())
        if m:
            items.append(
                {
                    "section": section,
                    "checked": m.group(1).lower() == "x",
                    "text": m.group(2).strip(),
                }
            )
    return items


def handoff_next_items(root: Path) -> list[str]:
    """docs/HANDOFF.md「七、下一步候选」里的条目（去掉序号与加粗）。"""
    text = read_text(root / "docs" / "HANDOFF.md")
    items: list[str] = []
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = "下一步候选" in stripped
            continue
        if not in_section:
            continue
        m = re.match(r"^\d+\.\s+(.+)$", stripped)
        if m:
            item = re.sub(r"\*\*(.+?)\*\*", r"\1", m.group(1)).strip()
            items.append(item)
    return items


def find_todos(root: Path) -> list[tuple[str, int, str]]:
    """扫 TODO / FIXME / XXX，返回 (相对路径, 行号, 内容)。"""
    found: list[tuple[str, int, str]] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TODO_SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            if TODO_RE.search(line):
                found.append((str(path.relative_to(root)).replace("\\", "/"), lineno, line.strip()[:120]))
    return found


def scan_secrets(root: Path) -> list[str]:
    """在版本控制内的文件里找硬编码 API Key。优先用 git ls-files。"""
    files: list[Path] = []
    try:
        out = _run(["git", "ls-files"], root)
        if out.returncode == 0 and out.stdout.strip():
            files = [root / rel for rel in out.stdout.splitlines()]
    except (OSError, subprocess.SubprocessError):
        files = []

    if not files:
        files = [p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts]

    hits: list[str] = []
    for path in files:
        try:
            if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if SECRET_RE.search(line):
                hits.append(f"{path.relative_to(root)}:{lineno}")
    return hits


def artifact_leaks(root: Path) -> list[str]:
    """源码目录里不该出现的打包产物。"""
    leaks = [name for name in ("dist", "build") if (root / name).exists()]
    leaks += [p.name for p in root.glob("*.zip")]
    return leaks


def git_state(root: Path) -> dict:
    """当前分支 / HEAD / 是否干净 / 未跟踪文件数。"""
    def run(*args: str) -> str:
        try:
            out = _run(["git", *args], root)
            return out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    porcelain = run("status", "--porcelain")
    lines = [ln for ln in porcelain.splitlines() if ln.strip()]
    return {
        "branch": run("rev-parse", "--abbrev-ref", "HEAD") or "-",
        "head": run("rev-parse", "--short", "HEAD") or "-",
        "dirty": len(lines),
        "untracked": len([ln for ln in lines if ln.startswith("??")]),
    }


def source_size_mb(root: Path) -> float:
    """源码目录体积（不含 .git / __pycache__ / 产物）。"""
    total = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).parts
        if ".git" in rel or "__pycache__" in rel or ".venv" in rel:
            continue
        try:
            total += path.stat().st_size
        except OSError:
            continue
    return round(total / (1024 * 1024), 1)


def run_unit_tests(root: Path, timeout: int = 300) -> dict:
    """跑一遍单元测试，返回 {ok, ran, failed, seconds, error}。"""
    try:
        out = _run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests/unit", "-t", "."],
            root,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "ran": 0, "failed": 0, "seconds": 0.0, "error": str(exc)}

    combined = f"{out.stdout}\n{out.stderr}"
    ran = re.search(r"^Ran (\d+) tests?", combined, re.MULTILINE)
    seconds = re.search(r"in ([\d.]+)s", combined)
    failed_match = re.search(r"FAILED \((.*)\)", combined)
    ok = bool(re.search(r"^OK", combined, re.MULTILINE))

    failed = 0
    if failed_match:
        failed = sum(int(n) for n in re.findall(r"=(\d+)", failed_match.group(1)))

    error = ""
    if not ok:
        if failed_match:
            error = failed_match.group(0)
        elif not ran:
            # 一条都没跑：多半是子进程没起来/超时，不能报成"测试失败"
            error = "测试没能跑起来（子进程未返回结果）；" + combined[-300:]
        else:
            error = combined[-400:]

    return {
        "ok": ok,
        "ran": int(ran.group(1)) if ran else 0,
        "failed": failed,
        "seconds": float(seconds.group(1)) if seconds else 0.0,
        "error": error,
    }


def collect_health(root: Path, with_tests: bool = True) -> dict:
    """把所有信号收成一个 dict。"""
    tests = run_unit_tests(root) if with_tests else {"ok": True, "ran": 0, "failed": 0, "seconds": 0.0, "error": "skipped"}
    return {
        "tests": tests,
        "version": check_version(root),
        "secrets": scan_secrets(root),
        "leaks": artifact_leaks(root),
        "todos": find_todos(root),
        "git": git_state(root),
        "size_mb": source_size_mb(root),
    }


# ---------- 把信号变成行动 ----------


def build_actions(health: dict, release: list[dict], next_items: list[str]) -> list[dict]:
    """按「先修会让人放弃的，再做让人惊喜的」排序，产出行动清单。"""
    actions: list[dict] = []

    def add(priority: str, action: str, target: str, verify: str) -> None:
        actions.append(
            {"priority": priority, "action": action, "target": target, "verify": verify, "status": "⬜ 待办"}
        )

    tests = health["tests"]
    if not tests["ok"] and tests.get("error") != "skipped":
        add("P0", f"修掉失败的用例（{tests['failed'] or '?'} 条）", "tests/unit/", f"全套 {tests['ran']} 条全过")
    if health["secrets"]:
        add("P0", f"移除硬编码密钥（{len(health['secrets'])} 处）", "、".join(health["secrets"][:3]), "grep sk- 无输出")
    if health["leaks"]:
        add("P0", "把打包产物移出源码目录", "、".join(health["leaks"]), "源码目录 < 20MB")
    if not health["version"]["consistent"]:
        v = health["version"]
        add(
            "P0",
            f"统一版本号（config={v['app'] or '缺失'} / README={v['readme'] or '缺失'} / 页脚占位={v['footer_ok']}）",
            "config.py、README.md、templates/base.html",
            "三处一致",
        )

    # 发布清单：P0 章节优先，最多 4 条，避免工单变成 30 行没人看
    p0_items = [i for i in release if not i["checked"] and SECTION_PRIORITY.get(i["section"], "P2") == "P0"]
    for item in p0_items[:4]:
        add("P0", item["text"], "docs/RELEASE.md", "该项勾选完成")

    p1_items = [i for i in release if not i["checked"] and SECTION_PRIORITY.get(i["section"], "P2") == "P1"]
    for item in p1_items[:2]:
        add("P1", item["text"], "docs/RELEASE.md", "该项勾选完成")

    for item in next_items[:3]:
        add("P1", item, "docs/HANDOFF.md 第七节", "该条完成后从候选里删掉")

    if health["todos"]:
        files = sorted({p for p, _, _ in health["todos"]})
        add("P2", f"清掉 {len(health['todos'])} 处 TODO/FIXME", "、".join(files[:3]), "扫描结果归零")

    if health["git"]["dirty"]:
        add("P2", f"提交或还原 {health['git']['dirty']} 处未提交改动", "git status", "工作区干净")

    actions = dedupe(actions)
    actions.sort(key=lambda a: PRIORITY_ORDER.get(a["priority"], 9))
    for idx, item in enumerate(actions, 1):
        item["id"] = f"T-{idx}"
    return actions


# ---------- 收敛：去重 / 聚焦 / 临近截止 ----------


def _shingles(text: str) -> set[str]:
    """中文没有空格，用 2-gram 做相似度；顺带把英文单词也塞进去。"""
    clean = re.sub(r"[^\w\u4e00-\u9fff]+", "", text or "")
    grams = {clean[i : i + 2] for i in range(len(clean) - 1)}
    grams.update(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_.-]{2,}", text or ""))
    return grams


def _similar(a: str, b: str, threshold: float = 0.22) -> bool:
    """两条行动是不是在说同一件事。

    纯字符 2-gram 相似度对"换了说法的同一件事"不够灵敏（RELEASE.md 写"截图与界面一致"，
    HANDOFF 写"重拍首页截图"，字面差很远但明明是同一件活），所以额外加几条同义规则。
    """
    # 同义规则：都在说首页截图
    if ("截图" in a and "截图" in b) and (
        ("首页" in a or "home" in a.lower()) and ("首页" in b or "home" in b.lower())
    ):
        return True

    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return False
    return len(sa & sb) / len(sa | sb) >= threshold


def dedupe(actions: list[dict]) -> list[dict]:
    """相似行动只留一条：保留优先级更高（或更早出现）的那条。"""
    kept: list[dict] = []
    for action in actions:
        dup = next((k for k in kept if _similar(k["action"], action["action"])), None)
        if dup is None:
            kept.append(action)
            continue
        if PRIORITY_ORDER.get(action["priority"], 9) < PRIORITY_ORDER.get(dup["priority"], 9):
            dup.update(action)
    return kept


def apply_deadline(actions: list[dict], days_left: int) -> list[dict]:
    """临近截止时，把"发布流程"类往后放，把"演示相关"类提前。

    决赛前一周还在纠结打 tag / 写 Release 说明是典型的错配：
    演示跑不起来的损失，远大于 tag 打得晚。
    """
    if days_left is None or days_left > 7:
        return actions

    release_like = ("tag", "release", "github", "发布后", "上传 exe")
    demo_like = ("演示", "主流程", "截图", "问答", "彩排")

    for action in actions:
        text = action["action"].lower()
        if any(k in text for k in release_like):
            action["priority"] = "P2"
        elif any(k in text for k in demo_like):
            action["priority"] = "P0"
    return actions


def pick_focus(actions: list[dict], limit: int = 3) -> list[dict]:
    """今天只做这三件。

    发布流程类（打 tag / 写 Release / 上传 exe）不算"今天该干的活"——
    它们要么等最终包，要么十分钟能收尾，塞进聚焦只会挤掉真正要打磨的东西。
    """
    mechanics = ("git tag", "release", "上传 exe", "发布后")
    preferred = [a for a in actions if not any(k in a["action"].lower() for k in mechanics)]
    return (preferred or actions)[:limit]


# ---------- 渲染 ----------


def _mark(ok: bool) -> str:
    return "✅" if ok else "⚠️"


def _resort(actions: list[dict]) -> list[dict]:
    """重排并重新编号（优先级被 deadline 规则改过之后要用）。"""
    actions.sort(key=lambda a: PRIORITY_ORDER.get(a["priority"], 9))
    for idx, item in enumerate(actions, 1):
        item["id"] = f"T-{idx}"
    return actions


def render(
    health: dict,
    actions: list[dict],
    today: date | None = None,
    days_left: int | None = None,
) -> str:
    """把健康度 + 行动清单渲染成 markdown 工单。"""
    day = (today or date.today()).isoformat()
    tests = health["tests"]
    git = health["git"]
    version = health["version"]

    if tests.get("error") == "skipped":
        test_line = "未跑（--no-tests）"
    elif tests["ok"]:
        test_line = f"{tests['ran']}/{tests['ran']} 通过（{tests['seconds']:.1f}s）"
    else:
        test_line = f"有失败：{tests['failed']} 条（共 {tests['ran']}）"

    lines = [
        f"# 职途 AI 今日工单（{day}）",
        "",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M}",
        f"- 基线：v{version['app'] or '?'} · {git['branch']} @ {git['head']} · "
        + ("工作区干净" if not git["dirty"] else f"有 {git['dirty']} 处未提交"),
        f"- 测试：{test_line}",
        f"- 源码体积：{health['size_mb']} MB",
        "",
        "## 健康度",
        "",
        "| 项 | 状态 | 说明 |",
        "|---|---|---|",
        f"| 单元测试 | {_mark(tests['ok'])} | {test_line} |",
        f"| 版本一致性 | {_mark(version['consistent'])} | config={version['app'] or '缺失'} / README={version['readme'] or '缺失'} |",
        f"| 敏感信息 | {_mark(not health['secrets'])} | {len(health['secrets'])} 处命中 |",
        f"| 产物泄漏 | {_mark(not health['leaks'])} | {'、'.join(health['leaks']) or '源码目录干净'} |",
        f"| TODO/FIXME | {_mark(not health['todos'])} | {len(health['todos'])} 处 |",
        f"| 工作区 | {_mark(not git['dirty'])} | {git['dirty']} 处改动 / {git['untracked']} 个未跟踪 |",
        "",
    ]

    if actions:
        focus = pick_focus(actions)
        lines += ["## 今日聚焦（做完这三件就算没白过）", ""]
        for i, a in enumerate(focus, 1):
            lines.append(f"{i}. **[{a['priority']}]** {a['action']}　→ {a['target']}")
        lines += ["", "## 全部待办（按优先级）", ""]

    if days_left is not None:
        lines.append(f"> 距离截止还有 {days_left} 天：发布流程类已自动降级，演示相关类优先。")
        lines.append("")

    if actions:
        lines += ["| # | 优先级 | 行动 | 落点文件 | 验收方式 | 状态 |", "|---|---|---|---|---|---|"]
        for a in actions:
            lines.append(
                f"| {a['id'][2:]} | {a['priority']} | {a['action']} | {a['target']} | {a['verify']} | {a['status']} |"
            )
    else:
        lines.append("今天没有必须做的事——适合补测试或打磨演示。")

    lines += [
        "",
        "## 说明",
        "",
        "本工单由 `tools/workplan.py` 从仓库真实状态生成：零网络、零模型调用、只读不改文件。",
        "完成后把对应行状态改成 ✅，并在当天收尾提交里体现。",
        "",
    ]
    return "\n".join(lines)


# ---------- 入口 ----------


def _legacy_verify(action: dict) -> str:
    """把旧行动清单的「验收语」换成一条可直接执行的命令。

    旧清单的 verify 是「工作区干净」这类人读验收标准；并进新工单后，
    这一列必须能粘贴执行（与四个检查器的输出保持同一口径）。
    """
    target = str(action.get("target") or "")
    if target == "git status":
        return "git status --porcelain"
    if target == "tests/unit/":
        return "python -m unittest discover -s tests/unit -t ."
    # 其余是发布清单/后续候选：重跑工单本身就能确认它是否还在。
    return "python tools/workplan.py --no-tests --print"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从仓库真实状态生成今日工单")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent), help="仓库根目录")
    parser.add_argument("--print", dest="to_stdout", action="store_true", help="只打印，不写文件")
    parser.add_argument("--no-tests", action="store_true", help="跳过跑测试")
    parser.add_argument("--deadline", default="", help="截止日期 YYYY-MM-DD，临近时自动调整优先级")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()

    # 新检查器（文档/性能/隐私/数据形状）由 services 并行跑；CLI 不再复制任何
    # 检查逻辑，只负责把旧有的仓库健康项并进同一张行动表。
    run = workplan_service.run_all(root)

    health = collect_health(root, with_tests=not args.no_tests)
    actions = build_actions(health, release_items(root), handoff_next_items(root))

    days_left = None
    if args.deadline:
        try:
            days_left = (date.fromisoformat(args.deadline) - date.today()).days
            actions = _resort(apply_deadline(actions, days_left))
        except ValueError:
            print(f"跳过 --deadline（日期格式不对）: {args.deadline}")

    legacy_items = [
        {
            "title": action["action"],
            # 人读验收标准移到 detail，verify 一列只放可执行命令。
            "detail": f"验收：{action['verify']}" if action.get("verify") else "",
            "files": [action["target"]],
            "verify": _legacy_verify(action),
            "priority": action["priority"],
            "checker": "repo_health",
            "checker_title": "仓库健康检查",
        }
        for action in actions
    ]
    run["merged"].extend(legacy_items)
    run["merged"] = workplan_service.sort_items(run["merged"])
    run["results"]["repo_health"] = {
        "title": "仓库健康检查",
        "ok": True,
        "items": legacy_items,
        "elapsed_ms": 0,
        "error": "",
    }
    run["health"] = health

    text = workplan_service.render_markdown(run)

    if args.to_stdout:
        print(text)
        return 0

    out_dir = root / "opc_reports"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"workplan_{date.today():%Y%m%d}.md"
    out_path.write_text(text, encoding="utf-8")

    merged = run["merged"]
    counts = {p: sum(1 for a in merged if a["priority"] == p) for p in ("P0", "P1", "P2")}
    print(f"已生成 {out_path}")
    print(f"行动 {len(merged)} 条：P0={counts['P0']} P1={counts['P1']} P2={counts['P2']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
