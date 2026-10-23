# -*- coding: utf-8 -*-
"""知识库可视化编辑层（开发者控制台专用）。

对 knowledge_base/*.json 做全 CRUD + 上移/下移排序 + 字段级校验，就地写回磁盘。

铁律：
- 本模块只被 /dev/opc/kb 相关路由调用（OPC_ENABLED=1 门控），不打包进 exe。
- kb.py 每次从磁盘 _load_json 读，故写回立即生效，kb.py / services/* 零改动。
- 三个 JSON 的顶层 version/description 键一律保留，只增改 data 数组里的条目。
- 测试/开发环境可用 DRY_RUN=1 只校验不落盘。
"""
import json
import os
import re
import uuid

import config
import kb

# 三个库的 schema 定义：data 数组键名 + 条目内可编辑字段 + 必填字段 + 类型校验。
# 字段类型 'list' 表示由前端字符串拆分而来（按中英文逗号/顿号/换行切片）。
LIBS = {
    "pitfalls": {
        "desc": "简历硬伤",
        "filename": "seed_resume_pitfalls.json",
        "data_key": "pitfalls",
        "fields": [
            {"key": "id", "label": "ID", "required": True, "type": "str"},
            {"key": "title", "label": "标题", "required": True, "type": "str"},
            {"key": "keywords", "label": "关键词", "required": True, "type": "list"},
            {"key": "advice", "label": "建议", "required": False, "type": "str"},
        ],
        "search_fn": lambda text: [
            {"title": p["title"], "advice": p.get("advice", ""), "hits": p.get("hits", [])}
            for p in kb.search_pitfalls(text or "", n=8)
        ],
        "search_prompt": "粘贴一段真实简历文本，下方会列出命中哪些硬伤条目",
    },
    "jd": {
        "desc": "JD 品类关键词",
        "filename": "seed_jd_keywords.json",
        "data_key": "categories",
        "fields": [
            {"key": "id", "label": "ID", "required": True, "type": "str"},
            {"key": "label", "label": "品类名", "required": True, "type": "str"},
            {"key": "keywords_hint", "label": "检索词", "required": True, "type": "list"},
            {"key": "keywords", "label": "输出关键词", "required": True, "type": "list"},
        ],
        "search_fn": lambda text: [kb.search_jd_keywords(text or "")] if text else [],
        "search_prompt": "粘贴一段目标岗位 JD，下方会列出最贴近命中的品类的输出关键词",
    },
    "questions": {
        "desc": "高频面试题",
        "filename": "seed_interview_questions.json",
        "data_key": "questions",
        "fields": [
            {"key": "id", "label": "ID", "required": True, "type": "str"},
            {"key": "category", "label": "分类", "required": True, "type": "str"},
            {"key": "tags", "label": "标签", "required": True, "type": "list"},
            {"key": "q", "label": "题目", "required": True, "type": "str"},
            {"key": "focus", "label": "考察点", "required": False, "type": "str"},
            {"key": "followup", "label": "追问", "required": False, "type": "str"},
        ],
        "search_fn": lambda text: [
            {"category": q["category"], "q": q["q"], "focus": q.get("focus", "")}
            for q in kb.search_questions(text or "", n=8)
        ],
        "search_prompt": "粘贴简历/JD 片段，下方会列出命中的面试题参考",
    },
}

_LIB_ORDER = ["pitfalls", "jd", "questions"]
_ID_RE = re.compile(r"^[a-z0-9_]+$")


def _lib_spec(lib: str) -> dict:
    spec = LIBS.get(lib)
    if not spec:
        raise ValueError(f"未知库：{lib}")
    return spec


def _path(spec: dict) -> str:
    return config.resource_path("knowledge_base") + os.sep + spec["filename"]


def _load_full(spec: dict) -> dict:
    """读整份 JSON；损坏/缺失时返回骨架（保留 data_key 空数组）。"""
    try:
        with open(_path(spec), "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data.setdefault("version", "1.0")
    data.setdefault("description", spec.get("desc", ""))
    data.setdefault(spec["data_key"], [])
    return data


def _save_full(spec: dict, data: dict, dry: bool = False) -> None:
    if dry:
        return
    with open(_path(spec), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _new_id(spec: dict) -> str:
    """生成不与现有冲突的短 id：优先用库缩写前缀 + 时间/随机串。"""
    data = _load_full(spec)
    used = {it.get("id") for it in data.get(spec["data_key"], [])}
    for _ in range(40):
        cand = f"{spec['data_key'][:3]}x{uuid.uuid4().hex[:8]}"
        if cand not in used:
            return cand
    return f"{spec['data_key'][:3]}x{uuid.uuid4().hex[:8]}"


def _split_list(v) -> list:
    """把前端字符串切成去重、去空的字符串列表。"""
    if isinstance(v, list):
        return v
    if v is None:
        return []
    return [x.strip() for x in str(v).replace("，", ",").replace("、", ",").replace("\n", ",").split(",") if x.strip()]


def _to_text(v) -> str:
    return "" if v is None else str(v).strip()


def validate_fields(spec: dict, payload: dict) -> tuple:
    """按 schema 校验并清洗。返回 (ok_cleaned_dict, errors_list)。"""
    fields = spec["fields"]
    by_key = {f["key"]: f for f in fields}
    errors = []
    cleaned = {}

    for f in fields:
        key = f["key"]
        raw = payload.get(key)
        if f["type"] == "list":
            vals = _split_list(raw)
            if f["required"] and not vals:
                errors.append(f"{f['label']} 至少填一个")
            cleaned[key] = vals
        else:
            val = _to_text(raw)
            if f["required"] and not val:
                errors.append(f"{f['label']} 不能为空")
            cleaned[key] = val

    # ID 格式校验（唯一性由调用方在新增/修改时检查）
    if "id" in cleaned and cleaned["id"] and not _ID_RE.match(cleaned["id"]):
        errors.append("ID 只能含小写字母、数字、下划线")

    if errors:
        return None, errors
    return cleaned, errors


def list_items(lib: str) -> list:
    """返回条目列表，附带 index 供上移/下移/编辑使用。"""
    spec = _lib_spec(lib)
    data = _load_full(spec)
    items = [dict(it) for it in data.get(spec["data_key"], [])]
    for i, it in enumerate(items):
        it["_idx"] = i
    return items


def get_item(lib: str, idx: int) -> dict | None:
    items = list_items(lib)
    if not 0 <= idx < len(items):
        return None
    return items[idx]


def add_item(lib: str, payload: dict, dry: bool = False) -> tuple:
    """新增。返回 (ok, msg)。"""
    spec = _lib_spec(lib)
    p = dict(payload or {})
    # ID 缺省时先自动生成，让校验通过（仅新增支持留空自动生成）
    if not (p.get("id") or "").strip():
        p["id"] = _new_id(spec)
    cleaned, errors = validate_fields(spec, p)
    if errors:
        return False, "；".join(errors)
    data = _load_full(spec)
    arr = data.setdefault(spec["data_key"], [])
    used = {it.get("id") for it in arr}
    if cleaned["id"] in used:
        return False, f"ID 「{cleaned['id']}」已存在"
    arr.append(cleaned)
    _save_full(spec, data, dry=dry)
    return True, "已新增，写回 " + spec["filename"]


def update_item(lib: str, idx: int, payload: dict, dry: bool = False) -> tuple:
    """修改。返回 (ok, msg)。"""
    spec = _lib_spec(lib)
    cleaned, errors = validate_fields(spec, payload)
    if errors:
        return False, "；".join(errors)
    data = _load_full(spec)
    arr = data.get(spec["data_key"], [])
    if not 0 <= idx < len(arr):
        return False, "索引越界"
    cur = arr[idx]
    new_id = cleaned.get("id")
    if new_id and new_id != cur.get("id"):
        if any(it.get("id") == new_id for it in arr):
            return False, f"ID 「{new_id}」已被其他条目占用"
    arr[idx] = cleaned
    _save_full(spec, data, dry=dry)
    return True, "已保存，写回 " + spec["filename"]


def delete_item(lib: str, idx: int, dry: bool = False) -> tuple:
    spec = _lib_spec(lib)
    data = _load_full(spec)
    arr = data.get(spec["data_key"], [])
    if not 0 <= idx < len(arr):
        return False, "索引越界"
    arr.pop(idx)
    _save_full(spec, data, dry=dry)
    return True, "已删除，写回 " + spec["filename"]


def move_item(lib: str, idx: int, direction: str, dry: bool = False) -> tuple:
    """direction in {'up','down'}：上移/下移一条。"""
    spec = _lib_spec(lib)
    data = _load_full(spec)
    arr = data.get(spec["data_key"], [])
    if not 0 <= idx < len(arr):
        return False, "索引越界"
    target = idx - 1 if direction == "up" else idx + 1
    if not 0 <= target < len(arr):
        return False, "已在最" + ("前" if direction == "up" else "后")
    arr[idx], arr[target] = arr[target], arr[idx]
    _save_full(spec, data, dry=dry)
    return True, "排序已保存，写回 " + spec["filename"]


def search_preview(lib: str, text: str) -> dict:
    """供「真实简历/JD 检索命中预览」：调用 kb 检索层，返回命中的内容。"""
    spec = _lib_spec(lib)
    text = (text or "").strip()
    result = spec["search_fn"](text)
    # jd 返回可能为 None / 空 list，统一成可序列化结构
    if lib == "jd":
        if isinstance(result, list):
            result = result[0] if result and result[0] else None
        if not isinstance(result, dict):
            result = None
    return {
        "items": result if result else [],
        "prompt": spec["search_prompt"],
    }


def lib_meta() -> dict:
    """给前端 tab 用的库元信息（顺序 + 名称 + 字段 schema）。"""
    return {
        "order": _LIB_ORDER,
        "names": {k: LIBS[k]["desc"] for k in _LIB_ORDER},
        "filenames": {k: LIBS[k]["filename"] for k in _LIB_ORDER},
        "fields": {k: LIBS[k]["fields"] for k in _LIB_ORDER},
        "searchPrompts": {k: LIBS[k]["search_prompt"] for k in _LIB_ORDER},
    }
