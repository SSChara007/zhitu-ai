# -*- coding: utf-8 -*-
r"""面试复盘本地留存：只写本机 %USERPROFILE%\.zhitu_ai\history.json。

产品红线：
- 默认不写盘，只有用户在报告页显式勾选后，路由才会调用 append_record；
- 只保留复盘必需字段（题目/作答/评分/点评），调用方多传的字段——尤其是简历正文——
  在落盘前一律丢弃，避免将来某个调用方顺手把 resume 塞进来；
- 任何读取异常都当作「没有历史」，不能让复盘页因为半截文件而 500。
"""
import json
import os
import time
import uuid

import config

# 本地只保留最近 20 条：再多就丢最旧的，避免文件无限增长。
MAX_RECORDS = 20


def _history_dir() -> str:
    # 与 config._config_file() 使用同一套用户目录约定（%USERPROFILE%\.zhitu_ai\）。
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    d = os.path.join(home, "." + config.APP_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def history_path() -> str:
    """返回 history.json 的绝对路径（目录不存在时创建）。"""
    return os.path.join(_history_dir(), "history.json")


def load_all() -> list[dict]:
    """读取全部记录。文件不存在或内容损坏时返回空列表，绝不向上抛异常。"""
    try:
        with open(history_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict)]


def _as_str_list(value) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(x) for x in value]


def _clean_report(report) -> dict:
    """只保留复盘页需要的三项，summary/简历相关等字段不带进本地文件。"""
    report = report if isinstance(report, dict) else {}
    per_question = []
    items = report.get("per_question")
    if isinstance(items, list):
        for p in items:
            if not isinstance(p, dict):
                continue
            per_question.append(
                {"score": p.get("score"), "comment": str(p.get("comment") or "")}
            )
    return {
        "overall_score": report.get("overall_score"),
        "per_question": per_question,
        "expression": str(report.get("expression") or ""),
    }


def _clean_record(record) -> dict:
    """用白名单重建记录：id/时间由存储层生成，其它字段只留复盘允许的内容。"""
    record = record if isinstance(record, dict) else {}
    return {
        "id": uuid.uuid4().hex[:12],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "job_title": str(record.get("job_title") or "")[:80],
        "questions": _as_str_list(record.get("questions")),
        "answers": _as_str_list(record.get("answers")),
        "report": _clean_report(record.get("report")),
    }


def _write_all(records: list[dict]) -> None:
    """原子写：先落临时文件再 replace，避免进程中断留下半截 JSON。"""
    path = history_path()
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def append_record(record: dict) -> dict:
    """追加一条记录，超过 MAX_RECORDS 时丢最旧的；返回落库后的记录。"""
    records = load_all()
    saved = _clean_record(record)
    records.append(saved)
    if len(records) > MAX_RECORDS:
        records = records[-MAX_RECORDS:]
    _write_all(records)
    return saved


def delete_all() -> int:
    """清空全部记录，返回删掉的条数。"""
    count = len(load_all())
    _write_all([])
    return count


def delete_one(record_id: str) -> bool:
    """删除指定记录，返回是否确实删到。"""
    records = load_all()
    kept = [r for r in records if r.get("id") != record_id]
    if len(kept) == len(records):
        return False
    _write_all(kept)
    return True
