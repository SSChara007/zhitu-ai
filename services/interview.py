# -*- coding: utf-8 -*-
"""模拟面试：生成针对性面试问题 + 用户回答后进行结构化评估。"""
import re
from collections import defaultdict

from llm import chat, chat_stream, extract_json, LLMError
from services.schema import as_int, as_list_of_dict, as_list_of_str

# 结构错的统一提示：路由只捕获 LLMError，靠它把用户送回上一步而不是 500。
BAD_SHAPE = "AI 返回的内容格式不对，请重试一次"

# 题库为空不是技术故障，是用户可以去知识库页补数据的状态；提示里不能出现
# 磁盘路径，路由层会把它渲染成带 /kb 链接的版本。detail 用来和普通模型错误区分。
KB_EMPTY_MESSAGE = "题库是空的，去「知识库」页面加几道题，或从备份恢复。"
KB_EMPTY_DETAIL = "kb_empty"

# ---------- 面试对话状态机（v3.1：AI 自适应追问，快速 1 轮 / 深度最多 5 轮） ----------
# 会话级字段 data["followup_mode"]：deep（默认）或 fast。
# 会话字段 interview_state：
#   { idx: 当前题下标, done: 是否已全部答完,
#     exchanges: [{ qid, q, category, focus,
#                   turns:[{role,text}],        # 完整对话，含追问与回答
#                   followups:[str],            # 本题已问过的追问（去重 + 展示）
#                   rounds:int,                 # 已追问轮数
#                   pending:bool,               # 有一条已问出但还没作答的追问
#                   followup_prompt:str,        # 最近一条待答追问；无待答时置空
#                   followup_answered:bool }] } # = not pending，兼容旧模板
# 为什么要区分 pending 和 followup_answered：旧模板只有后者，无法表达
# 「追问已问出、等作答」与「本轮已收尾」这两种都会 turns 非空的状态。
FOLLOWUP_LIMITS = {"fast": 1, "deep": 5}


def init_state(questions: list[dict]) -> dict:
    """由面试题目初始化访谈对话状态（每题一个 exchange，turns 从空开始）。"""
    return {
        "idx": 0,
        "done": False,
        "exchanges": [
            {
                "qid": q.get("id"),
                "q": q.get("q", ""),
                "category": q.get("category", "行为面"),
                "focus": q.get("focus", ""),
                "turns": [],
                "followups": [],
                "rounds": 0,
                "pending": False,
                "followup_prompt": "",
                "followup_answered": True,
            }
            for q in questions
        ],
    }


def material_for_eval(questions: list[dict], state: dict) -> list[dict]:
    """从访谈对话状态构造 evaluate_answers 需要的 answers 列表（含多轮 turns）。

    exchanges 由 init_state 按题目顺序生成，正常会话与 questions 一一同序。
    先按位置取，再退回按 id 找：题库有重复 id 时，纯按 id 会让两道题都拿到
    第一题的对话，第二题的回答还没送进评估就已经被换掉了。
    """
    exchanges = list(state.get("exchanges") or [])
    used: set[int] = set()
    answers = []
    for i, q in enumerate(questions):
        qid = q.get("id")
        idx = None
        if i < len(exchanges) and i not in used and exchanges[i].get("qid") == qid:
            idx = i
        else:
            idx = next(
                (
                    j
                    for j, x in enumerate(exchanges)
                    if j not in used and x.get("qid") == qid
                ),
                None,
            )
        if idx is not None:
            used.add(idx)
        ex = exchanges[idx] if idx is not None else None
        if ex and ex.get("turns"):
            answers.append({"question": q.get("q", ""), "turns": ex["turns"]})
        else:
            # 未回答/空对话的题：answer 兜底（evaluate_answers 兼容旧单轮字段）
            answers.append({"question": q.get("q", ""), "answer": ""})
    return answers


def collect_answers(questions: list[dict], state: dict, form=None) -> list[dict]:
    """统一收集待评估答案：v3.0 多轮对话优先，其次兼容旧单轮表单。

    同步路由（interview_submit）与异步路由（_run_evaluate）必须共用此函数，
    否则两条路径会再次漂移——这正是「评估报告基于空答案」Bug 的成因。
    """
    state = state or {}
    if state.get("exchanges"):
        return material_for_eval(questions, state)
    form = form or {}
    return [
        {"question": q.get("q", ""),
         "answer": (form.get(f"answer_{q.get('id', '')}", "") or "").strip()}
        for q in questions
    ]

# ---------- 问题生成 ----------
# 出题逻辑已收口到 services/question_bank.py：题库提供「问什么」（题型/考察点/追问方向），
# 模型只负责改写成针对该候选人、该岗位的具体问法，再由校验挡住跑偏的改写。
# 这里只保留对外契约（签名与 id/q/category/focus/followup 结构不变），
# web/、训练场、报告页、e2e 都依赖它。
def generate_questions(resume_text: str, jd: str, collect: dict | None = None) -> list[dict]:
    """出题：题库打底 + 模型个性化 + 校验兜底。

    collect 原样透传给 question_bank.generate（仅开发者模式传 dict）；
    默认 None 时调用链与返回值完全不变。
    """
    from services import question_bank

    questions = question_bank.generate(resume_text, jd, n=6, collect=collect)
    # 题库文件损坏时上面只能返回空列表；在这里挡住，避免「零道题」流进面试流程。
    if not questions:
        raise LLMError(KB_EMPTY_MESSAGE, kind="error", detail=KB_EMPTY_DETAIL)
    return questions


# ---------- 报告页逐题深度训练（v3.0 二次反馈：训练主场搬上报告页） ----------
# 会话字段 data["train"] = { qid: {"turns": [{"role": "user"|"assistant", "text": ...}]} }
# 只存训练对话，不影响评估报告本身；report 重新生成时清空。
TRAIN_PROMPT = """你是求职面试辅导教练，正在进行「深度训练」：帮用户把一道面试题弄懂、练透。基于面试题目、该题考察点、训练对话历史，输出下一条回应。

你的目标不是按固定流程走，而是像一个有经验的真人辅导教练，自然、灵活地帮用户把这道题练会：
- 用户刚抛出困惑/问「这题怎么答」：讲这类题该怎么想、怎么组织（行为题可点出 STAR 情境→任务→行动→结果，专业题点该领域分析框架），但要落到这道题本身，别把框架当模板念；
- 用户还没看到具体长什么样：给一段贴合这道题的示范回答，点一下这么答好在哪；
- 用户针对某个点继续追问：直接回答他的疑问，可以顺手指点「你可以把话术改成……」，帮他把方法套回到自己的经历上。
判断依据是用户实际问了什么、练到哪一步，而不是机械地「必须先讲方法再给示范再答疑」。哪一步对用户当下的问题最有用，就先讲哪一步；能省则省，别把无关的内容硬塞进来。

铁律：
1. 每次只输出一条回应，内容聚焦当下问题，不重复讲过的部分。
2. 始终第二人称「你」与用户对话，语气像一对一辅导，简短自然，别用「首先/其次/综上」这类模板腔。
3. 不评价开头（不说「很好的提问」这类开场），直接进入内容。
4. 单条回应 ≤250 字；用连贯口语化的段落组织，别用列表堆砌。
"""


def generate_train_reply(question: dict, history: list[dict]) -> str:
    """基于面试题目 + 训练对话历史，生成辅导教练下一条回应（拆方法 / 给示范 / 答疑）。

    history 元素：{"role": "user" | "assistant", "text": "..."}
    失败抛 LLMError。
    """
    raw = chat(TRAIN_PROMPT, _train_user_prompt(question, history), max_tokens=300, temperature=0.6)
    text = (raw or "").strip()
    if not text:
        raise LLMError("训练回应生成结果为空，请重试。", kind="error")
    return text


def generate_train_reply_stream(question: dict, history: list[dict]):
    """流式版：边生成边 yield（给 SSE 用）。"""
    yield from chat_stream(
        TRAIN_PROMPT, _train_user_prompt(question, history), max_tokens=700, temperature=0.6
    )


def _train_user_prompt(question: dict, history: list[dict]) -> str:
    """训练对话的 user 段：同步与流式共用，保证两种方式说的话完全一致。"""
    conv = "\n".join(
        ("教练" if t.get("role") == "assistant" else "用户") + "：" + (t.get("text") or "")
        for t in history
    )
    return (
        "=== 面试题目 ===\n"
        + (question.get("q") or "")
        + "\n（考察点：" + (question.get("focus") or "综合能力") + "，"
        + "类型：" + (question.get("category") or "行为面") + "）\n\n"
        + "=== 训练对话（截至现在） ===\n"
        + (conv or "（无，用户刚提出困惑）")
        + "\n\n请输出你此刻作为辅导教练的下一条回应（只输出回应正文，不输出任何其他文字）。"
    )


# ---------- 旧版单条追问生成（仅为兼容保留，新状态机不再调用） ----------
# 现在的多轮追问走下面的 decide_followup：先判断「还要不要问」，再给追问正文。
# 这两个函数保留是因为报告/脚本等旧调用方可能还在引用；不要在面试状态机里再接回来。
FOLLOWUP_PROMPT = """你是资深面试官，正针对求职者刚才的回答生成一条追问。

结合【题目考察点】与【追问方向】，针对求职者【刚刚的回答】里的一个可深挖点，生成一条简短、具体的追问。

要求：
1. 只问一条，聚焦该回答里可深挖的点：数据缺失、逻辑跳点、决策依据、行动结果、STAR 缺环节等。
2. 追问必须具体到求职者本人这句话，不要泛泛而谈，也不要重复题目本身。
3. 语气是面试官现场追问，简洁口语，不超过 60 字。
4. 只输出追问正文，不要任何前后缀、引号或解释。

如果求职者的回答过于空泛、没有可深挖的具体内容，就追问一句让 TA 补上具体细节/数据/结果。
"""


def _followup_user_prompt(question: dict, user_answer: str) -> str:
    """追问的 user 段：同步与流式共用。"""
    q = question or {}
    followup_dir = (q.get("followup") or "").strip()
    return (
        "=== 面试题目 ===\n"
        + (q.get("q") or "")
        + "\n（类型：" + (q.get("category") or "行为面") + "，考察点：" + (q.get("focus") or "综合能力") + "）\n\n"
        + "=== 知识库预留的追问方向 ===\n"
        + (followup_dir or "（无，请自行判断值得深挖的点）")
        + "\n\n=== 求职者刚刚的回答 ===\n"
        + (user_answer or "（空）")
        + "\n\n请只输出你这一条追问的正文（不超过 60 字）。"
    )


def generate_followup_stream(question: dict, user_answer: str):
    """流式版追问：边生成边 yield（SSE 用）。

    流式没法像同步那样「发现被截断就重来」，所以预算直接给到 600，
    并靠前端在收到第一块后才开始显示——首字约 0.4 秒，比等整段快得多。
    """
    yield from chat_stream(
        FOLLOWUP_PROMPT, _followup_user_prompt(question, user_answer), max_tokens=600, temperature=0.5
    )


def generate_followup(question: dict, user_answer: str) -> str:
    """基于题目考察点 + 知识库 followup 方向 + 用户刚提交的回答，生成一条追问。

    只生成「一条」追问；失败抛 LLMError（调用方应捕获并视为「无追问」，不阻塞流程）。

    踩过的坑：原来 max_tokens=120，实测 deepseek-flash 会把追问截断在半句
    （页面上只剩「你说用AI」这种残句）。中文 60 字大约 120-200 token，这里给到 400，
    并对结果做「是不是一个完整问句」的校验，不合格就翻倍预算再来一次。
    """
    q = question or {}
    user = _followup_user_prompt(question, user_answer)

    budget = 400
    for _ in range(2):
        raw = chat(FOLLOWUP_PROMPT, user, max_tokens=budget, temperature=0.5)
        text = (raw or "").strip()
        if _looks_like_question(text):
            return text
        budget *= 2  # 被截断或没形成问句 → 加预算再来一次

    # 两次都不合格：给一条稳妥的兜底追问，总比让用户看不到追问强
    focus = (q.get("focus") or "这道题").strip()
    return f"关于「{focus}」，能举一个具体例子，说说你当时怎么判断、结果如何吗？"


def _looks_like_question(text: str) -> bool:
    """判断是不是一条完整追问：有问号、长度够，且不是半截话。"""
    if not text or len(text) < 10:
        return False
    return text.rstrip().endswith(("？", "?"))


# ---------- 多轮追问的「是否继续」判定 ----------
# 单条追问的生成（上面 generate_followup）只管「问什么」；这里管「还要不要问」。
# 分开的原因：多轮追问必须先看完整对话与已问列表，再由模型决定停/续，
# 否则会反复问同一个角度，或在该收尾时硬凑问题。
FOLLOWUP_DECIDE_PROMPT = """你是资深面试官，正在针对求职者当前这道面试题做多轮追问。请根据题目、考察点和到目前为止的完整对话，判断是否还需要再追问一轮。

停止条件（任一满足就不要再问）：
- 回答里已经有具体场景、具体动作和具体结果；
- 已经追问到没有新的深挖角度；
- 还能追问的轮数为 0；
- 求职者明确表示不清楚或不想继续回答。

继续条件：回答仍停留在职责罗列、形容词或笼统结论，并且还有可追问的具体缺口——缺数字、缺取舍、缺失败、缺边界、缺协作细节。

新一轮追问不得与「已问过的追问」里任何一条重复，也不要换个说法问同一件事。追问不超过 40 字，口语化，像真人在现场追问。

只输出合法 JSON，不要解释文字或代码块标记。两种结果二选一：
- 需要追问：{"need": true, "question": "追问正文（不超过 40 字）", "why": "为什么问这个（不超过 30 字）：针对求职者上一句里具体的缺口，如：没说结果 / 没有数字 / 回避了冲突 / 说得太泛"}
- 不需要追问：{"need": false, "question": "", "why": "", "reason": "为什么收尾（不超过 30 字，用对求职者说话的口气）：如：你补上了动作和结果，够具体了 / 已经追问 3 轮，没有新的角度了"}
"""


def _decide_user_prompt(question: dict, turns: list[dict], asked: list[str], remaining: int) -> str:
    """拼给判定模型的材料：题目、考察点、完整对话、已问列表、剩余轮数。"""
    q = question or {}
    conv = "\n".join(
        ("求职者" if t.get("role") == "user" else "面试官") + "：" + str(t.get("text") or "")
        for t in (turns or [])
    )
    asked_lines = [str(a).strip() for a in (asked or []) if str(a).strip()]
    return (
        "=== 面试题目 ===\n"
        + (q.get("q") or "")
        + "\n（类型：" + (q.get("category") or "行为面")
        + "，考察点：" + (q.get("focus") or "综合能力") + "）\n\n"
        + "=== 到目前为止的完整对话 ===\n"
        + (conv or "（求职者还没有作答）")
        + "\n\n=== 已问过的追问 ===\n"
        + ("\n".join(f"- {a}" for a in asked_lines) or "（暂无）")
        + f"\n\n=== 还能追问的轮数 ===\n{remaining}\n\n"
        + "请判断是否继续追问，并按 JSON 输出。\n"
        + "硬约束：这条追问必须指向考察点里某个还没被回答的具体缺口（数字、取舍、失败、边界、协作细节），"
        + "不要问「还有别的吗」这种开放题，也不要重复已问过的角度。"
    )


def decide_followup(question: dict, turns: list[dict], asked: list[str], remaining: int) -> dict:
    """判断是否再追问一轮。

    返回 {"need": bool, "question": str}，以及可选的：
    - need=True 时 "why"：为什么问这个（≤30 字，针对求职者上一句里的具体缺口）；
    - need=False 时 "reason"：为什么收尾（≤30 字，给求职者看的白话）。
    这两个字段模型没给就不放进去（老调用方按两字段读也照常工作）。

    任何异常都按「不再追问」处理：追问是锦上添花，不能因为它卡住答题流程。
    """
    try:
        raw = chat(
            FOLLOWUP_DECIDE_PROMPT,
            _decide_user_prompt(question, turns, asked, remaining),
            json_mode=True,
            max_tokens=500,
            temperature=0.4,
        )
        data = extract_json(raw)
        if not isinstance(data, dict):
            return {"need": False, "question": ""}
        text = str(data.get("question") or "").strip()
        why = " ".join(str(data.get("why") or "").split())[:60]
        reason = " ".join(str(data.get("reason") or "").split())[:60]
        if not data.get("need") or not text:
            result = {"need": False, "question": ""}
            if reason:
                result["reason"] = reason
            return result
        # 模型偶尔会原样重复上一轮；这条不算新角度，直接收尾。
        if any(text == str(a).strip() for a in (asked or [])):
            return {"need": False, "question": ""}
        result = {"need": True, "question": text}
        if why:
            result["why"] = why
        return result
    except Exception:
        return {"need": False, "question": ""}


# ---------- 回答评估 ----------
# 注意：这里**不再**要求每题输出 model_answer（满分示范）。
# 6 题 × 200 字范文会把一次评估拖到 40 秒以上（DeepSeek 实测），而模板里范文本来就是折叠的。
# 现在改成报告先出（约 10-15 秒），用户点开某题再单独生成 → generate_model_answer()。
EVAL_PROMPT = """你是严格的模拟面试评估官。请评估求职者对面试问题的文字回答，给出结构化评估报告。

铁律：
1. 只根据用户实际写的回答评估，不要因为没写就脑补内容。回答为空的题用中性说法（如“这题这次没作答”），不要评判用户。
2. 逻辑漏洞要引用原句，指明漏洞在哪（如“回答绕开问题”“缺乏论据支撑”“时间序列矛盾”）。
3. 表达能力的评价要具体（条理、STAR结构、是否空话）。
4. 输出必须是合法的 JSON 对象，不要输出解释文字或代码块标记。
5. 输出尽量紧凑：每题 comment 不超过 40 字，strengths/weaknesses 各不超过 2 条，各类建议每条不超过 30 字。
6. 不要输出满分示范回答（model_answer），那部分会按需单独生成。

输出 JSON 结构：
{
  "overall_score": 0-100 整数,
  "summary": "整体评价，150字内",
  "per_question": [
    {
      "id": "q1",
      "score": 0-100 整数,
      "comment": "简评",
      "strengths": ["这题答得好的点"],
      "weaknesses": ["这题可以加强的地方"]
    }
  ],
  "expression": "表达能力总体评价",
  "logic_issues": ["发现的逻辑漏洞，每条引用原句"],
  "professional_advice": ["针对该岗位的专业建议"],
  "improvement_plan": ["后续提升方向，具体可执行"]
}
"""

# ---------- 单题示范回答（报告页懒加载） ----------
ANSWER_PROMPT = """你是面试辅导老师。针对给定的面试题和求职者当时的回答，写一段可直接借鉴的示范回答正文。

要求：
1. 直接给正文，不要写“建议这样答”“可以从几方面说”这类说明。
2. 结构清晰：先给结论，再分点展开；项目经历用 STAR，专业题用“是什么 → 怎么做 → 注意什么”。
3. 控制在 180 字以内，信息密度优先，不要空话和套话。
4. 不要编造求职者没做过的经历，只基于题目考察点给通用可借鉴的表达。
"""


def _model_answer_user_prompt(question: dict, turns: list[dict] | None = None) -> str:
    """示范回答的 user 段：同步与流式共用，保证两种方式说的话完全一致。

    题目为空时返回 ""，由调用方报错（不能给模型一个空题去编）。
    """
    q = ((question or {}).get("q") or "").strip()
    if not q:
        return ""
    parts = [f"面试题（{(question.get('category') or '通用')}）：{q}"]
    if turns:
        convo = "\n".join(
            ("求职者" if t.get("role") == "user" else "面试官") + "：" + (t.get("text") or "")
            for t in turns
        )
        parts.append("求职者当时的回答：\n" + convo)
    return "\n\n".join(parts)


def generate_model_answer(question: dict, turns: list[dict] | None = None) -> str:
    """按需生成某道题的示范回答（报告页点开时才调用）。失败抛 LLMError。"""
    user = _model_answer_user_prompt(question, turns)
    if not user:
        raise LLMError("题目为空，无法生成示范回答。", kind="error")
    raw = chat(ANSWER_PROMPT, user, max_tokens=700, temperature=0.5)
    return (raw or "").strip()


def generate_model_answer_stream(question: dict, turns: list[dict] | None = None):
    """流式版示范回答：边生成边 yield（给 SSE 用）。

    2027-01-01：`web/report.py` 的 `/report/answer/<qid>/stream` 一直在 import 这个名字，
    但它从来没被写进本模块——以前前端不用流式所以没暴露；这次接线时一调就 ImportError。
    同步版保留（`/report/answer/<qid>` 仍在用），两边共用一个 user 段构造函数。
    """
    user = _model_answer_user_prompt(question, turns)
    if not user:
        raise LLMError("题目为空，无法生成示范回答。", kind="error")
    yield from chat_stream(ANSWER_PROMPT, user, max_tokens=700, temperature=0.5)


def evaluate_answers(
    questions: list[dict], answers: list[dict], collect: dict | None = None
) -> dict:
    """评估用户回答，返回结构化报告。失败抛 LLMError。

    v3.0 支持多轮（answers 元素可含 turns 列表）；兼容旧单轮（含 answer 字段）。

    collect 非 None 时（仅开发者模式）填入对齐统计：按 id 对齐几道、退回按
    位置几道、编造 id 丢弃几条、重复 id 几条、补零几道、解析失败重试几次。
    collect=None 时所有计数短路，调用链和报告内容都不变。
    """
    stats = collect if isinstance(collect, dict) else None
    if not questions or not answers:
        raise LLMError("缺少面试题目或回答，无法评估。", kind="error")
    qa_text = []
    for q, a in zip(questions, answers):
        if isinstance(a, dict) and a.get("turns"):
            conv = "\n".join(
                ("求职者" if t.get("role") == "user" else "面试官") + "：" + (t.get("text") or "")
                for t in a["turns"]
            )
            qa_text.append(f"[{q.get('id')}] ({q.get('category')}) {q.get('q', '')}\n用户回答（含追问对话）：{conv}")
        else:
            qa_text.append(f"[{q.get('id')}] ({q.get('category')}) {q.get('q', '')}\n用户回答：{a.get('answer') or '（这题这次没作答）'}")
    user = "以下是面试题目与用户回答，请评估：\n\n" + "\n\n".join(qa_text)
    # 6 题 × (点评 + 范文)，1600 在 DeepSeek 官网会被截断导致解析失败，留足到 2600
    # 评估是整条流程里输入最长、输出最大的一步，也是现场最容易翻车的一步。
    # 实测同一份输入连跑 4 次全过，但整条 e2e 里偶发（约 1/4 的轮次）会拿到
    # 解析不出来的输出——用户看到的是一句"解析失败，请重试"，等于白跑一遍面试。
    # 所以这里自己重试一次：第二次顺带把预算抬高（截断是这份提示词最常见死因）。
    data = None
    last_err: LLMError | None = None
    for attempt in range(2):
        try:
            raw = chat(EVAL_PROMPT, user, json_mode=True,
                       max_tokens=2600 + attempt * 1000, temperature=0.3)
            parsed = extract_json(raw)
            if parsed is None:
                raise LLMError("评估报告解析失败，请重试。", kind="error")
            if not isinstance(parsed, dict):
                raise LLMError(BAD_SHAPE, kind="error")
            data = parsed
            break
        except LLMError as e:
            last_err = e
            # 2027-01-01 审核修复：network / timeout / 鉴权 / 余额 这类不是「输出格式
            # 不对」——API 层已经重试过了，再在外面套一轮只会把等待拉长一倍，直接抛。
            if getattr(e, "kind", "") in ("no_key", "auth", "quota", "network", "timeout"):
                raise
            # 第一次解析失败 → 下面还会再试一次，这条只记「重试过」，
            # 不区分最终成败（最终失败会抛异常，报告本身不会产生）。
            if stats is not None and attempt == 0:
                stats["retried"] = 1
            if attempt == 1:
                raise
    if data is None:                       # 理论上到不了这里，兜底避免 data=None 崩在下面
        raise last_err or LLMError("评估报告生成失败，请重试。", kind="error")

    data = dict(data)
    per_raw = as_list_of_dict(data.get("per_question"))
    # 报告页按题展示、可视化按 id/位置取分：长度必须与题目数一致。
    # 关键是要**按 id 对齐**——提示词要求每条回传 "id": "q1"，但模型不保证顺序；
    # 只按位置对齐会把分数挂到别的题上，报告里看不出来，但结论全错。
    n = len(questions)
    # 题目 id → 下标列表。通常每个 id 只有一个下标；题库被手工改出重复 id 时
    # 这里会有多个。评估结果必须按“同 id 组的出现顺序”逐个落位，不能像以前
    # 那样 by_id 只留最后一个下标——否则第一题的答案/分数会挂到第二题上。
    indices_by_id: dict[str, list[int]] = defaultdict(list)
    for i, q in enumerate(questions):
        if isinstance(q, dict) and q.get("id"):
            indices_by_id[str(q.get("id"))].append(i)
    # 点评里把 b1/p2 换成人话时只需要一个代表下标；重复 id 取第一题。
    by_id = {qid: indexes[0] for qid, indexes in indices_by_id.items()}
    duplicate_cursor = {qid: 0 for qid in indices_by_id}
    ordered: list = [None] * n
    leftover = []
    aligned_by_id = 0
    unknown_id_dropped = 0
    duplicate_id = 0
    for item in per_raw:
        raw_id = str(item.get("id") or "").strip()
        if raw_id:
            indexes = indices_by_id.get(raw_id)
            if not indexes:
                # 带了 id 但不在本题列表里（模型编的）→ 直接丢弃。
                # 若让它进入"按位置补位"队列，就会把分数挂到某道真实题目上。
                unknown_id_dropped += 1
                continue
            if len(indexes) == 1:
                idx = indexes[0]
                if ordered[idx] is None:
                    ordered[idx] = item
                    aligned_by_id += 1
                else:
                    # 同一个 id 第二次出现就当重复丢弃（保留第一条）。
                    duplicate_id += 1
            else:
                # 题库本身有重复 id：题面里的题号相同，模型无法区分，只能按
                # 回传顺序在同一 id 的题目间依次分配；超出部分按重复丢弃。
                pos = duplicate_cursor[raw_id]
                if pos < len(indexes):
                    ordered[indexes[pos]] = item
                    duplicate_cursor[raw_id] = pos + 1
                    aligned_by_id += 1
                else:
                    duplicate_id += 1
            continue
        leftover.append(item)   # 完全没带 id：只能退回按位置填
    positional = 0
    for item in leftover:
        for i in range(n):
            if ordered[i] is None:
                ordered[i] = item
                positional += 1
                break
    zero_filled = sum(1 for item in ordered if item is None)
    per = []
    for i in range(n):
        q = questions[i] if isinstance(questions[i], dict) else {}
        per.append(ordered[i] or {
            "id": q.get("id"),
            "score": 0,
            "comment": "（这题这次没作答）",
            "strengths": [],
            "weaknesses": [],
            "model_answer": "",
        })
    for p in per:
        p["score"] = as_int(p.get("score"), 0, 0, 100)
        # strengths/weaknesses 在模板里会被 join：非列表（如数字）会让 Jinja 抛
        # TypeError → 500，所以这里也收敛成字符串列表。
        p["strengths"] = as_list_of_str(p.get("strengths"))
        p["weaknesses"] = as_list_of_str(p.get("weaknesses"))
        # 每题兜底 model_answer，缺失时置空串，保证模板渲染不报错
        if not p.get("model_answer"):
            p["model_answer"] = ""
    data["per_question"] = per
    # 模型在点评里会直接抄内部题号（"b1 答得最好"、"p2 这次没作答"），
    # 用户从没见过 b1/p2 这种编号。这里统一换成「第 N 题」，按题目顺序映射。
    def _humanize(value):
        if isinstance(value, str):
            out = value
            for qid, idx in by_id.items():
                out = re.sub(r"(?<![0-9A-Za-z])" + re.escape(qid) + r"(?![0-9A-Za-z])",
                             f"第 {idx + 1} 题", out, flags=re.IGNORECASE)
            return out
        if isinstance(value, list):
            return [_humanize(v) for v in value]
        return value

    data["summary"] = _humanize(data.get("summary"))
    for k in ("expression", "logic_issues", "professional_advice", "improvement_plan"):
        data[k] = _humanize(data.get(k) if k in data else "")
    for p in per:
        p["comment"] = _humanize(p.get("comment"))
        p["strengths"] = _humanize(p.get("strengths"))
        p["weaknesses"] = _humanize(p.get("weaknesses"))

    if stats is not None:
        stats.update({
            "questions": n,
            "aligned_by_id": aligned_by_id,
            "positional": positional,
            "unknown_id_dropped": unknown_id_dropped,
            "duplicate_id": duplicate_id,
            "zero_filled": zero_filled,
            # 上面失败分支可能已经写过 1；成功路径保持 0。
            "retried": int(stats.get("retried") or 0),
        })
    return data
