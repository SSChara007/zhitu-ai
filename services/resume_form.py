# -*- coding: utf-8 -*-
"""表单输入 → 简历正文 / JD 文本：同步路由与异步 runner 共用同一套解析。

为什么单独抽出来：同一件事曾经有同步、异步两套实现——同步路由做对了，异步
runner 只抄了一半，于是「改完简历点保存」和「上传 JD 文件」在异步路径上静默
失效。输入格式的统一解析只应有一份，路由只负责把异常转成页面提示。
"""

# JD 文件只支持 PDF / Word（与同步路由 /jd/match 的历史行为保持一致）。
_JD_EXTS = (".pdf", ".docx")


class JDParseError(Exception):
    """JD 文件输入错误：类型/空文件/超限/解析失败。

    消息本身已经是可直接展示给用户的中文，调用方只需要决定用 flash 还是
    LLMError 承载，不必再按异常类型拼文案。
    """


def _getlist(form, key: str) -> list[str]:
    """取重复字段的全部值。

    同步路由拿到的是 Werkzeug MultiDict（有 getlist）；异步任务里若有人传普通
    dict，则兼容「值本身是 list」的写法，避免多行教育/经历只保留第一行。
    """
    if hasattr(form, "getlist"):
        return list(form.getlist(key))
    value = form.get(key, [])
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value] if value else []


def assemble_resume_text(form) -> str:
    """把逐字段表单组装成与 format_plain 完全一致的整段简历文本。

    逻辑从 web/resume.py 的 resume_update 原样搬出：resume_view 的「保存并去
    诊断」提交的是 name/phone/.../edu_*[]/exp_*[]/proj_*[]/skills[]/summary，
    不是整段 resume_text。只要有一个基本信息字段，就以逐字段内容为准
    （整段 textarea 只是兼容入口）；所有字段都为空时返回空串，由调用方决定
    是否回退到 resume_text。
    """
    form = form or {}
    fields = [
        ("name", "姓名"),
        ("phone", "电话"),
        ("email", "邮箱"),
        ("school", "学校"),
        ("major", "专业"),
        ("degree", "学历"),
        ("graduation_year", "毕业年份"),
    ]
    field_vals = {key: (form.get(key) or "").strip() for key, _ in fields}
    if not any(field_vals.values()):
        return ""

    # 逐字段组装，完整镜像 format_plain 的结构，避免丢掉教育/实习/技能。
    lines = []
    basic = [f"{label}：{field_vals[key]}" for key, label in fields if field_vals[key]]
    if basic:
        lines += ["【基本信息】"] + basic + [""]

    def _section(title, keys):
        # keys: 逐行字段名后缀；同一行各字段用下标对齐（与 template 的 [] 名一致）
        vals = [_getlist(form, k + "[]") for k in keys]
        n = max((len(v) for v in vals), default=0)
        built = []
        for i in range(n):
            parts = []
            for k_vals in vals:
                if i < len(k_vals) and k_vals[i].strip():
                    parts.append(k_vals[i].strip())
            if parts:
                built.append(" | ".join(parts))
        if built:
            lines.append(f"【{title}】")
            lines.extend(built)   # 用 extend 而非 +=：避免嵌套函数内被当作局部变量
            lines.append("")

    _section("教育背景", ["edu_time", "edu_school", "edu_major"])
    _section("实习经历", ["exp_time", "exp_org", "exp_role", "exp_detail"])
    _section("项目经历", ["proj_time", "proj_name", "proj_role", "proj_detail"])

    skills = [s.strip() for s in _getlist(form, "skills[]")]
    skills = [s for s in skills if s]
    if skills:
        lines.append("【技能】")
        lines.append("、".join(skills))
        lines.append("")

    summary = (form.get("summary") or "").strip()
    if summary:
        lines.append("【自我评价】")
        lines.append(summary)
        lines.append("")

    return "\n".join(lines)


def _filename_of(file_storage) -> str:
    """从 FileStorage 或异步 files 描述字典里取文件名（统一小写判断扩展名）。"""
    name = getattr(file_storage, "filename", None)
    if name is None and isinstance(file_storage, dict):
        name = file_storage.get("name") or file_storage.get("filename")
    return (name or "").lower()


def parse_jd_upload(file_storage, raw_bytes_reader) -> str:
    """把上传的 JD 文件解析成纯文本。

    为什么延后读取字节：同步路径传 FileStorage + f.read，异步路径传后台线程
    持有的内存描述 {name, data} + lambda。把「扩展名 → 空文件 → 大小 → 解析」
    全部收在这里，才能保证两条路径对同一份文件给出完全一致的结果与错误文案。

    失败抛 JDParseError（消息可直接展示）；成功返回清洗后的 JD 文本。
    """
    from resume_parser import (
        MAX_UPLOAD_BYTES,
        ParseError,
        extract_docx_text,
        extract_pdf_text,
    )

    fname = _filename_of(file_storage)
    is_pdf = fname.endswith(".pdf")
    is_docx = fname.endswith(".docx")
    if not (is_pdf or is_docx):
        raise JDParseError("JD 文件仅支持 .pdf / .docx，请重新上传或直接粘贴。")

    raw_bytes = raw_bytes_reader() if callable(raw_bytes_reader) else raw_bytes_reader
    if not raw_bytes:
        raise JDParseError("上传的 JD 文件为空，请重新上传。")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise JDParseError(
            f"JD 文件超过大小上限（{MAX_UPLOAD_BYTES // 1024 // 1024}MB），"
            "请压缩后重试或直接粘贴 JD 文本。"
        )
    try:
        # 解析器自己的分类错误（扫描件/损坏）消息已经足够具体，原样透传。
        return extract_pdf_text(raw_bytes) if is_pdf else extract_docx_text(raw_bytes)
    except ParseError as e:
        raise JDParseError(str(e)) from e
    except Exception as e:
        raise JDParseError(
            f"JD 文件解析失败：{e}\n（如反复失败，请直接粘贴 JD 文本。）"
        ) from e

def resolve_edited_text(form, current: str) -> str:
    """决定"这次保存到底该用哪份正文"。

    简历页上有两套输入：逐字段表单，和「整段编辑」文本框。以前是逐字段优先，
    只要字段非空就永远用字段——用户只改整段文本框时，修改被静默丢弃：
    页面正常跳转、诊断正常出结果，但诊断的是旧内容。

    规则（都不吵人）：
    - 只有整段改动过、逐字段没动 → 用整段（这才是用户这次的意图）
    - 两边都改了 → 仍用逐字段（页面上字段是主），保持既有行为
    - 逐字段为空 → 用整段（问卷生成/粘贴场景）
    """
    form = form or {}
    current = (current or "").strip()
    from_fields = (assemble_resume_text(form) or "").strip()
    textarea = (form.get("resume_text") or "").strip()

    if not from_fields:
        return textarea
    if not textarea:
        return from_fields
    if textarea != current and from_fields == current:
        # 字段没动、只有整段变了 → 整段就是这次的修改
        return textarea
    return from_fields
