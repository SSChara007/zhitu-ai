# -*- coding: utf-8 -*-
"""训练场：单题循环的纯逻辑状态机。

目标：老手不想走完整五步，可以直接进来刷题。一题一循环：
抽题 → 作答 → AI 追问（最多 5 轮）→ 收尾 → 看示范 → 再来一遍 / 换一题。
这里不生成评估报告，也不读写面试流程的状态。

状态只放在 `data["trainer"]`，**不要用 `data["train"]`**：
后者是报告页「深度训练」聊天记录，两者生命周期完全不同；
混用会让「再来一次训练题」把报告页的辅导对话一起清掉。

约束：只操作传入的 dict，不碰 Flask、不读写会话。
追问判定统一走 `services.interview.decide_followup`（通过模块属性调用，
保证测试里的 mock.patch("services.interview.decide_followup") 能生效）。
"""
import json
import os
import random

import config
from services import interview
from services.interview import FOLLOWUP_LIMITS

# 训练场三个方向：题库里 category 的取值就是这三个。
CATEGORIES = ("行为面", "专业面", "压力面")

# 轮数上限与面试的「深度」模式保持一致：最多 5 轮追问。
FOLLOWUP_LIMIT = FOLLOWUP_LIMITS["deep"]

_QUESTION_FILE = "seed_interview_questions.json"
_BANK_CACHE: list[dict] | None = None


def _question_path() -> str:
    # 打包后用户编辑过的题库在持久目录里；没编辑过则回落到 exe 内置文件。
    return config.knowledge_base_read_path(_QUESTION_FILE)


def invalidate_cache() -> None:
    """清空题库内存缓存。

    训练场原先会把题库永久缓存在模块级变量里，用户在 /kb 编辑题目后仍拿到
    旧题。kb_admin 每次成功写盘后调用这里，保证「保存即可见」。
    """
    global _BANK_CACHE
    _BANK_CACHE = None


def _load_bank() -> list[dict]:
    """读取本地题库。文件缺失/损坏时返回空列表，绝不拖垮训练场。"""
    global _BANK_CACHE
    if _BANK_CACHE is not None:
        return _BANK_CACHE
    try:
        with open(_question_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = None
    items = data.get("questions") if isinstance(data, dict) else None
    bank = [q for q in (items or []) if isinstance(q, dict) and isinstance(q.get("q"), str)]
    _BANK_CACHE = bank
    return bank


def _shape(raw: dict) -> dict:
    """把题库原始条目收敛成训练场固定字段；缺失一律空串兜底。"""
    return {
        "id": str(raw.get("id") or ""),
        "q": str(raw.get("q") or ""),
        "category": str(raw.get("category") or ""),
        "focus": str(raw.get("focus") or ""),
        "followup": str(raw.get("followup") or ""),
    }


def pick_question(category: str | None = None, exclude_id: str | None = None) -> dict:
    """从知识库题库里抽一道题；category 为空或未知时从全部题目里随机。

    exclude_id 用于「换一题」：同方向还有别的题时，保证不会抽中刚练过的那道。
    题库为空时返回字段齐全的空题，路由层可以据此给出友好提示而不是 500。
    """
    bank = _load_bank()
    wanted = (category or "").strip()
    pool = [q for q in bank if wanted and str(q.get("category") or "") == wanted]
    if not pool:
        pool = bank
    if exclude_id:
        others = [q for q in pool if str(q.get("id") or "") != str(exclude_id)]
        if others:
            pool = others
    if not pool:
        return {"id": "", "q": "", "category": wanted, "focus": "", "followup": ""}
    return _shape(random.choice(pool))


def _new_state(question: dict) -> dict:
    return {
        "q": question,
        "turns": [],          # [{role: "user"|"assistant", text}]
        "followups": [],      # 已问过的追问（去重 + 轮数真相）
        "rounds": 0,          # 已追问几轮
        "pending": False,     # 是否有一条已问出、还没作答的追问
        "done": False,        # 本题是否已收尾
        "model_answer": "",   # 懒加载的示范回答缓存
    }


def begin_with_role(data: dict, role: str, exclude_id: str | None = None) -> dict:
    """按目标岗位出一道题；失败就退回题库随机，绝不让入口失效。

    为什么要有这条：题库的「专业面」是通用题，不知道岗位时等于抽签。
    岗位用一句话描述即可（"后端开发实习生""银行管培生"都行），
    走的是主流程那条出题管线（题库骨架 + 模型改写），复用同一套校验与兜底。
    """
    role = (role or "").strip()
    if not role:
        return begin(data, None, exclude_id=exclude_id)
    try:
        from services.interview import generate_questions

        # 没有简历：把岗位描述当作 JD 传进去，骨架选择按关键词匹配岗位。
        questions = generate_questions("", f"目标岗位：{role}", collect=None)
    except Exception:  # noqa: BLE001 —— 出题失败不能挡住入口
        questions = []
    # 优先取「专业面」：既然用户特意填了岗位，要的就是能对上这个岗位的题；
    # 行为面/压力面抽到的是通用题，填不填岗位差别不大。
    usable = [
        item for item in questions
        if isinstance(item, dict) and (item.get("q") or "").strip()
        and not (exclude_id and str(item.get("id") or "") == str(exclude_id))
    ]
    picked = next((i for i in usable if i.get("category") == "专业面"), None)
    if picked is None and usable:
        picked = usable[0]
    if picked is None:
        return begin(data, None, exclude_id=exclude_id)
    question = _shape(picked)
    data["trainer"] = _new_state(question)
    data["trainer_role"] = role
    return question


def begin(data: dict, category: str | None = None, exclude_id: str | None = None) -> dict:
    """在会话里开一题：写入 data["trainer"]，返回该题。"""
    question = pick_question(category, exclude_id=exclude_id)
    data["trainer"] = _new_state(question)
    # 记录这一轮是不是"按岗位出题"：为空表示通用题库路径。
    data["trainer_role"] = ""
    return question


def finish(data: dict) -> None:
    """把当前题标记为收尾（保留已有对话，供页面回看与看示范）。"""
    state = data.get("trainer")
    if not isinstance(state, dict):
        return
    state["pending"] = False
    state["done"] = True


def reset(data: dict) -> None:
    """同一道题重来：清空对话/轮数/示范缓存，题目保持不变。"""
    state = data.get("trainer")
    if not isinstance(state, dict):
        return
    question = state.get("q") or {}
    data["trainer"] = _new_state(question)


def _append(state: dict, role: str, text: str) -> None:
    state.setdefault("turns", []).append({"role": role, "text": text})


def _asked(state: dict) -> list[str]:
    return [str(x) for x in (state.get("followups") or [])]


def submit(data: dict, text: str, skip: bool = False) -> bool:
    """提交回答（首答或追问答共用），返回「是否还有待答追问」。

    - skip=True 或空文本：直接收尾，不调用模型。
    - 已达 5 轮上限：直接收尾，不再判定。
    - 判定异常（LLMError 等）：视为不再追问，不让训练卡死。
    """
    state = data.get("trainer")
    if not isinstance(state, dict):
        return False

    text = (text or "").strip()
    pending = bool(state.get("pending"))

    if skip or not text:
        if pending:
            _append(state, "user", "（跳过追问，看示范）")
        elif not state.get("turns"):
            _append(state, "user", "（这题先跳过）")
        finish(data)
        return False

    _append(state, "user", text)

    rounds = int(state.get("rounds") or 0)
    if rounds >= FOLLOWUP_LIMIT:
        finish(data)
        return False

    question = state.get("q") or {}
    try:
        decision = interview.decide_followup(
            question,
            state.get("turns") or [],
            _asked(state),
            FOLLOWUP_LIMIT - rounds,
        )
    except Exception:
        # 追问是锦上添花：模型超时/报错时按「不再追问」收尾，用户仍可看示范。
        decision = {"need": False, "question": ""}

    followup = str((decision or {}).get("question") or "").strip()
    if (decision or {}).get("need") and followup:
        _append(state, "assistant", followup)
        state.setdefault("followups", []).append(followup)
        state["rounds"] = rounds + 1
        state["pending"] = True
        state["done"] = False
        return True

    finish(data)
    return False
