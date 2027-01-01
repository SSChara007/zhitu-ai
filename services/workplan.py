# -*- coding: utf-8 -*-
"""每日工单：并行跑检查器 → 合并成一张行动表 → 渲染 Markdown。

为什么放在 services/ 而不是 tools/：控制台（web/opc.py）要直接调用它；
CLI（tools/workplan.py）只是另一个消费者。检查逻辑只有 tools/checkers/
这一份，CLI 不再自己写第二套。

设计约束：
- 只读仓库与本机数据，零网络、零模型调用；
- 单个检查器抛异常只影响它自己，results[name].error 留原因，其他照常合并；
- 每条行动都必须带 verify（可直接粘贴执行的复现命令）。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tools.checkers import CHECKERS

PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}
DEFAULT_VERIFY = "python -m unittest discover -s tests/unit -t ."
DEFAULT_ROOT = Path(__file__).resolve().parents[1]

# 检查器都是读小文件，4 个并行足够；上限写死避免以后加检查器时开出几十个线程。
MAX_WORKERS = 8


def _checker_name(checker) -> str:
    return str(getattr(checker, "NAME", None) or getattr(checker, "__name__", "checker"))


def _normalize_item(item: dict, checker) -> dict | None:
    """统一 shape：files 一律列表、verify 一律非空、priority 一律合法。"""
    if not isinstance(item, dict):
        return None
    files = item.get("files")
    if files is None:
        files = []
    elif isinstance(files, str):
        files = [files]
    files = [str(path) for path in files if str(path).strip()]

    priority = str(item.get("priority") or getattr(checker, "PRIORITY", "P2")).upper()
    if priority not in PRIORITY_ORDER:
        priority = "P2"

    return {
        "title": str(item.get("title") or "").strip() or "未命名问题",
        "detail": str(item.get("detail") or "").strip(),
        "files": files,
        "verify": str(item.get("verify") or "").strip() or DEFAULT_VERIFY,
        "priority": priority,
        "checker": _checker_name(checker),
        # 允许条目自己给一个更准的来源标签（例：user_reports 的「建议」与「阻塞问题」
        # 共用一个检查器，但工单「来源」那列不能都写成同一个）。
        "checker_title": (
            str(item.get("checker_title") or "").strip()
            or str(getattr(checker, "TITLE", "") or _checker_name(checker))
        ),
    }


def _execute(checker, root: Path) -> tuple[str, dict]:
    """跑一个检查器并计时。异常在这里收敛，绝不让 ThreadPool 的 future 炸到主线程。"""
    name = _checker_name(checker)
    started = time.perf_counter()
    try:
        raw_items = checker.run(root)
        if raw_items is None:
            raw_items = []
        # 检查器可以返回 {"items": [...], "skipped": "原因"}，表示"样本不足，这次没判定"。
        # 这种不能被当成"没问题"——页面要显示"未判定"，否则会给出错误的安心感。
        skipped = ""
        if isinstance(raw_items, dict):
            skipped = str(raw_items.get("skipped") or "")
            raw_items = raw_items.get("items") or []
        if not isinstance(raw_items, list):
            raise TypeError(f"run() 应返回 list 或 dict，实际是 {type(raw_items).__name__}")
        items = [
            normalized
            for normalized in (_normalize_item(item, checker) for item in raw_items)
            if normalized is not None
        ]
        return name, {
            "title": str(getattr(checker, "TITLE", "") or name),
            "ok": True,
            "items": items,
            "skipped": skipped,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001 —— 单个检查器失败不影响其他检查器
        return name, {
            "title": str(getattr(checker, "TITLE", "") or name),
            "ok": False,
            "items": [],
            "skipped": "",
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "error": f"{type(exc).__name__}: {exc}",
        }


def summarize_results(results: dict) -> dict:
    """把检查器结果收敛成一套「能不能说没问题」的判定。

    为什么单独成函数：流水线节点（pipeline_run）与拓扑页（web.opc）都要回答
    同一个问题——这次自查到底判定了几项、错了几项。两处各写一套判断，迟早
    会有一处把 skipped 当绿。返回值只描述事实，不绑定任何展示模板：

    - level=ok 只有「全部跑完、没有跳过、没有出错」才成立；
    - level=warn 表示有检查器因样本不足没判定，不能算通过；
    - level=bad 表示至少一个检查器自己出错了；
    - all_failed 只在整个自查一个结果都没有时也成立——没跑出结果不能当绿。
    """
    valid = {
        str(name): result
        for name, result in (results or {}).items()
        if isinstance(result, dict)
    }
    problems = sum(len(result.get("items") or []) for result in valid.values())
    skipped = [
        {"name": name, "reason": str(result.get("skipped") or "").strip()}
        for name, result in valid.items()
        if result.get("ok") and str(result.get("skipped") or "").strip()
    ]
    failed = [
        {"name": name, "error": str(result.get("error") or "未知错误")}
        for name, result in valid.items()
        if not result.get("ok")
    ]

    all_failed = not valid or len(failed) == len(valid)
    if all_failed:
        detail = "全部检查器出错"
    else:
        parts = []
        if failed:
            parts.append(f"出错 {len(failed)} 个")
        if skipped:
            parts.append(f"未判定 {len(skipped)} 项")
        detail = " · ".join(parts) or "五个检查器正常"

    if not valid:
        level = "idle"
    elif failed:
        level = "bad"
    elif skipped:
        level = "warn"
    else:
        level = "ok"

    return {
        "checker_count": len(valid),
        "problems": problems,
        "skipped": skipped,
        "failed": failed,
        "all_failed": all_failed,
        "level": level,
        "detail": detail,
        # headline 永远不带「无问题」：问题数为 0 也可能是「没判定」，
        # 是否真的没问题要看 detail 里的未判定/出错计数。
        "headline": f"五个检查器 · 问题 {problems} 条",
    }


def sort_items(items: list[dict]) -> list[dict]:
    """P0 → P1 → P2；同级保持传入顺序（= CHECKERS 的声明顺序）。"""
    ordered = sorted(
        enumerate(items),
        key=lambda pair: (PRIORITY_ORDER.get(pair[1].get("priority"), 9), pair[0]),
    )
    result = []
    for index, (_position, item) in enumerate(ordered, 1):
        row = dict(item)
        row["id"] = f"T-{index}"
        result.append(row)
    return result


def run_all(
    root: str | Path | None = None,
    include_health: bool = False,
    intel: dict | None = None,
) -> dict:
    """并行跑全部检查器，返回 {generated_at, results, merged, intel}。

    include_health=True 时额外跑一次「仓库健康」：单元测试、版本一致性、敏感信息、
    产物泄漏、TODO、工作区。它比那五个检查器慢得多（跑测试要好几秒），所以默认不开，
    由控制台的「完整自检」按钮按需触发——既不能让每次启动都等 7 秒，
    也不能让人看着四个绿勾就以为测试跑过了。

    intel 是已经抓好的行业动态（services/intel 的 refresh/cached 结果）。它只被
    原样带进返回值给 Markdown 用，不参与 merged——用户选的是「情报只作参考」，
    行动表不能因为情报多出或少掉一条。
    """
    base = Path(root) if root else DEFAULT_ROOT
    checkers = list(CHECKERS)
    if include_health:
        from tools.checkers import repo_health  # noqa: F401
        checkers.append(repo_health)

    workers = max(1, min(MAX_WORKERS, len(checkers)))

    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_execute, checker, base) for checker in checkers]
        for future in futures:
            name, result = future.result()
            results[name] = result

    merged: list[dict] = []
    for checker in checkers:
        name = _checker_name(checker)
        merged.extend(results.get(name, {}).get("items") or [])

    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "results": results,
        "merged": sort_items(merged),
        "deep": bool(include_health),
        "intel": intel,
    }


# ---------- Markdown 渲染 ----------


def _cell(value) -> str:
    """表格单元格转义：竖线不转义会把表格撕开，换行在 md 表格里不生效。"""
    return str(value or "").replace("|", "\\|").replace("\n", "<br>")


def _health_lines(health: dict) -> list[str]:
    """CLI 才有的一组基线信息；控制台不传 health 时整段省略。"""
    tests = health.get("tests") or {}
    version = health.get("version") or {}
    git = health.get("git") or {}
    if tests.get("error") == "skipped":
        test_line = "未跑（--no-tests）"
    elif tests.get("ok"):
        test_line = f"{tests.get('ran', 0)}/{tests.get('ran', 0)} 通过（{tests.get('seconds', 0):.1f}s）"
    else:
        test_line = f"有失败：{tests.get('failed', 0)} 条（共 {tests.get('ran', 0)}）"

    def mark(ok: bool) -> str:
        return "✅" if ok else "⚠️"

    return [
        "## 健康度",
        "",
        f"- 基线：v{version.get('app') or '?'} · {git.get('branch') or '-'} @ "
        f"{git.get('head') or '-'} · "
        + ("工作区干净" if not git.get("dirty") else f"有 {git.get('dirty')} 处未提交"),
        f"- 源码体积：{health.get('size_mb', 0)} MB",
        "",
        "| 项 | 状态 | 说明 |",
        "|---|---|---|",
        f"| 单元测试 | {mark(bool(tests.get('ok')))} | {test_line} |",
        f"| 版本一致性 | {mark(bool(version.get('consistent')))} | "
        f"config={version.get('app') or '缺失'} / README={version.get('readme') or '缺失'} |",
        f"| 敏感信息 | {mark(not health.get('secrets'))} | {len(health.get('secrets') or [])} 处命中 |",
        f"| 产物泄漏 | {mark(not health.get('leaks'))} | "
        f"{'、'.join(health.get('leaks') or []) or '源码目录干净'} |",
        f"| TODO/FIXME | {mark(not health.get('todos'))} | {len(health.get('todos') or [])} 处 |",
        f"| 工作区 | {mark(not git.get('dirty'))} | {git.get('dirty', 0)} 处改动 / "
        f"{git.get('untracked', 0)} 个未跟踪 |",
        "",
    ]


def _intel_lines(intel) -> list[str]:
    """行业动态只作参考，单独一节、不并入行动表。

    没抓到也要保留这一节并写明「没有抓到」：省略会让人以为这一块不存在，
    而开发者需要知道「今天是没网，还是我漏看了」。

    行业动态**先摆总结好的「今日方向」，链接退到后面当依据**——光列一串链接，
    读者还得自己点开才能知道今天外面是什么风向。方向直接用模型给的 brief；
    模型没成功时明说没有总结，别让人把规则挑的原始条目当结论。
    """
    lines = ["## 行业动态（参考，不产生代码改动）", ""]
    data = intel if isinstance(intel, dict) else {}
    items = data.get("items") or []
    if not items:
        lines.append("（今天没有抓到行业动态）")
        lines.append("")
        return lines

    brief = str(data.get("brief") or "").strip()
    if brief:
        lines.append("**今日方向（模型总结）**：")
        lines.append("")
        lines.append(brief)
        lines.append("")
    else:
        lines.append(
            "（这次模型没有给出「今日方向」总结；下面是按规则挑出的原始条目，不当作结论。）"
        )
        lines.append("")

    theme_counts: dict[str, int] = {}
    for item in items:
        if isinstance(item, dict):
            theme = str(item.get("theme") or "").strip() or "其他"
            theme_counts[theme] = theme_counts.get(theme, 0) + 1
    valid = [item for item in items if isinstance(item, dict)]
    line = f"**依据（{len(valid)} 条）**"
    if theme_counts:
        theme_text = " · ".join(
            f"{name} {count} 条"
            for name, count in sorted(theme_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        )
        line += f"：主题分布 {theme_text}。"
    lines.append(line)
    lines.append("")
    for item in valid:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        link = str(item.get("link") or "").strip()
        # 标题里的 ] 不转义会把 Markdown 链接提前闭合。
        escaped_title = title.replace("]", "\\]")
        label = f"[{escaped_title}]({link})" if link else title
        meta = str(item.get("source") or "").strip()
        why = str(item.get("why") or "").strip()
        suffix = " · ".join(part for part in (meta, why) if part)
        lines.append(f"- {label}" + (f" —— {suffix}" if suffix else ""))
    lines.append("")
    return lines


def _suggestion_lines(run: dict) -> list[str]:
    """行业动态带来的建议（模型提的）——单独一栏、写在情报之后。

    绝不并进「要动手的事」：只有开发者点「写进工单」、反馈池收下并重跑后，
    它才会以「用户建议」的身份进入行动表。
    """
    suggestions = [row for row in (run.get("intel_suggestions") or []) if isinstance(row, dict)]
    error = str(run.get("intel_suggestions_error") or "").strip()
    if not suggestions and not error:
        return []
    lines = ["## 行业动态带来的建议（模型提的，待开发者确认，未进上表）", ""]
    if not suggestions:
        lines += [f"（这次没生成建议：{error}）", ""]
        return lines
    for index, row in enumerate(suggestions, 1):
        why = str(row.get("why") or "—").strip().rstrip("。；;")
        text = f"{index}. **{row.get('title') or '未命名建议'}** —— 依据：{why}"
        files = "、".join(str(f) for f in (row.get("files") or []) if str(f).strip())
        if files:
            text += f"（改哪：{files}）"
        verify = str(row.get("verify") or "").strip()
        if verify:
            text += f"；验证：{verify}"
        lines.append(text)
    lines += [
        "",
        "确认方式：开发者端「每日工单」页点「写进工单」→ 变成反馈池里的一条建议并排队 → 重跑后才会进「要动手的事」。",
        "",
    ]
    return lines


def render_markdown(run: dict) -> str:
    """把 run_all() 的结果渲染成给开发者读的 Markdown 工单。"""
    generated_at = str(run.get("generated_at") or "")
    day = generated_at[:10] or time.strftime("%Y-%m-%d")
    merged = run.get("merged") or []
    results = run.get("results") or {}

    lines = [
        f"# 职途 AI 每日工单（{day}）",
        "",
        f"- 生成时间：{generated_at}",
    ]
    # 同一天多次运行会覆盖同名文件；把 run_id 留在文件头，才能回答
    # 「这份到底是哪一次跑出来的」，而不是只能看修改时间猜。
    run_id = str(run.get("run_id") or "").strip()
    if run_id:
        lines.append(f"- 本次运行：{run_id}")
    p_counts = {"P0": 0, "P1": 0, "P2": 0}
    for item in merged:
        pri = str(item.get("priority") or "")
        if pri in p_counts:
            p_counts[pri] += 1
    skipped_n = sum(
        1
        for result in results.values()
        if result.get("ok") and str(result.get("skipped") or "").strip()
    )
    failed_n = sum(1 for result in results.values() if not result.get("ok"))
    overview = (
        f"- 概况：{len(results)} 个检查器 · 待办 {len(merged)} 条"
        f"（P0 {p_counts['P0']} · P1 {p_counts['P1']} · P2 {p_counts['P2']}）"
    )
    if skipped_n:
        overview += f" · 未判定 {skipped_n} 项"
    if failed_n:
        overview += f" · 出错 {failed_n} 个"
    lines += [
        overview,
        "- 每条都能直接照着做：改哪个文件、怎么自己验证改好了"
        "（建议类会写「待定：先出方案」，不是直接改代码）",
        "",
    ]

    health = run.get("health")
    if isinstance(health, dict):
        lines.extend(_health_lines(health))

    lines += [
        "## 检查器",
        "",
        "| 检查器 | 状态 | 问题数 | 耗时 | 说明 / 错误 |",
        "|---|---|---|---|---|",
    ]
    skipped_checkers: list[tuple[str, str]] = []
    failed_checkers: list[str] = []
    if results:
        for name, result in results.items():
            items = result.get("items") or []
            skipped_reason = str(result.get("skipped") or "").strip()
            if not result.get("ok"):
                status = "❌ 失败"
                failed_checkers.append(name)
                note = _cell(result.get("error")) or "—"
            elif skipped_reason:
                # 没跑成 ≠ 没问题：⊘ 与具体原因必须一起出现，否则读者只会
                # 看到一行「0 个问题」并误以为这一项已经判定过了。
                status = "⊘ 未判定"
                skipped_checkers.append((name, skipped_reason))
                note = _cell(skipped_reason)
            elif items:
                status = "⚠️ 有发现"
                note = "—"
            else:
                status = "✅ 无问题"
                note = "—"
            lines.append(
                f"| {_cell(result.get('title') or name)} | {status} | {len(items)} | "
                f"{result.get('elapsed_ms', 0)} ms | {note} |"
            )
    else:
        lines.append("| （无） | — | 0 | — | — |")

    # 只有条目多于 3 条时，「今日聚焦」才是在帮人挑重点；1~3 条时它和下面的
    # 行动表完全重复（只有 1 条时同一件事写两遍）。
    if len(merged) > 3:
        lines += ["", "## 今日聚焦（前三条）", ""]
        for index, item in enumerate(merged[:3], 1):
            lines.append(
                f"{index}. **[{item.get('priority')}]** {item.get('title')}"
                + (f"　→ {', '.join(item.get('files') or [])}" if item.get("files") else "")
            )

    lines += [
        "",
        "## 要动手的事（按重要性排）",
        "",
        "| # | 先做哪个 | 要做的事 | 改哪个文件 | 怎么自己验证 | 来源 |",
        "|---|---|---|---|---|---|",
    ]
    pri_labels = {"P0": "马上做", "P1": "本周做", "P2": "有空再做"}
    if merged:
        for item in merged:
            action = item.get("title") or ""
            if item.get("detail"):
                action += "<br>" + item["detail"]
            files = "、".join(item.get("files") or []) or "—"
            number = str(item.get("id", "")).replace("T-", "")
            pri = str(item.get("priority") or "")
            pri_text = f"{pri}（{pri_labels[pri]}）" if pri in pri_labels else pri
            lines.append(
                f"| {number} | {pri_text} | "
                f"{_cell(action)} | {_cell(files)} | `{_cell(item.get('verify'))}` | "
                f"{_cell(item.get('checker_title') or item.get('checker'))} |"
            )
    else:
        # 空行动表有三种完全不同的含义，不能一律写成「今天没有必须做的事」：
        # 全绿才是真没事；有跳过说明这次没判定；有出错说明自查本身不完整。
        if failed_checkers:
            empty_text = f"有 {len(failed_checkers)} 个检查器出错，这次的自查不完整，先修检查器本身。"
            if skipped_checkers:
                empty_text += (
                    f"另外有 {len(skipped_checkers)} 项因为数据不足没判定"
                    "（见上表的 ⊘），不要当成\"没问题\"。"
                )
        elif skipped_checkers:
            empty_text = (
                f"这次没有必须做的事，但有 {len(skipped_checkers)} 项因为数据不足没判定"
                "（见上表的 ⊘），不要当成\"没问题\"。"
            )
        else:
            empty_text = "今天没有必须做的事——适合补测试或打磨演示。"
        lines.append(f"| — | — | {empty_text} | — | — | — |")

    # 情报放在行动表之后：先看「要改什么」，再看「外面在发生什么」。
    # 这一节不参与上面的排序，也不会把任何条目升成 P0/P1/P2。
    lines.append("")
    lines.extend(_intel_lines(run.get("intel")))
    lines.extend(_suggestion_lines(run))

    lines += [
        "## 说明",
        "",
        "本工单由 `services/workplan.py` 并行运行 5 个只读检查器生成："
        "`user_reports`（用户反馈）+ `docs_stale` / `slow_calls` / `privacy_wording` / `data_shape`；"
        "它们零网络、零模型调用（用户反馈那项只读本地 JSON）。",
        "行业动态一节由开发者端单独抓取（Google News 中文主题查询 / 牛客 / GitHub，免登录 + 一次摘要模型调用），"
        "只作参考，不产生代码改动。「行业动态带来的建议」由模型基于当天情报与工单现状提出，"
        "也要开发者确认（写进工单）后才会进入行动表。CLI 入口是 `python tools/workplan.py`。",
        "",
    ]
    # 结尾再列一次未判定的检查器：表格里的 ⊘ 可能被跳过，这一行是
    # 「今天哪些项不能当结论」的最后一道提醒。
    if skipped_checkers:
        joined = "、".join(f"{name}（{reason}）" for name, reason in skipped_checkers)
        lines.append(f"未判定：{joined}")
        lines.append("")
    return "\n".join(lines)
