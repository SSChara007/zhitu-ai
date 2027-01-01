# -*- coding: utf-8 -*-
"""文档过时：README 里写的测试规模/文件名与仓库实际对不上。

为什么盯着测试数：README 的「31 files / 335 tests」是读者判断项目成熟度的
第一眼数字；它过期以后不会报错，只会慢慢把所有人带偏（本次实际已是 390 条）。
只扫 README 两份，不扫 docs/ 里的历史记录——HANDOFF/RELEASE 里出现旧数字
是「当时的快照」，误报会把整张工单变成噪音。
"""
import re
from pathlib import Path

from .common import read_text, verify_command

NAME = "docs_stale"
TITLE = "文档过时"
PRIORITY = "P1"

_DOC_FILES = ("README.md", "README.zh-CN.md")

# 匹配「31 files / 335 tests」「31 个测试文件 / 335 条用例」「31 个 unit 文件 / 335 条」。
_COUNT_PAIR = re.compile(
    r"(?P<files>\d+)\s*"
    r"(?:(?:个\s*)?(?:unit\s*)?(?:测试)?文件|(?:(?:test|unit)\s+)?files?)"
    r"\s*[/、,，]\s*"
    r"(?P<tests>\d+)\s*"
    r"(?:条(?:用例|测试)?|(?:test|unit)s?|tests?)",
    re.IGNORECASE,
)

# 明确已被删除/迁走的模块。只认这份短名单，不做「引用的路径不存在就报」——
# README 里大量运行时路径（config.json、history.json）本来就不在仓库里。
_DELETED_FILES = ("routes_main.py", "routes_dev.py")


def _actual_counts(root: Path) -> tuple[int, int]:
    """实际测试文件数与用例数（静态数 def test_，不跑测试）。"""
    files = sorted((root / "tests" / "unit").glob("test_*.py"))
    tests = sum(
        len(re.findall(r"(?m)^\s*def test_", read_text(path))) for path in files
    )
    return len(files), tests


def run(root: Path) -> list[dict]:
    root = Path(root)
    actual_files, actual_tests = _actual_counts(root)
    items: list[dict] = []

    for name in _DOC_FILES:
        path = root / name
        if not path.is_file():
            continue
        text = read_text(path)

        mentioned = {
            (int(match.group("files")), int(match.group("tests")))
            for match in _COUNT_PAIR.finditer(text)
        }
        stale = sorted(
            pair for pair in mentioned if pair != (actual_files, actual_tests)
        )
        if stale:
            written = "、".join(
                f"{files} 个文件 / {tests} 条" for files, tests in stale
            )
            items.append(
                {
                    "title": f"{name} 引用的测试规模与仓库实际不符",
                    "detail": (
                        f"{name} 写的是 {written}，实际是 "
                        f"{actual_files} 个文件 / {actual_tests} 条用例。"
                        "改文档或补测试，二者必须对得上。"
                    ),
                    "files": [name],
                    "verify": "python -m unittest discover -s tests/unit -t .  # 数出真实条数后与文档对照",
                }
            )

        dead_hits = []
        for lineno, line in enumerate(text.splitlines(), 1):
            for dead in _DELETED_FILES:
                if dead in line:
                    dead_hits.append(f"{dead}（第 {lineno} 行）")
        if dead_hits:
            items.append(
                {
                    "title": f"{name} 引用了已删除的文件",
                    "detail": f"{name} 仍提到：" + "、".join(dead_hits),
                    "files": [name],
                    "verify": f"grep -n \"routes_main\" {name}  # 应为空",
                }
            )

    items.extend(_arch_table_issues(root))
    return items


_ARCH_ROW = re.compile(r"^\| `([^`]+)` \| (\d+) \|", re.M)


def _arch_table_issues(root: Path) -> list[dict]:
    """ARCHITECTURE 模块表的「行数」列与实测总行数对不上。"""
    path = root / "docs" / "ARCHITECTURE.md"
    if not path.is_file():
        return []
    text = read_text(path)
    stale = []
    for rel, written in _ARCH_ROW.findall(text):
        parts = [x.strip() for x in rel.split(" / ")]
        missing = [x for x in parts if not (root / x).is_file()]
        if missing:
            stale.append(f"{rel}（文件不存在：{'、'.join(missing)}）")
            continue
        actual = sum(
            len(read_text(root / x).splitlines()) for x in parts
        )
        if int(written) != actual:
            stale.append(f"{rel} 写 {written}，实际 {actual}")
    if not stale:
        return []
    return [{
        "title": "docs/ARCHITECTURE.md 模块表的行数与实测总行数不符",
        "detail": "共 {} 处：{}".format(
            len(stale), "；".join(stale[:6]) + ("；…" if len(stale) > 6 else "")
        ),
        "files": ["docs/ARCHITECTURE.md"],
        "verify": "python -c \"from tools.checkers import docs_stale; print(docs_stale.run('.'))\"",
    }]
