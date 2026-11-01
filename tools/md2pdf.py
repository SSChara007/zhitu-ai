# -*- coding: utf-8 -*-
"""把 Markdown 文档渲染成 PDF（reportlab + 系统中文字体）。

为什么自己写：项目里的对外文档（作品介绍 / 设计方案 / 操作手册）都是 Markdown 维护的，
但提交给大赛的是 PDF。每次改完 md 都要重导一次，手工导出容易出现"md 改了、PDF 没改"
的错位——这种错位在评委眼里就是材料不一致。

支持：# / ## / ### 标题、段落、**粗体**、`行内代码`、- 与 1. 列表、> 引用、
``` 代码块、| 表格 |、--- 分隔线；会自动剥掉封面用的 <div>/<br> 这类 HTML 标签。

用法：
    python tools/md2pdf.py 输入.md 输出.pdf
    python tools/md2pdf.py doc1.md doc2.md          # 同名输出 .pdf
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    PageTemplate,
    Paragraph,
    Preformatted,
    Spacer,
    Table,
    TableStyle,
)

FONT_DIR = Path(r"C:\Windows\Fonts")
BODY_FONT = "MSYH"
BOLD_FONT = "MSYH-Bold"
MONO_FONT = "Consolas"

INK = colors.HexColor("#1a1a1a")
HEAD = colors.HexColor("#1F3864")
SUBHEAD = colors.HexColor("#2E5496")
MUTED = colors.HexColor("#5b6577")
LINE = colors.HexColor("#c9d0dd")
CODE_BG = colors.HexColor("#f2f4f8")


def register_fonts() -> None:
    """注册中文字体；缺字体直接报错，别静默退化成方块。"""
    pdfmetrics.registerFont(TTFont(BODY_FONT, str(FONT_DIR / "msyh.ttc"), subfontIndex=0))
    pdfmetrics.registerFont(TTFont(BOLD_FONT, str(FONT_DIR / "msyhbd.ttc"), subfontIndex=0))
    pdfmetrics.registerFont(TTFont(MONO_FONT, str(FONT_DIR / "consola.ttf")))
    pdfmetrics.registerFontFamily(BODY_FONT, normal=BODY_FONT, bold=BOLD_FONT, italic=BODY_FONT, boldItalic=BOLD_FONT)


def styles() -> dict[str, ParagraphStyle]:
    base = dict(fontName=BODY_FONT, textColor=INK, wordWrap="CJK")
    body = dict(fontName=BODY_FONT, wordWrap="CJK")
    return {
        "title": ParagraphStyle("title", fontSize=22, leading=30, alignment=1, spaceAfter=6,
                                fontName=BOLD_FONT, textColor=HEAD),
        "h1": ParagraphStyle("h1", fontSize=17, leading=24, spaceBefore=16, spaceAfter=8,
                             fontName=BOLD_FONT, textColor=HEAD),
        "h2": ParagraphStyle("h2", fontSize=13.5, leading=20, spaceBefore=12, spaceAfter=6,
                             fontName=BOLD_FONT, textColor=SUBHEAD),
        "h3": ParagraphStyle("h3", fontSize=11.5, leading=18, spaceBefore=10, spaceAfter=4,
                             fontName=BOLD_FONT, textColor=INK),
        "body": ParagraphStyle("body", fontSize=10.5, leading=17.5, spaceAfter=4, **base),
        "bullet": ParagraphStyle("bullet", fontSize=10.5, leading=17, leftIndent=14, bulletIndent=4,
                                 spaceAfter=2, **base),
        "quote": ParagraphStyle("quote", fontSize=10, leading=16, leftIndent=12,
                                spaceBefore=2, spaceAfter=4, textColor=MUTED, **body),
        "code": ParagraphStyle("code", fontName=MONO_FONT, fontSize=8.4, leading=12, textColor=INK),
        "cell": ParagraphStyle("cell", fontSize=8.6, leading=13, **base),
        "cellhead": ParagraphStyle("cellhead", fontSize=9, leading=13, fontName=BOLD_FONT,
                                   textColor=colors.white),
    }


INLINE_CODE = re.compile(r"`([^`]+)`")
_PLACEHOLDER = "\x00{}\x00"


CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 雅黑没有 emoji 字形，直接排版会变成空白方块（pypdf 读出来是 NUL）。
# 这些图标出现在标题和表格里，删掉不影响信息，比留一排空洞强。
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]"
)


def _strip_emoji(text: str) -> str:
    if not text:
        return text
    cleaned = EMOJI_RE.sub("", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"([「『（(])\s+", r"\1", cleaned)  # 图标删掉后留下的前导空格
    cleaned = re.sub(r"\s+([」』）)])", r"\1", cleaned)
    return cleaned


def _code_font(text: str) -> str:
    """等宽字体 Consolas 没有中文字形，含中文的代码必须换回雅黑，否则渲染成空白。"""
    return BODY_FONT if CJK_RE.search(text or "") else MONO_FONT


def _inline(text: str) -> str:
    """把行内 markdown 转成 reportlab 能吃的标记。

    顺序很关键：先抽出 `行内代码` 存成占位符，再处理 **粗体**，最后把占位符换回
    <font>。否则「粗体里套代码」会生成交叉标签（<b><font>…</b></font>），
    reportlab 直接抛 Parse error，整份文档都导不出来。
    """
    text = html.escape(text, quote=False)
    text = _strip_emoji(text)

    codes: list[str] = []

    def stash(match: re.Match) -> str:
        codes.append(match.group(1))
        return _PLACEHOLDER.format(len(codes) - 1)

    text = INLINE_CODE.sub(stash, text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = text.replace("**", "")  # 落单的粗体标记，留着会变成乱码星号
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"\1", text)  # 中文斜体不好看，直接去标记

    for idx, code in enumerate(codes):
        text = text.replace(
            _PLACEHOLDER.format(idx),
            f'<font name="{_code_font(code)}" size="9">{code}</font>',
        )

    # 最后兜一层：标签必须成对，否则 reportlab 会整份失败
    for tag in ("b", "font"):
        if text.count(f"<{tag}") != text.count(f"</{tag}>"):
            text = re.sub(rf"</?{tag}[^>]*>", "", text)
    return text


HTML_TAG = re.compile(r"</?(div|br|p|span|table|tr|td|th)[^>]*>", re.I)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def parse_blocks(md: str) -> list[tuple[str, object]]:
    """把 markdown 切成块：(kind, payload)。"""
    md = HTML_COMMENT.sub("", md)
    lines = md.splitlines()
    blocks: list[tuple[str, object]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            i += 1
            code: list[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            blocks.append(("code", "\n".join(code)))
            continue

        if stripped.startswith("|") and stripped.count("|") >= 2:
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                blocks.append(("table", rows))
            continue

        if re.fullmatch(r"-{3,}", stripped):
            blocks.append(("hr", None))
            i += 1
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            blocks.append((f"h{min(len(m.group(1)), 3)}", m.group(2).strip()))
            i += 1
            continue

        if stripped.startswith(">"):
            quote: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip().lstrip(">").strip())
                i += 1
            blocks.append(("quote", " ".join(quote)))
            continue

        m = re.match(r"^([-*+])\s+(.*)$", stripped)
        if m:
            blocks.append(("bullet", m.group(2).strip()))
            i += 1
            continue

        m = re.match(r"^(\d+)[.)]\s+(.*)$", stripped)
        if m:
            blocks.append(("ordered", (m.group(1), m.group(2).strip())))
            i += 1
            continue

        if not stripped or HTML_TAG.sub("", stripped).strip() == "":
            i += 1
            continue

        para: list[str] = []
        while i < len(lines):
            cur = lines[i].strip()
            if (not cur or cur.startswith(("#", "|", ">", "```"))
                    or re.match(r"^([-*+]|\d+[.)])\s+", cur) or re.fullmatch(r"-{3,}", cur)):
                break
            para.append(HTML_TAG.sub("", lines[i]).strip())
            i += 1
        if para:
            blocks.append(("para", " ".join(para)))
    return blocks


def build_table(rows: list[list[str]], st: dict, width: float) -> Table:
    """按列数均分宽度，首行做表头。"""
    ncols = max(len(r) for r in rows)
    rows = [r + [""] * (ncols - len(r)) for r in rows]
    data = []
    for ri, row in enumerate(rows):
        style = st["cellhead"] if ri == 0 else st["cell"]
        data.append([Paragraph(_inline(c), style) for c in row])
    col_w = width / ncols
    table = Table(data, colWidths=[col_w] * ncols, repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), HEAD),
                ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f7f9fc")]),
            ]
        )
    )
    return table


class NumberedCanvas(Canvas):
    """两遍渲染：最后一次统一写页脚，才能显示「第 X / Y 页」。"""

    label = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved = []

    def showPage(self):
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved)
        for state in self._saved:
            self.__dict__.update(state)
            self.setFont(BODY_FONT, 8)
            self.setFillColor(MUTED)
            self.drawString(20 * mm, 12 * mm, type(self).label)
            self.drawRightString(A4[0] - 20 * mm, 12 * mm, f"第 {self._pageNumber} / {total} 页")
            super().showPage()
        super().save()


def render(md_path: Path, pdf_path: Path, title: str = "") -> int:
    register_fonts()
    st = styles()
    frame_w = A4[0] - 2 * 20 * mm
    NumberedCanvas.label = title or md_path.stem

    doc = BaseDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title or md_path.stem,
        author="职途AI",
    )

    doc.addPageTemplates([PageTemplate(id="main", frames=[Frame(20 * mm, 18 * mm, frame_w,
                                                               A4[1] - 36 * mm, id="f")])])

    story = []

    def para(text: str, style) -> Paragraph:
        """单段落失败不要整份文档陪葬：降级成纯文本。"""
        try:
            return Paragraph(_inline(text), style)
        except Exception:
            return Paragraph(html.escape(text, quote=False), style)

    for kind, payload in parse_blocks(md_path.read_text(encoding="utf-8")):
        if kind == "title":
            story.append(para(str(payload), st["title"]))
        elif kind == "h1":
            story.append(para(str(payload), st["h1"]))
        elif kind == "h2":
            story.append(para(str(payload), st["h2"]))
        elif kind == "h3":
            story.append(para(str(payload), st["h3"]))
        elif kind == "para":
            story.append(para(str(payload), st["body"]))
        elif kind == "bullet":
            story.append(para(str(payload), st["bullet"]))
        elif kind == "ordered":
            num, text = payload
            story.append(para(f"{num}. {text}", st["bullet"]))
        elif kind == "quote":
            story.append(para(str(payload), st["quote"]))
        elif kind == "hr":
            story.append(Spacer(1, 4))
            story.append(HRFlowable(width="100%", thickness=0.6, color=LINE))
            story.append(Spacer(1, 4))
        elif kind == "code":
            code_text = _strip_emoji(str(payload))
            style = st["code"] if not CJK_RE.search(code_text) else ParagraphStyle(
                "code_cjk", fontName=BODY_FONT, fontSize=8.6, leading=13, textColor=INK
            )
            pre = Preformatted(code_text, style)
            box = Table([[pre]], colWidths=[frame_w - 8])
            box.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), CODE_BG),
                ("BOX", (0, 0), (-1, -1), 0.4, LINE),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(Spacer(1, 3))
            story.append(box)
            story.append(Spacer(1, 5))
        elif kind == "table":
            story.append(Spacer(1, 3))
            story.append(build_table(payload, st, frame_w))
            story.append(Spacer(1, 6))

    doc.build(story, canvasmaker=NumberedCanvas)
    return doc.page


def main(argv: list[str]) -> int:
    if len(argv) < 1:
        print("用法: python tools/md2pdf.py 输入.md [输出.pdf]")
        return 2
    src = Path(argv[0]).resolve()
    out = Path(argv[1]).resolve() if len(argv) > 1 else src.with_suffix(".pdf")
    pages = render(src, out)
    print(f"{src.name} -> {out.name}  {pages} 页  {out.stat().st_size // 1024}KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
