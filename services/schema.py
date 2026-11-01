# -*- coding: utf-8 -*-
"""模型输出的结构收敛工具。

为什么单独成模块：模型偶尔会给出「JSON 合法但字段类型不对」的结果
（如 {"basic": [], "education": ["一段字符串"]}）。解析层只保证语法合法，
不能保证结构；这里把各字段尽量收敛到预期类型，让下游模板/格式化函数
永远拿到可安全 get/iterate 的值，而不是靠调用方到处写 isinstance。
所有函数都不抛异常——收敛不了就给一个安全的默认值。
"""


def as_str(v, default="") -> str:
    """任意值 → 去首尾空白的字符串；None → default。"""
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip()
    return str(v).strip()


def as_int(v, default=0, lo=None, hi=None) -> int:
    """任意值 → 整数（"85" / 85.7 都认），越界按 lo/hi 裁剪。

    转换失败返回 default（同样受 lo/hi 约束）；NaN / inf 也视为失败，
    否则 int() 会抛 ValueError/OverflowError，违背「不抛异常」的约定。
    """
    try:
        if isinstance(v, str):
            s = v.strip()
            if not s:
                raise ValueError("empty")
            n = float(s)
        elif isinstance(v, bool):
            # bool 是 int 的子类，但 true/false 当分数没有业务含义，按无效处理。
            raise ValueError("bool")
        elif isinstance(v, (int, float)):
            n = float(v)
        else:
            raise ValueError("unsupported")
        if n != n or n in (float("inf"), float("-inf")):  # NaN / ±inf
            raise ValueError("non-finite")
        out = int(n)
    except (TypeError, ValueError, OverflowError):
        out = default
    if lo is not None and out < lo:
        out = lo
    if hi is not None and out > hi:
        out = hi
    return out


def as_dict(v) -> dict:
    """任意值 → dict；不是 dict → {}。"""
    return v if isinstance(v, dict) else {}


def as_list(v) -> list:
    """任意值 → list；不是 list → []。"""
    return v if isinstance(v, list) else []


def as_list_of_str(v) -> list[str]:
    """任意值 → 字符串列表：逐元素 as_str，丢掉空串。"""
    if not isinstance(v, list):
        return []
    out = []
    for item in v:
        text = as_str(item)
        if text:
            out.append(text)
    return out


def as_list_of_dict(v) -> list[dict]:
    """任意值 → dict 列表：只保留 dict 元素，丢掉其他类型。"""
    if not isinstance(v, list):
        return []
    return [item for item in v if isinstance(item, dict)]
