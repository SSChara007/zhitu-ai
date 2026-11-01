# -*- coding: utf-8 -*-
"""隐私表述绝对化：文案说「不出本机」，正文其实会发给模型。

项目红线是「本地优先，但不是离线」：简历 / JD / 作答正文会发送给用户配置的
模型接口。因此「仅在本地处理」这类话一旦出现在模板或 README，就是在误导用户。
「不会上传」「数据不出本机」允许保留的唯一场景是只修饰 API Key / 本机历史
记录——那几样确实不上传。
"""
from pathlib import Path

from .common import read_text, rel, verify_command

NAME = "privacy_wording"
TITLE = "隐私表述绝对化"
PRIORITY = "P1"

_TARGETS = ("templates", "services/export.py", "README.md", "README.zh-CN.md")
_TEXT_SUFFIXES = {".html", ".htm", ".md", ".js", ".css", ".py", ".txt"}

_BAD_PHRASES = ("仅在本地处理", "数据不出本机", "不会上传")

# 只修饰 Key / 历史记录时可以放行（README 与页面里都有这种合法用法）。
_KEY_OR_HISTORY = ("key", "config.json", "历史", "复盘", "history.json", "记录")


def _iter_files(root: Path):
    for target in _TARGETS:
        path = root / target
        if path.is_file():
            yield path
        elif path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file():
                    yield child


# 这些词出现时，句子的主语通常不是「简历/JD 正文」，不构成误导：
#   - 导入/合并/统计/备份：说的是本地文件操作
#   - 例外/除了/但：句子本身已经交代了反例，不是绝对化表述
_CONTEXT_WORDS = ("导入", "合并", "统计", "备份", "本机文件", "例外", "除了", "但")


def _is_exempt(phrase: str, line: str) -> bool:
    if phrase == "仅在本地处理":
        return False  # 这句永远不行：它描述的正是「正文没离开本机」
    lowered = line.lower()
    if any(word in lowered for word in _KEY_OR_HISTORY):
        return True
    return any(word in line for word in _CONTEXT_WORDS)


def run(root: Path) -> list[dict]:
    root = Path(root)
    items: list[dict] = []

    for path in _iter_files(root):
        if path.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        text = read_text(path)
        hits = []
        for lineno, line in enumerate(text.splitlines(), 1):
            for phrase in _BAD_PHRASES:
                if phrase in line and not _is_exempt(phrase, line):
                    snippet = " ".join(line.strip().split())[:120]
                    hits.append(f"第 {lineno} 行「{phrase}」：{snippet}")
        if not hits:
            continue

        file_label = rel(path, root)
        items.append(
            {
                "title": f"隐私表述绝对化（{len(hits)} 处）",
                "detail": (
                    f"{file_label}："
                    + "；".join(hits)
                    + "。应改成「本地优先，正文会发送给你配置的模型」。"
                ),
                "files": [file_label],
                "verify": verify_command(NAME),
            }
        )

    return items
