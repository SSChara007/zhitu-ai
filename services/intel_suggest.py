# -*- coding: utf-8 -*-
"""行业动态 → 产品建议（模型提的，待开发者确认）。

作者确认过的边界（见 HANDOFF 第 39 条）：
- 建议单独一栏，**不会自动进「要动手的事」**；开发者点「写进工单」后才变成
  反馈池里的一条建议并排队，重跑后才会出现在行动表里；
- 只依据今天的情报 + 今天的工单现状，不臆造情报里没有的事实；
- 模型失败 / 无 Key / JSON 不合法、演示模式，都返回空 + 原因，不抛异常——
  建议是参考项，不能把流水线的 ticket 节点带崩；
- 每天一份快照：`opc_reports/intel_suggestions.json`（带 date，跨天自动失效）。
"""
from __future__ import annotations

import os
import time

import config
import llm
from store import jsonfile, paths as store_paths

MAX_SUGGESTIONS = 3
FILE_NAME = "intel_suggestions.json"


def _path() -> str:
    return os.path.join(store_paths.reports_dir(), FILE_NAME)


def _today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def _prompt(intel: dict, run: dict) -> tuple[str, str]:
    brief = str(intel.get("brief") or "").strip()
    items = [
        item
        for item in (intel.get("items") or [])
        if isinstance(item, dict) and str(item.get("title") or "").strip()
    ]
    lines = []
    for index, item in enumerate(items[:10], 1):
        lines.append(
            "%d. [%s] %s —— %s"
            % (
                index,
                str(item.get("theme") or "").strip() or "其他",
                str(item.get("title") or "").strip(),
                str(item.get("why") or "").strip(),
            )
        )
    merged = [item for item in (run.get("merged") or []) if isinstance(item, dict)]
    todo = "；".join(
        "[%s] %s" % (item.get("priority") or "", item.get("title") or "")
        for item in merged[:10]
    ) or "（今天 0 条待办）"
    system = (
        "你是职途 AI 的产品迭代顾问。根据今天的求职情报和今天的工单现状，"
        "给开发者 2~3 条可以落地的小改动建议（产品 / 文案 / 内容 / 体验类）。"
        "只能引用给到的情报内容，不要编造新闻、数字或链接。"
        "每条建议写清：一句标题、依据（必须引用给到的哪条情报）、大概改哪个文件、怎么验证。"
        "改哪个文件不确定就给空数组；不要给“改流水线 / 改检查器 / 自动执行”这类内部工具建议。"
        "只输出 JSON："
        '{"suggestions":[{"title":"…","why":"…","files":["templates/xxx.html"],"verify":"…"}]}'
    )
    user = (
        "今日方向：\n"
        + (brief or "（模型没给方向）")
        + "\n\n今日情报：\n"
        + ("\n".join(lines) or "（没有条目）")
        + "\n\n今天的工单现状（要动手的事）：\n"
        + todo
        + "\n\n请给 %d 条以内的建议，只输出 JSON。" % MAX_SUGGESTIONS
    )
    return system, user


def _coerce(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    title = " ".join(str(entry.get("title") or "").split())[:80]
    why = " ".join(str(entry.get("why") or "").split())[:300]
    if not title or not why:
        return None
    files = entry.get("files") or []
    if isinstance(files, str):
        files = [files]
    files = [str(item).strip() for item in files if str(item).strip()][:4]
    verify = " ".join(str(entry.get("verify") or "").split())[:200]
    return {"title": title, "why": why, "files": files, "verify": verify}


def generate(intel, run) -> tuple[list[dict], str]:
    """(suggestions, error)。永远不会抛——调用方是流水线的 ticket 节点。"""
    if getattr(config, "DEMO_MODE", False):
        return [], ""
    data = intel if isinstance(intel, dict) else {}
    items = [
        item
        for item in (data.get("items") or [])
        if isinstance(item, dict) and str(item.get("title") or "").strip()
    ]
    if not items:
        return [], "今天没有可用的行业动态"

    system, user = _prompt(data, run if isinstance(run, dict) else {})
    try:
        raw = llm.chat(system, user, json_mode=True, max_tokens=1200, temperature=0.4)
    except llm.LLMError as exc:
        kind = getattr(exc, "kind", "error")
        return [], f"{kind}: {exc}"
    except Exception as exc:  # noqa: BLE001 —— 模型层任何异常都降级
        return [], f"{type(exc).__name__}: {exc}"

    parsed = llm.extract_json(raw)
    entries = parsed.get("suggestions") if isinstance(parsed, dict) else None
    if not isinstance(entries, list):
        return [], "模型返回的不是可解析的 JSON"

    suggestions: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        row = _coerce(entry)
        if row is None or row["title"] in seen:
            continue
        seen.add(row["title"])
        suggestions.append(row)
        if len(suggestions) >= MAX_SUGGESTIONS:
            break
    if not suggestions:
        return [], "模型没有给出可用的建议"
    return suggestions, ""


def save(suggestions: list[dict], error: str = "", now: float | None = None) -> str | None:
    """写今天的建议快照；写盘失败返回 None（不能把流水线带崩）。"""
    stamp = time.time() if now is None else now
    payload = {
        "date": _today(stamp),
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp)),
        "suggestions": [row for row in (suggestions or []) if isinstance(row, dict)],
        "error": str(error or ""),
    }
    try:
        jsonfile.write_json_atomic(_path(), payload)
    except Exception:  # noqa: BLE001 —— 建议是参考项，写不进去不影响工单
        return None
    return _path()


def current(now: float | None = None) -> dict | None:
    """今天存下的建议；不是今天的返回 None。"""
    try:
        data = jsonfile.read_json(_path(), None)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("date") or "") != _today(now):
        return None
    suggestions = [row for row in (data.get("suggestions") or []) if isinstance(row, dict)]
    return {
        "at": str(data.get("at") or ""),
        "suggestions": suggestions,
        "error": str(data.get("error") or ""),
    }


def accept(index: int, now: float | None = None) -> dict | None:
    """把第 index 条从今天的待确认列表里拿走并返回它；调用方负责写进反馈池。"""
    try:
        data = jsonfile.read_json(_path(), None)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or str(data.get("date") or "") != _today(now):
        return None
    rows = [row for row in (data.get("suggestions") or []) if isinstance(row, dict)]
    if index < 0 or index >= len(rows):
        return None
    row = rows.pop(index)
    data["suggestions"] = rows
    try:
        jsonfile.write_json_atomic(_path(), data)
    except Exception:  # noqa: BLE001
        return None
    return row


def clear() -> None:
    """删掉今天的快照（测试/清理用）。"""
    try:
        os.remove(_path())
    except OSError:
        pass
