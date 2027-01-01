# -*- coding: utf-8 -*-
"""结果导出模块（v3.0 反馈4）：AI 优化稿 + 面试评估报告 → Word / PDF。

设计：
- 只读会话、不调模型（对齐「只读回溯不重复调模型」原则）。
- Word 输出复用已装的 python-docx（与 resume_parser 同库）。
- PDF 输出用 reportlab + 系统 CJK 字体（SimSun/微软雅黑，findfont 兜底），
  不打包字体 → 单文件 exe 体积与打包风险可控。
- 文件名用 ASCII（避免浏览器下载中文名乱码），如需中文名由路由层 Content-Disposition 处理。
"""
import io
import os
import re

# XML 1.0 不允许的控制字符（保留 \n\t）。python-docx 遇到 NUL 直接抛 ValueError，
# reportlab 也会把无法映射的码位写成 NUL；导出前统一清掉，用户至少能拿到文件。
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# PDF 里几个常用装饰符号在宋体中没有字形（导出报告会用到 ◘ ✓ ✗），
# 换成同义且可显示的字符，避免每次都触发“省略了 N 个字符”的说明。
_PDF_FALLBACKS = {"◘": "•", "✓": "√", "✗": "×"}


def _clean_text(text: str) -> str:
    """清洗导出文本：去掉 XML 非法控制字符，统一换行；只保留 \\n\\t。"""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", normalized)


# ---------- 中文字体解析（reportlab PDF 必需；找不到就回退，中文可能乱码但不会崩） ----------
_font_name = None
_font_status = None

# 缺字体时导出页/启动日志里用的白话提示（导出 PDF 之前就告诉用户，别等拿到方块才知道）。
PDF_FONT_MISSING_HINT = (
    "这台电脑没有找到中文字体：导出的 PDF 里中文会显示不出来。"
    "建议先点「下载 Word」（.docx 最稳）；想导出 PDF，请先安装中文字体（如宋体或微软雅黑）后重启程序再试。"
)


def _font_candidates():
    """(显示名, 路径)：Windows / Linux 常见中文字体 + macOS 系统字体。"""
    win = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts")
    return [
        ("宋体", os.path.join(win, "simsun.ttc")),
        ("微软雅黑", os.path.join(win, "msyh.ttc")),
        ("微软雅黑", os.path.join(win, "msyh.ttf")),
        ("Droid Sans Fallback", "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"),
        ("Noto Sans CJK", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ("文泉驿正黑", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ("苹方", "/System/Library/Fonts/PingFang.ttc"),
        ("华文黑体", "/System/Library/Fonts/STHeiti Light.ttc"),
    ]


def cjk_font_status(force: bool = False) -> dict:
    """探测本机有没有能给 PDF 画中文的字体（结果缓存，force=True 重新探测）。

    返回 {"ok": bool, "label": 字体显示名或空, "path": 路径或空}。
    启动时调用一次（app.py），导出页渲染时也用它的 ok 决定要不要给白话提示。
    """
    global _font_name, _font_status
    if _font_status is not None and not force:
        return _font_status
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for label, path in _font_candidates():
        try:
            if not os.path.exists(path):
                continue
            name = "ZT" + os.path.basename(path).split(".")[0]
            if _font_name != name:
                pdfmetrics.registerFont(TTFont(name, path))
            _font_name = name
            _font_status = {"ok": True, "label": label, "path": path}
            return _font_status
        except Exception:
            continue
    _font_status = {"ok": False, "label": "", "path": ""}
    return _font_status


def _register_cjk_font():
    """注册一个系统中文字体到 reportlab，供 PDF 输出使用。返回 (fontName, success)。"""
    global _font_name
    status = cjk_font_status()
    if status["ok"] and _font_name:
        return _font_name, True
    # 全无则回退默认字体（中文会以方框/乱码呈现，但至少不抛错）；导出页另有提示。
    _font_name = "Helvetica"
    return _font_name, False


def _font_char_supported(font_name: str):
    """返回一个判断「当前 PDF 字体能否画出该字符」的函数。

    TTFont 的 face.charToGlyph 是 reportlab 解析出的码位 → 字形表。
    拿不到字形表时（例如 Helvetica 兜底）只放行 ASCII，至少不会把
    未知码位原样写进 PDF 变成 NUL。
    """
    try:
        from reportlab.pdfbase import pdfmetrics

        face = pdfmetrics.getFont(font_name).face
        cmap = getattr(face, "charToGlyph", None)
        if isinstance(cmap, dict):
            return lambda ch: ord(ch) in cmap
    except Exception:
        pass
    return lambda ch: 0x20 <= ord(ch) <= 0x7E


def _filter_unrenderable(text: str, font_name: str) -> tuple[str, int]:
    """去掉当前字体画不出的字符，返回 (过滤后文本, 省略字符数)。

    常见装饰符号先做同义替换（宋体有这些字形），其余无法显示的字符
    直接省略并计数——缺少字形时 reportlab 会写出 NUL，比省略更糟。
    """
    supported = _font_char_supported(font_name)
    out = []
    omitted = 0
    for ch in text:
        if ch in ("\n", "\t"):
            out.append(ch)
            continue
        fallback = _PDF_FALLBACKS.get(ch)
        if fallback and supported(fallback):
            out.append(fallback)
            continue
        if supported(ch):
            out.append(ch)
        else:
            omitted += 1
    return "".join(out), omitted


# ---------- 纯文本 → 段落列表（按空行分词块，供 docx/pdf 排布） ----------
def _split_blocks(text: str):
    blocks = []
    for para in (text or "").split("\n"):
        s = para.strip()
        if s:
            blocks.append(s)
        else:
            blocks.append("")
    return blocks


# ---------- Word（.docx）输出 ----------
def text_to_docx(text: str, title: str = "文档") -> bytes:
    """将纯文本（含换行）导出为 .docx 字节。

    控制字符（\\x00、\\x0b、\\x1f…）会让 python-docx 的 XML 序列化直接失败，
    所以正文和标题都先清洗；\\n\\t 保留，排版不受影响。
    """
    from docx import Document
    from docx.shared import Pt

    clean_title = _clean_text(title)
    doc = Document()
    # 默认属性会暴露“python-docx”：作者/标题换成产品名与报告标题。
    props = doc.core_properties
    props.title = clean_title
    props.author = "职途AI"
    props.last_modified_by = "职途AI"
    props.subject = clean_title
    props.comments = ""
    doc.add_heading(clean_title, level=1)
    for line in _clean_text(text).split("\n"):
        s = line.rstrip()
        if not s.strip():
            doc.add_paragraph("")
        else:
            p = doc.add_paragraph(s)
            p.paragraph_format.space_after = Pt(6)
    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.read()


# ---------- PDF 输出 ----------
def text_to_pdf(text: str, title: str = "文档") -> bytes:
    """将纯文本导出为 PDF 字节（reportlab + CJK 字体）。

    当前字体没有字形的字符（emoji、阿拉伯文等）会在 reportlab 里变成 NUL，
    这里提前过滤，并在文末用一行说明省略了多少个——用户至少知道内容不完整，
    而不是拿到一份缺字却毫无提示的文件。
    """
    from reportlab.lib import pagesizes
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
    )

    font_name, _ok = _register_cjk_font()
    clean_title, omitted = _filter_unrenderable(_clean_text(title), font_name)
    body_text, body_omitted = _filter_unrenderable(_clean_text(text), font_name)
    omitted += body_omitted

    body = ParagraphStyle(
        name="body",
        fontName=font_name,
        fontSize=11,
        leading=16,
        spaceAfter=6,
        wordWrap="CJK",  # 中文按字折行，避免溢出
    )
    head = ParagraphStyle(
        name="head",
        fontName=font_name,
        fontSize=16,
        leading=22,
        spaceAfter=12,
        textColor="#2563eb",
    )

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=pagesizes.A4,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        title=clean_title,
        author="职途AI",
        creator="职途AI",
        producer="职途AI",
        subject=clean_title,
    )
    story = [Paragraph(clean_title, head), Spacer(1, 6)]
    for line in body_text.split("\n"):
        s = line.rstrip()
        if not s.strip():
            story.append(Spacer(1, 8))
        else:
            # 转义 & 等 XML 特殊字符，避免 reportlab 段落解析报错
            safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            story.append(Paragraph(safe, body))
    if omitted:
        story.append(Spacer(1, 10))
        story.append(Paragraph(f"（导出时省略了 {omitted} 个无法显示的字符）", body))
    doc.build(story)
    buf.seek(0)
    return buf.read()


# ---------- 面试评估报告 → 结构化纯文本（供 docx/pdf 共用） ----------
def report_to_text(report: dict, questions: list | None = None) -> str:
    """把评估报告 dict 转成适合排版/导出的纯文本。

    questions 传进来时，逐题段落用「题干」而不是内部题号——导出的文件是要拿给
    用户（甚至面试官）看的，只写 q1/q2 等于没告诉读者这题问的是什么。
    """
    by_id = {}
    for q in questions or []:
        if isinstance(q, dict) and q.get("id"):
            by_id[str(q.get("id"))] = str(q.get("q") or "")
    # 标题交给 text_to_docx/title= 渲染，这里再写一遍会在导出文件里重复出现。
    lines = []
    lines.append(f"综合评分：{report.get('overall_score', '—')} / 100")
    lines.append("")
    summary = report.get("summary") or ""
    if summary:
        lines.append("【总体评价】")
        lines.append(str(summary))
        lines.append("")
    for p in report.get("per_question") or []:
        if not isinstance(p, dict):
            continue
        qid = str(p.get("id", ""))
        stem = by_id.get(qid) or str(p.get("q") or "")
        score = p.get("score")
        score_txt = "—" if score is None or score == "" else score
        if stem:
            lines.append(f"◘ 第 {len([l for l in lines if l.startswith(chr(0x25D8))]) + 1} 题：{stem}")
            lines.append(f"  得分：{score_txt} 分")
        else:
            # 找不到题干时退回题号，至少还能对回原文
            lines.append(f"◘ {qid}  {score_txt} 分")
        if p.get("comment"):
            lines.append("  点评：" + str(p.get("comment")))
        for st in p.get("strengths") or []:
            lines.append("  ✓ " + str(st))
        for wk in p.get("weaknesses") or []:
            lines.append("  ✗ " + str(wk))
        if p.get("model_answer"):
            lines.append("  [满分示范] " + str(p.get("model_answer")))
        lines.append("")
    expr = report.get("expression")
    if expr:
        lines.append("【表达能力】")
        lines.append(str(expr))
        lines.append("")
    for k, label in (
        ("logic_issues", "逻辑可以补强的地方"),
        ("professional_advice", "专业建议"),
        ("improvement_plan", "提升方向"),
    ):
        v = report.get(k)
        if isinstance(v, list):
            if v:
                lines.append(f"【{label}】")
                for it in v:
                    lines.append(" · " + str(it))
                lines.append("")
        elif v:
            lines.append(f"【{label}】")
            lines.append(str(v))
            lines.append("")
    lines.append("")
    lines.append("（本报告由 AI 生成，仅供参考，请人工复核后再投递。）")
    # 导出文件会被拷走单独传阅，必须和页面横幅口径一致：只承诺「本地运行」，
    # 不能写成「数据只在本地」——简历/JD 正文确实会发给用户配置的 AI 服务。
    lines.append(
        "职途AI：本地运行 · 简历与 JD 正文会发送给你配置的 AI 服务做分析，"
        "未做脱敏 · AI 生成内容仅供参考，请人工复核"
    )
    return "\n".join(lines)
