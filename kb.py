# -*- coding: utf-8 -*-
"""轻量本地知识库：简历硬伤 / 大厂 JD 关键词 / 高频面试题。

零外部依赖、零向量库：用关键词/正则做简单命中检索，从 JSON 种子数据中取出
与输入最相关的条目，供 diagnosis / matching / interview 的 Prompt 注入参考。

所有函数尽力容错：文件缺失 / JSON 损坏 / 检索无命中时都优雅返回空列表，
绝不让知识库问题拖垮主流程。
"""
import json
import re

import config


def _load_json(path: str):
    """读取 JSON 文件，失败返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _kb_path(filename: str) -> str:
    """知识库文件在源码/打包环境下的定位（沿用 config.resource_path 模式）。"""
    return config.resource_path("knowledge_base") + "\\" + filename


# ---------- 简历硬伤 ----------

def _pitfalls() -> list:
    data = _load_json(_kb_path("seed_resume_pitfalls.json"))
    if not data:
        return []
    return data.get("pitfalls", []) or []


def search_pitfalls(resume_text: str, n: int = 5) -> list:
    """按简历文本命中关键词，返回最相关的前 n 条简历硬伤参考。

    简单 scoring：关键词命中数越多越相关。
    """
    if not resume_text or not resume_text.strip():
        return []
    text = resume_text.lower()
    scored = []
    for p in _pitfalls():
        hits = []
        for kw in p.get("keywords", []):
            if kw.lower() in text:
                hits.append(kw)
        if hits:
            scored.append((len(hits), p, hits))
    scored.sort(key=lambda x: -x[0])
    return [{"title": p["title"], "advice": p.get("advice", ""), "hits": hits}
            for _, p, hits in scored[:n]]


# ---------- 大厂 JD 关键词 ----------

def _jd_categories() -> list:
    data = _load_json(_kb_path("seed_jd_keywords.json"))
    if not data:
        return []
    return data.get("categories", []) or []


def search_jd_keywords(jd_text: str) -> dict | None:
    """按 JD 文本命中返回最贴近的岗位品类分组；无命中返回 None。"""
    if not jd_text or not jd_text.strip():
        return None
    text = jd_text.lower()
    best = None
    best_hits = 0
    for cat in _jd_categories():
        hits = sum(1 for k in cat.get("keywords_hint", []) if k.lower() in text)
        if hits > best_hits:
            best_hits = hits
            best = cat
    if best is None or best_hits == 0:
        return None
    return {"label": best["label"], "keywords": best.get("keywords", [])}


# ---------- 高频面试题 ----------

def _questions() -> list:
    data = _load_json(_kb_path("seed_interview_questions.json"))
    if not data:
        return []
    return data.get("questions", []) or []


def search_questions(context_text: str, n: int = 6) -> list:
    """按 JD/简历文本命中 tags 返回相关面试题参考；无命中则取前 n 条通用题。"""
    if not context_text or not context_text.strip():
        return []
    text = context_text.lower()
    scored = []
    for q in _questions():
        hits = [t for t in q.get("tags", []) if t.lower() in text]
        if hits:
            scored.append((len(hits), q, hits))
    scored.sort(key=lambda x: -x[0])
    picked = [{"category": q["category"], "q": q["q"], "focus": q.get("focus", "")}
              for _, q, _ in scored[:n]]
    # 命中不足 n 条时补齐通用题
    if len(picked) < n:
        for q in _questions():
            if len(picked) >= n:
                break
            if all(p["q"] != q["q"] for p in picked):
                picked.append({"category": q["category"], "q": q["q"],
                               "focus": q.get("focus", "")})
    return picked


# ---------- 注入辅助 ----------

def build_pitfalls_block(resume_text: str) -> str:
    """把检索到的简历硬伤参考拼成一段可注入 Prompt 的文本（无命中返回空串）。"""
    items = search_pitfalls(resume_text)
    if not items:
        return ""
    lines = ["【简历常见硬伤参考（仅作判断参考，勿编造简历中不存在的项）】"]
    for it in items:
        lines.append(f"- {it['title']}：{it['advice']}")
    return "\n".join(lines)


def build_jd_keywords_block(jd_text: str) -> str:
    """把检索到的岗位品类 JD 关键词参考拼成注入文本（无命中返回空串）。"""
    cat = search_jd_keywords(jd_text)
    if not cat:
        return ""
    return (
        "【目标岗位品类关键词参考（用于判断缺失关键词，仅参考）】\n"
        f"- 岗位品类：{cat['label']}\n"
        f"- 该品类常见关键词：{'、'.join(cat['keywords'])}"
    )
