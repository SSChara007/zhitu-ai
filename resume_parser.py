# -*- coding: utf-8 -*-
"""简历文本提取：PDF / Word / 纯文本 → 纯文本，或直接粘贴文本 → 清洗。

v3.0 输入管线加固（2026-09-28，用户反馈轮迭代 1）：
- 解析失败按原因分类（扫描件/加密/损坏/空白），路由层据此给出可操作的中文提示；
- 输入边界常量（文件大小 / 文本长度硬上限）下沉在此，同步/异步双路径共用同一守卫。
"""
import re

# ---------- 输入边界（路由层据此守卫，双路径同用） ----------
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 上传文件大小硬上限 20MB
MAX_RESUME_CHARS = 50000             # 简历文本长度硬上限（超过直接拒绝并提示精简）
MIN_RESUME_CHARS = 20                # 简历文本长度下限：几个字多半是没粘全
MIN_JD_CHARS = 20                    # JD 同理；过短的 JD 匹配出来也没意义
MAX_JD_CHARS = 50000                 # JD 粘贴长度硬上限（与简历一致）
SERVICE_INPUT_LIMIT = 20000          # 服务侧 LLM 输入截断点：单正文型任务（extract/diagnose）；超过则向用户明示截取提示
RESUME_JOINT_LIMIT = 15000           # 联查型任务（匹配/面试题/优化）的简历截断点
JD_JOINT_LIMIT = 8000                # 联查型任务（匹配/面试题/优化）的 JD 截断点
_SCAN_MIN_TEXT = 20                  # 提取字符数低于此值判定「无文字层」


class ParseError(Exception):
    """PDF/Word 解析失败（按原因分类）。kind: scanned / encrypted / empty / corrupt。"""

    def __init__(self, message: str, kind: str = "corrupt"):
        super().__init__(message)
        self.kind = kind


def trunc_note(text_len: int, kind: str = "resume") -> str:
    """超过截断点时生成对用户可见的「截取提示」；未超过返回空串。

    以前只有超过 20000 字才提示，但匹配/出题/优化实际在 15000 字（简历）
    和 8000 字（JD）就截断了：15000-20000 之间这段，用户以为全文都被看到，
    尾部其实已经被丢掉，且没有任何提示。kind 用来区分是简历还是 JD。
    """
    if text_len > SERVICE_INPUT_LIMIT:
        return (
            f"提示：内容较长（{text_len} 字），AI 分析时将自动截取前 "
            f"{SERVICE_INPUT_LIMIT} 字。请把最核心的信息写在前面；如需完整分析请精简内容。"
        )
    if kind == "jd" and text_len > JD_JOINT_LIMIT:
        return (
            f"提示：JD 较长（{text_len} 字），岗位匹配与出题只读前 {JD_JOINT_LIMIT} 字。"
            "请把最关键的职责与要求写在前面。"
        )
    if kind != "jd" and text_len > RESUME_JOINT_LIMIT:
        return (
            f"提示：简历较长（{text_len} 字），岗位匹配与优化只读前 {RESUME_JOINT_LIMIT} 字；"
            "出题读前 1600 字。请把最想被问到的经历放在前面。"
        )
    return ""


# ---------- PDF 提取 ----------

def extract_pdf_text(pdf_bytes: bytes) -> str:
    """从 PDF 字节流提取纯文本（内存处理，零临时文件）。返回清洗后的文本。

    失败分类（抛 ParseError，路由层转成用户可理解提示）：
    - scanned   扫描版/图片型（无文字层）→ 引导粘贴或示例
    - encrypted 加密/损坏，pdfplumber 打不开
    - empty     空白 PDF，无可提取文字
    """
    import io

    import pdfplumber

    has_image = False
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            pages = []
            for page in pdf.pages:
                pages.append(page.extract_text() or "")
                if getattr(page, "images", None):
                    has_image = True
    except Exception as e:
        raise ParseError(
            "PDF 已加密或已损坏，无法读取内容。请另存为未加密 PDF，或直接粘贴简历文本。",
            kind="encrypted",
        ) from e
    raw = clean_text("\n".join(pages))
    if len(raw) < _SCAN_MIN_TEXT:
        # 提取结果接近空白：绝大多数是扫描版/图片型 PDF（无文字层），少数是空白文档。
        # 对求职用户来说，给出「扫描版引导粘贴」远比报「文件损坏」有用。
        if has_image or not raw.strip():
            raise ParseError(
                "这个 PDF 没有可提取的文字层（可能是扫描版/图片型简历）。为避免识别错误，"
                "请直接粘贴简历文本，或点击「填入示例简历」快速体验。",
                kind="scanned",
            )
        raise ParseError(
            "未能从 PDF 中提取到文字：文件可能损坏或内容为空。请换用粘贴文本的方式上传简历。",
            kind="empty",
        )
    return raw


def extract_docx_text(docx_bytes: bytes) -> str:
    """从 Word .docx 字节流提取纯文本（段落 + 表格）。返回清洗后的文本。

    失败分类：corrupt（损坏/版本不兼容）、empty（空文档）。
    """
    import io

    from docx import Document  # python-docx

    try:
        doc = Document(io.BytesIO(docx_bytes))
    except Exception as e:
        raise ParseError(
            "Word 文件已损坏或版本不兼容，无法读取。请另存为 .docx 后重试，或直接粘贴文本。",
            kind="corrupt",
        ) from e
    parts = [p.text for p in doc.paragraphs]
    # 表格内容通常承载简历关键信息（如技能/教育），按行并入
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            parts.append(" | ".join([c for c in cells if c]))
    raw = clean_text("\n".join(parts))
    if not raw.strip():
        raise ParseError(
            "未能从 Word 文件中提取到文字：文件可能为空。请换用粘贴文本的方式上传简历。",
            kind="empty",
        )
    return raw


def extract_txt_text(txt_bytes: bytes) -> str:
    """从 .txt 字节流解码纯文本（UTF-8 优先，兼容中文 Windows 的 GB18030）。

    项目自带样例就是 .txt；用户从记事本另存的文件在中文 Windows 上常见 GBK/GB18030。
    两种都解不出来时给一句人话，而不是抛 UnicodeDecodeError 的 traceback。
    """
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            raw = clean_text(txt_bytes.decode(encoding))
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ParseError(
            "这个文件读不出来，可能是编码问题，试试另存为 UTF-8 后重新上传。",
            kind="corrupt",
        )
    if not raw.strip():
        raise ParseError(
            "未能从文本文件中提取到文字：文件可能为空。请换用粘贴文本的方式上传简历。",
            kind="empty",
        )
    return raw


# ---------- 文本清洗 ----------

def clean_text(text: str) -> str:
    """清理 OCR/PDF 常见噪声：多余空白、全角空格、孤立法行等。"""
    if not text:
        return ""
    # 横向制表符 / 全角空格与普通空格统一
    text = text.replace("　", " ").replace("\t", " ")
    # 连续空行压缩为一个换行
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 去除每行首尾空白（保留内部空格，避免破坏中文）
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    # 去除行内前导空格（PDF 排版常见缩进噪声）
    text = re.sub(r"^ +", "", text, flags=re.M)
    # 孤立法行清理（只有数字/序号/无意义符号的行）保持段间结构
    text = re.sub(r"^[・•·\-–—\d（）()\s]{1,6}$", "", text, flags=re.M)
    # 再次压缩空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
