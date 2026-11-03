# -*- coding: utf-8 -*-
"""会话级 LLM 结果缓存（判定型 5 action：extract / diagnose / match / questions / answer）。

只缓存「判定型」结果（输入相同、输出应稳定——抽/诊/配/面/逐题范文）。
绝不缓存 optimize（改写全文）/ build（问卷生成）：用户改一个字必须重算。

设计（对齐项目既有铁律）：
- 按 sid 隔离（会话级）：只活在当前会话 30 分钟 TTL 内，与 app._SESSIONS 同生命周期，
  不落盘、无跨会话污染、无并发/版本失效问题。
- 缓存键 = sha256(action + 规范化输入文本 + config.MODEL_NAME)。
  规范化 = 去首尾 + 折叠连续空白 + 小写（避免“改个空格就 miss”）。
- 只拼 MODEL_NAME，不拼知识库版本号（30 分钟会话内改 knowledge_base/*.json 概率极低，
  不值得为它引入版本注入复杂度）——已按用户拍板。
- 仅对判定型 action 生效；换模型自动 miss，改简历/JD 自动 miss。
"""
import hashlib
import threading

import config

# 判定型 action 白名单：命中才查/写缓存；其余 action 一律直通（误伤保护）
# answer = 报告页逐题范文（同一题反复点开是对照改答案的常见操作）
CACHED_ACTIONS = {"extract", "diagnose", "match", "questions", "answer"}

# 每个 sid 最多缓存的条目数：长会话（反复换 JD/反复点范文）不能无限堆积内存。
# 淘汰策略是 FIFO——dict 保持插入顺序，直接丢最早写入的那条。
MAX_ENTRIES_PER_SID = 32

# 会话级缓存放哪：sid -> {cache_key: payload}
# 不落盘、随会话 TTL 由 app._cleanup_expired 惰性回收（对齐 _SESSIONS 模式）
_CACHE: dict[str, dict[str, object]] = {}

# 缓存锁：保护 _CACHE 的读/写/删（后台线程写缓存与会话重置 drop_sid 并发）。
# 用 RLock 允许 cached() 内嵌套 get/put 重入。critical section 仅 µs 级内存操作，
# LLM compute() 绝不持锁（在 cached() 的 get 与 put 之间无锁执行）。
_CACHE_LOCK = threading.RLock()


def is_cached_action(action: str) -> bool:
    """该 action 是否参与缓存（判定型才参与，optimize/build 排除）。"""
    return action in CACHED_ACTIONS


def normalize(text: str) -> str:
    """折叠连续空白（含换行/制表）→ 单空格 + 去首尾 + 小写。

    目的：仅格式差异（多空行、全角空格、大小写）不产生缓存 miss。
    """
    return " ".join((text or "").split()).lower()


def make_key(action: str, *texts: str) -> str:
    """生成缓存键：action + 规范化输入 + 模型名（换模型自动 miss）。"""
    parts = [action, config.MODEL_NAME] + [normalize(t) for t in texts]
    return hashlib.sha256("\x01".join(parts).encode("utf-8")).hexdigest()


def get(sid: str, key: str):
    """按会话取缓存值；无则 None。"""
    with _CACHE_LOCK:
        return _CACHE.get(sid, {}).get(key)


def put(sid: str, key: str, payload) -> None:
    """写缓存（覆盖；同 key 同结果，幂等）。超过单会话上限时淘汰最早写入的一条。"""
    with _CACHE_LOCK:
        bucket = _CACHE.setdefault(sid, {})
        # 覆盖已有 key 不算新增，不能误伤别的条目。
        # 命中不重排（不做 LRU）：判定型结果本来就是“写完就不再变”，
        # 用 FIFO 足够，且读路径不需要改 dict 结构。
        if key not in bucket and len(bucket) >= MAX_ENTRIES_PER_SID:
            bucket.pop(next(iter(bucket)))
        bucket[key] = payload


def drop_sid(sid: str) -> None:
    """会话过期/重置时清空该会话缓存（对齐 _cleanup_expired 清理 _SESSIONS）。"""
    with _CACHE_LOCK:
        _CACHE.pop(sid, None)


def clear_all() -> None:
    """清空全部会话的 LLM 缓存。

    知识库文件被编辑后调用：判定型缓存键里没有知识库版本，继续留着会让
    「题目/关键词已经改了，页面却还是旧的」。知识库编辑是低频操作，整体
    清空比给每个键注入版本号更简单，也不会留下跨会话的陈旧结果。
    """
    with _CACHE_LOCK:
        _CACHE.clear()


def cached(sid: str, action: str, inputs, compute, cache_field_getter=None):
    """判定型 action 的带缓存计算（app.py handler 的「纯追加」接缝）。

    参数：
      sid        — 会话 id（会话隔离）
      action     — extract/diagnose/match/questions 之一
      inputs     — 参与指纹的文本列表（如 [简历] 或 [简历, JD]）
      compute    — 无参函数：未命中时执行真实 LLM 计算，返回要缓存的结果
      cache_field_getter — 可选；非 None 时命中则调用 getter(cached_value) 返回，
                           便于 handler 在命中分支拿到结果写回 data（默认不回调）

    返回：
      (result, is_hit)
      - result: 真实计算结果（未命中）或缓存值（命中）
      - is_hit: 是否命中缓存（供标记「缓存命中」）
    """
    if not is_cached_action(action):
        return compute(), False
    key = make_key(action, *inputs)
    hit = get(sid, key)
    if hit is not None:
        return (cache_field_getter(hit) if cache_field_getter else hit), True
    result = compute()
    put(sid, key, result)
    return result, False
