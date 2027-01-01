# -*- coding: utf-8 -*-
"""会话结果的依赖失效：换简历 / 换 JD / 重新生成简历时，把下游旧结果清干净。

为什么集中在这里：以前每个路由各写一份 data.pop(...) 列表，漏一个键就会出现
「换简历后步骤条第 4 步仍打勾、点进去是上一份简历的报告」这类串台。依赖关系
只在本文件维护，路由只说明「哪个来源变了」。
"""

# 谁依赖谁：改了下游，上游结果就不可信了。
# 换简历时连 jd 一起清：旧 JD 匹配、面试题、报告都基于上一份简历，留着只会串台。
DEPENDS_ON_RESUME = (
    "structured",
    "diagnosis",
    "jd",
    "match",
    "questions",
    "answers",
    "report",
    "interview_state",
    "train",
    "demo_answers",
    "optimized",
    # 2027-01-01 步骤 3：AI 推荐方向/岗位 + 典型要求草稿 都依赖简历
    "job_reco",
    "job_choice",
    "jd_draft",
)

# JD 变了：只作废依赖 JD 分析结果的项；structured / diagnosis 仍然有效。
DEPENDS_ON_JD = (
    "match",
    "questions",
    "answers",
    "report",
    "interview_state",
    "train",
    "demo_answers",
    "optimized",
    # 换了 JD：上一个「选中的岗位 / 典型要求草稿」不再对应，清掉
    "job_choice",
    "jd_draft",
)

# 问卷生成简历和上传新简历对下游的影响相同（build 额外保证 jd 也失效）。
_DEPENDENCIES = {
    "resume": DEPENDS_ON_RESUME,
    "build": DEPENDS_ON_RESUME,
    "jd": DEPENDS_ON_JD,
}


def invalidate(data: dict, source: str, sid: str | None = None) -> list[str]:
    """按来源作废下游结果，返回实际被清掉的键。

    source:
      - resume / build：简历正文变了，依赖简历的全部下游结果都不可信
      - jd：JD 变了，依赖 JD 的下游结果不可信

    sid：可选的会话 id。调用方传了且确实清掉了至少一个键时，顺带清空该会话的
    LLM 缓存——旧输入的判定结果已经没人会用，留着只是占内存。**必须“真的清掉了
    键”才清缓存**：同一份简历/JD 重跑时 invalidate 会返回空列表，此时清缓存会
    让下一次诊断/匹配白白 miss，反而变慢。
    """
    try:
        keys = _DEPENDENCIES[source]
    except KeyError as e:
        # 拼错来源不应静默失效（否则又回到「漏清理但没人发现」的老问题）
        raise ValueError(f"未知的会话失效来源：{source}") from e
    if sid and source in ("resume", "build", "jd"):
        # 输入内容变了 → 会话输入版本 +1：正在跑的异步任务（哪怕动作不同）写回时
        # 会被判 stale，不会把旧输入的结果盖到新会话上（2027-01-02 第三轮评审 P1-1）。
        # 不看 removed：输入变了就算下游恰好为空，版本也必须变。
        try:
            from thinking import bump_epoch

            bump_epoch(sid)
        except Exception:  # noqa: BLE001 —— 纯内存计数器，失败不能影响失效本身
            pass
    removed = []
    for key in keys:
        if key in data:
            data.pop(key, None)
            removed.append(key)
    if removed and sid:
        # 延迟导入：session_keys 是纯依赖表，不该在模块加载期把缓存实现拖进来。
        from services import cache_util

        cache_util.drop_sid(sid)
    return removed
