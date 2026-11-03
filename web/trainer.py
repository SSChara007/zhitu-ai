# -*- coding: utf-8 -*-
"""训练场：单题循环的 Web 路由。

双入口里的「老手入口」：不需要简历、不需要 JD，进来就能练一道题。
路由只负责「取参数 → 调 services.trainer → 写回会话 → 跳转」；
状态迁移与追问判定都在 services/trainer.py。

本模块只读写 data["trainer"]，与面试流程的 data["interview_state"] /
data["train"] 完全隔离。
"""
from flask import jsonify, redirect, render_template, request, url_for

from services import runlog, trainer
from services.trainer import CATEGORIES, FOLLOWUP_LIMIT
from web.common import unpack_deps


def _weakest_category(data: dict) -> str:
    """从当前会话的评估报告里找平均分最低的题型，作为「建议先练」的方向。

    报告按 id 对齐题目（evaluate_answers 已经做过一次），这里按 id 找回题型；
    没有报告、分数缺失或题型不认识时返回空串，页面就不显示建议。
    """
    report = data.get("report")
    if not isinstance(report, dict):
        return ""
    per_question = report.get("per_question")
    if not isinstance(per_question, list):
        return ""
    by_id = {
        str(q.get("id") or ""): q
        for q in (data.get("questions") or [])
        if isinstance(q, dict)
    }
    buckets: dict[str, list[float]] = {}
    for item in per_question:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "").strip()
        if category not in CATEGORIES:
            question = by_id.get(str(item.get("id") or "")) or {}
            category = str(question.get("category") or "").strip()
        if category not in CATEGORIES:
            continue
        try:
            score = float(item.get("score"))
        except (TypeError, ValueError):
            continue
        buckets.setdefault(category, []).append(score)
    if not buckets:
        return ""
    return min(buckets, key=lambda c: sum(buckets[c]) / len(buckets[c]))


def _last_interview_hint(data: dict) -> dict | None:
    """训练场顶部那句话：「上次面试 X 分，建议先练 Y」。

    优先用本会话刚生成的报告（能定位弱项题型）；只有本机分数轨迹时退化为
    「上次面试 X 分」——轨迹里没有题型，不编一个建议出来。完全没数据返回 None。
    """
    report = data.get("report")
    if isinstance(report, dict):
        try:
            score = int(float(report.get("overall_score")))
        except (TypeError, ValueError):
            score = None
        if score is not None:
            return {"score": score, "category": _weakest_category(data)}

    # 没有本会话报告时，看本机分数轨迹里最近一次面试。
    try:
        from store import trail

        points = [p for p in trail.load_all() if p.get("kind") == "interview"]
    except Exception:
        points = []
    if not points:
        return None
    try:
        score = int(float(points[-1].get("score")))
    except (TypeError, ValueError):
        return None
    return {"score": score, "category": ""}


def register(app, deps=None):
    """注册训练场全部路由。app 为已构造的 Flask 实例。"""
    d = unpack_deps(deps, "_get_session", "_flash_redirect")
    _get_session = d._get_session
    _flash_redirect = d._flash_redirect

    @app.route("/train")
    def train_home():
        """训练场首页：三个方向 + 随机来一题；有上次面试数据时给一句建议。"""
        data = _get_session()
        state = data.get("trainer")
        current = (
            state.get("q")
            if isinstance(state, dict) and state.get("q") and not state.get("done")
            else None
        )
        return render_template(
            "train.html",
            view="home",
            categories=CATEGORIES,
            hint=_last_interview_hint(data),
            current_question=current,
            role=str(data.get("trainer_role") or ""),
        )

    @app.route("/train/start", methods=["POST"])
    def train_start():
        """开一题：category 为空（或非法）就从全部题库里随机。"""
        data = _get_session()
        category = (request.form.get("category") or "").strip()
        if category not in CATEGORIES:
            category = None
        # 填了岗位就按岗位出题；留空仍走 12 道通用题库，零门槛不变。
        role = (request.form.get("role") or "").strip()[:40]
        if role:
            question = trainer.begin_with_role(data, role)
        else:
            question = trainer.begin(data, category)
        if not question.get("q"):
            return _flash_redirect(
                "题库暂时没读到内容，请检查 knowledge_base 目录后再试。",
                "train_home",
            )
        return redirect(url_for("train_question"))

    @app.route("/train/q")
    def train_question():
        """单题页：题面 + 对话 + 作答框；模板按 pending/done 切换三态。"""
        data = _get_session()
        state = data.get("trainer")
        if not isinstance(state, dict) or not (state.get("q") or {}).get("q"):
            return _flash_redirect("还没有选题，先挑一个方向开始吧。", "train_home")
        return render_template(
            "train.html",
            view="question",
            state=state,
            question=state.get("q") or {},
            turns=state.get("turns") or [],
            rounds=int(state.get("rounds") or 0),
            pending=bool(state.get("pending")),
            done=bool(state.get("done")),
            model_answer=str(state.get("model_answer") or ""),
            followup_limit=FOLLOWUP_LIMIT,
        )

    @app.route("/train/answer", methods=["POST"])
    def train_answer():
        """提交回答：首答与追问答共用，是否继续追问由 services.trainer 判定。"""
        data = _get_session()
        state = data.get("trainer")
        if not isinstance(state, dict):
            return _flash_redirect("还没有选题，先挑一个方向开始吧。", "train_home")
        text = (request.form.get("answer") or "").strip()
        if not text:
            return _flash_redirect("还没写内容，写一句再提交吧。", "train_question")
        # 训练场的首答/追问答都会做一次「还要不要追问」的模型判定；
        # 跳过/已达轮数上限时不会调模型，因此也不会产生账本行。
        with runlog.action("followup"):
            trainer.submit(data, text)
        data["trainer"] = state
        return redirect(url_for("train_question"))

    @app.route("/train/skip", methods=["POST"])
    def train_skip():
        """跳过/够了：直接收尾，留在本题显示示范入口，不调用模型。"""
        data = _get_session()
        state = data.get("trainer")
        if not isinstance(state, dict):
            return _flash_redirect("还没有选题，先挑一个方向开始吧。", "train_home")
        trainer.finish(data)
        data["trainer"] = state
        return redirect(url_for("train_question"))

    @app.route("/train/model", methods=["POST"])
    def train_model():
        """懒加载示范回答：第一次调模型，之后复用会话里的缓存。"""
        data = _get_session()
        state = data.get("trainer")
        if not isinstance(state, dict) or not (state.get("q") or {}).get("q"):
            return jsonify({"error": "还没有选题。"}), 400
        cached = str(state.get("model_answer") or "")
        if cached:
            return jsonify({"answer": cached})

        from llm import LLMError
        from services.interview import generate_model_answer

        try:
            with runlog.action("answer"):
                answer = generate_model_answer(state.get("q") or {}, state.get("turns") or [])
        except LLMError as e:
            return jsonify({"error": str(e)}), 502
        if not answer:
            return jsonify({"error": "AI 没有返回内容，请重试。"}), 502
        state["model_answer"] = answer
        data["trainer"] = state
        return jsonify({"answer": answer})

    @app.route("/train/again", methods=["POST"])
    def train_again():
        """同一道题重来：清空对话，保留题目。"""
        data = _get_session()
        state = data.get("trainer")
        if not isinstance(state, dict):
            return _flash_redirect("还没有选题，先挑一个方向开始吧。", "train_home")
        trainer.reset(data)
        return redirect(url_for("train_question"))

    @app.route("/train/new", methods=["POST"])
    def train_new():
        """换一道：保持同方向，并尽量避开刚练过的那道。"""
        data = _get_session()
        state = data.get("trainer")
        category = ""
        old_id = ""
        if isinstance(state, dict):
            question = state.get("q") or {}
            category = str(question.get("category") or "")
            old_id = str(question.get("id") or "")
        question = trainer.begin(
            data,
            category if category in CATEGORIES else None,
            exclude_id=old_id or None,
        )
        if not question.get("q"):
            return _flash_redirect(
                "题库暂时没读到内容，请检查 knowledge_base 目录后再试。",
                "train_home",
            )
        return redirect(url_for("train_question"))
