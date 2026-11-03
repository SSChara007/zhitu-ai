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

# ---------- 中文字体解析（reportlab PDF 必需；找不到就回退，中文可能乱码但不会崩） ----------
_font_name = None


def _register_cjk_font():
    """注册一个系统中文字体到 reportlab，供 PDF 输出使用。返回 (fontName, success)。"""
    global _font_name
    if _font_name:
        return _font_name, True
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    # 常见中文字体路径（Windows / 常见 Linux Dist）
    candidates = [
        os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "simsun.ttc"),
        os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "msyh.ttc"),
        os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "msyh.ttf"),
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    for path in candidates:
        base = os.path.basename(path)
        try:
            if os.path.exists(path):
                name = "ZT" + base.split(".")[0]
                pdfmetrics.registerFont(TTFont(name, path))
                _font_name = name
                return name, True
        except Exception:
            continue
    # 全无则回退默认字体（中文会以方框/乱码呈现，但至少不抛错）
    _font_name = "Helvetica"
    return _font_name, False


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
    """将纯文本（含换行）导出为 .docx 字节。"""
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.add_heading(title, level=1)
    for line in (text or "").split("\n"):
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
    """将纯文本导出为 PDF 字节（reportlab + CJK 字体）。"""
    from reportlab.lib import pagesizes
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
    )

    font_name, _ok = _register_cjk_font()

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
        title=title,
    )
    story = [Paragraph(title, head), Spacer(1, 6)]
    for line in (text or "").split("\n"):
        s = line.rstrip()
        if not s.strip():
            story.append(Spacer(1, 8))
        else:
            # 转义 & 等 XML 特殊字符，避免 reportlab 段落解析报错
            safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            story.append(Paragraph(safe, body))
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
