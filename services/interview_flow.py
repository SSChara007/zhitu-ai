# -*- coding: utf-8 -*-
"""面试逐题对话的状态机：从 web/interview.py 的前身搬出的纯业务逻辑。

为什么单独成模块：这套迁移规则是全产品最核心的交互逻辑，之前长在 Flask 路由里，
既没法脱离请求上下文单测，也看不出整体形状。搬出来后路由只负责「取参数 → 调这里
→ 写回会话 → 跳转」，状态迁移只有这一处定义。

约束：本模块只操作传入的 dict（data / state / exchange），不碰 Flask、不读写会话，
也不发起网络请求（模型判定统一交给 services.interview.decide_followup）。

一个容易踩的坑：测试用 mock.patch("services.interview.decide_followup") 替换判定函数，
所以这里必须每次通过模块属性 interview.decide_followup 调用；一旦写成
`from services.interview import decide_followup`，patch 就失效了。
"""
from services import interview
from services.interview import FOLLOWUP_LIMITS

# 会话里如果没有 followup_mode（或存了非法值），按深度模式处理。
# 用常量而不是散落的字面量，避免默认值再漂移。
_DEFAULT_MODE = "deep"


def limit_for(mode: str | None) -> int:
    """返回该模式最多追问几轮。非法/None 一律按深度模式的上限。"""
    try:
        return FOLLOWUP_LIMITS[mode]
    except (KeyError, TypeError):
        return FOLLOWUP_LIMITS[_DEFAULT_MODE]


def ensure_exchange(ex: dict) -> dict:
    """补齐旧会话缺失的追问字段，避免升级后读到上一版的内存状态就崩。

    旧数据只有 followup_prompt / followup_answered：借它们推导 pending 与 rounds，
    让「已问出待作答」的旧会话仍能沿着新状态机继续走。
    """
    ex.setdefault("turns", [])
    prompt = str(ex.get("followup_prompt") or "").strip()
    ex.setdefault("followups", [prompt] if prompt else [])
    if "pending" not in ex:
        ex["pending"] = bool(prompt) and not bool(ex.get("followup_answered", False))
    ex.setdefault("rounds", max(len(ex.get("followups") or []), 1 if prompt else 0))
    ex.setdefault("followup_prompt", "")
    ex.setdefault("followup_answered", not ex["pending"])
    # 为什么收尾（模型给的一句话 / 用户点了够了 / 这题先跳过）；空字符串 = 说不上来，不编。
    ex.setdefault("closing_reason", "")
    return ex


def finish_exchange(ex: dict, reason: str = "") -> None:
    """本题追问收尾：清掉待答状态，同时同步兼容字段，旧模板逻辑仍可推导。

    reason 会写进 ex["closing_reason"]，页面上用来回答「为什么不追问了」。
    """
    ex["pending"] = False
    ex["followup_prompt"] = ""
    ex["followup_answered"] = True
    if reason:
        ex["closing_reason"] = str(reason)[:80]


def current_index(state: dict) -> int:
    """当前题下标，并对越界值做夹取（负数也不能变成 Python 的倒数下标）。

    历史路由只夹了上界（min(idx, len-1)），正常情况下 idx 由状态机自己维护、
    不会为负；这里一并把负数夹到 0，避免外部写入脏数据时取错题。
    """
    exchanges = state.get("exchanges") or []
    if not exchanges:
        return 0
    return max(0, min(int(state.get("idx") or 0), len(exchanges) - 1))


def advance(state: dict, idx: int) -> None:
    """推进到下一题；若已是末题则置 done。追问结束 / 跳过 / 下一题共用。

    idx 参数保留是为了和旧接口一致——旧实现实际从 state["idx"] 推进，
    这里不做「修正」，避免搬家顺带改变边界行为。
    """
    exchanges = state.get("exchanges") or []
    nxt = min(int(state.get("idx") or 0) + 1, len(exchanges))
    if nxt >= len(exchanges):
        state["done"] = True
        state["idx"] = len(exchanges) - 1
    else:
        state["idx"] = nxt


def maybe_followup(data: dict, ex: dict, question: dict | None) -> bool:
    """按当前轮数上限与 AI 判断，决定是否再追一轮；不改 idx。

    返回值 = 现在是否还有一条待答追问。调用方据此决定「停在本题」还是
    「进入下一题」：统一成"不再追问就自动往下走"，用户不必每题都点一次
    「下一题」（旧的单轮版本就是这样，改多轮时别把它改回去）。
    """
    ex = ensure_exchange(ex)
    limit = limit_for(data.get("followup_mode"))
    rounds = int(ex.get("rounds") or 0)

    if not question or rounds >= limit:
        if rounds >= limit:
            finish_exchange(ex, f"已经追问到上限（{limit} 轮），先到这里")
        else:
            finish_exchange(ex, "这题没有可继续追问的考察点")
        return False

    # 判定异常时 decide_followup 自己会返回 need=False，这里再兜一层，
    # 保证任何意料之外的问题都不会把「答题」卡死。
    try:
        decision = interview.decide_followup(
            question, ex.get("turns") or [], ex.get("followups") or [], limit - rounds
        )
    except Exception:
        decision = {"need": False, "question": ""}

    decision = decision if isinstance(decision, dict) else {}
    text = str(decision.get("question") or "").strip()
    why = " ".join(str(decision.get("why") or "").split())[:60]
    reason = " ".join(str(decision.get("reason") or "").split())[:60]
    if decision.get("need") and text:
        turn = {"role": "assistant", "text": text}
        if why:
            turn["why"] = why
        ex["turns"].append(turn)
        ex["followups"].append(text)
        ex["rounds"] = rounds + 1
        ex["pending"] = True
        ex["followup_prompt"] = text
        ex["followup_answered"] = False
        ex["closing_reason"] = ""
        return True
    finish_exchange(ex, reason or "面试官没有再追问")
    return False


def _question_for(data: dict, ex: dict) -> dict | None:
    """按 exchange 的 qid 找回完整题目（判定要走 focus/category 等字段）。"""
    qid = ex.get("qid")
    return next((x for x in data.get("questions", []) if x.get("id") == qid), None)


def submit_answer(data: dict, state: dict, text: str, skip: bool) -> bool:
    """首次作答：记录 user turn → 判定是否追问。

    返回 True = 有新一轮追问待答，停在本题；False = 已收尾并进入下一题。
    skip=True 表示「这题先跳过」：记固定标记、不做模型判断、直接推进。
    """
    exchanges = state.get("exchanges") or []
    if not exchanges:
        return False
    idx = current_index(state)
    ex = ensure_exchange(exchanges[idx])

    if skip:
        ex["turns"].append({"role": "user", "text": "（这题先跳过）"})
        finish_exchange(ex, "这题先跳过（按未作答计入评估）")
        advance(state, idx)
        return False

    ex["turns"].append({"role": "user", "text": text})
    if maybe_followup(data, ex, _question_for(data, ex)):
        state["idx"] = idx  # 有新一轮追问：停在本题让它被回答
        return True
    advance(state, idx)  # 不再追问：直接进下一题
    return False


def submit_followup(data: dict, state: dict, text: str, skip: bool) -> bool:
    """用户提交对当前追问的回答 → 再判定是否继续追问（多轮来源）。

    返回 True = 有下一轮追问待答；False = 本题不再追问。
    与旧路由一致：只有「模型判定不再追问」才自动进入下一题；用户主动跳过
    只做收尾、停在本题，由页面上的「下一题」按钮推进（模板的跳过按钮走的
    是 skip_followup，另一条路径）。
    """
    exchanges = state.get("exchanges") or []
    if not exchanges:
        return False
    idx = current_index(state)
    ex = ensure_exchange(exchanges[idx])

    mark = "（跳过追问）" if skip else (text or "（跳过追问）")
    ex["turns"].append({"role": "user", "text": mark})
    if skip or not text:
        # 用户已经明确不补充了，等同于停止条件里的「表示不清楚」，不再消耗一次模型判断。
        finish_exchange(ex, "你点了「够了」，先到这里" if skip else "没有补充，先到这里")
        return False

    if maybe_followup(data, ex, _question_for(data, ex)):
        state["idx"] = idx
        return True
    advance(state, idx)
    return False


def skip_followup(state: dict) -> None:
    """用户点「够了，进入下一题」：结束本题追问并直接推进。"""
    exchanges = state.get("exchanges") or []
    if not exchanges:
        return
    idx = current_index(state)
    ex = ensure_exchange(exchanges[idx])
    ex["turns"].append({"role": "user", "text": "（结束追问，进入下一题）"})
    finish_exchange(ex, "你点了「够了」，先到这里")
    advance(state, idx)


def set_mode(data: dict, mode: str) -> str:
    """切换追问模式。只认 fast/deep，非法值静默忽略并返回当前生效模式。"""
    mode = (mode or "").strip() if isinstance(mode, str) else ""
    if mode in FOLLOWUP_LIMITS:
        data["followup_mode"] = mode
        return mode
    current = data.get("followup_mode")
    return current if current in FOLLOWUP_LIMITS else _DEFAULT_MODE
