# -*- coding: utf-8 -*-
"""面试评估报告的逐题深度训练、满分范文与 Word/PDF 导出。

负责：/report/train/<qid>{,/stream}、
/report/answer/<qid>{,/stream}、/report/download/{docx,pdf}。
URL、endpoint 名与处理逻辑均保持不变。
"""

from flask import jsonify, request, session as flask_session

from services import cache_util, runlog
from services.export import report_to_text, text_to_docx, text_to_pdf
from web.common import download_bytes, sse, stream_response, unpack_deps


def register(app, deps=None):
    """注册报告页全部路由。app 为已构造的 Flask 实例。

    deps: _get_session / _flash_redirect 由 app.py 注入，与其它 web 模块共用
          同一份会话存储（禁止反向导入 app 模块）。
    """
    d = unpack_deps(deps, "_get_session", "_flash_redirect")
    _get_session = d._get_session
    _flash_redirect = d._flash_redirect

    # ---------- 流式（SSE）：聊天类输出边生成边显示 ----------
    # 只给"聊天类"上流式：追问、深度训练、满分范文本来就是一段话，适合逐字长出来；
    # 诊断/匹配/评估输出的是 JSON，要先解析成卡片，流出来是一堆括号反而难看。
    #
    # 现状（2027-01-01）：前端（templates/report.html）已经接上这两个流式接口（ZT.streamSSE）——
    # 第一块文字到达就显示，不再等整段返回再「假打字」。同步版（/report/train/<qid>、
    # /report/answer/<qid>）继续保留（旧页面/测试兜底）。
    # 面试答题的 /interview/answer_stream 仍不接前端：它只是「同步判定完再整块吐」，没有逐字收益。

    @app.route("/report/train/<qid>/stream", methods=["POST"])
    def report_train_stream(qid):
        """深度训练（流式版）：先落用户这句，边生成边推，结束后落教练这轮回应。"""
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告，再进入逐题训练。"}), 400
        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400
        msg = (request.form.get("msg", "") or "").strip()
        if not msg:
            return jsonify({"error": "写一句你的困惑再发送吧。"}), 400

        trains = data.setdefault("train", {})
        turns = trains.setdefault(qid, {}).setdefault("turns", [])
        turns.append({"role": "user", "text": msg})

        from llm import LLMError
        from services.interview import generate_train_reply_stream

        def gen():
            acc = []
            finished = False
            try:
                try:
                    with runlog.action("train"):
                        for piece in generate_train_reply_stream(q, turns):
                            acc.append(piece)
                            yield sse({"delta": piece})
                    finished = True
                except LLMError as e:
                    yield sse({"error": str(e)})
                    return
            finally:
                # 2027-01-01 审核修复：没跑完就回滚这句提问。除了 LLMError，
                # 客户端断开（GeneratorExit）也算——否则会留下一条没人回答的
                # user turn，直接污染下一轮训练的 prompt。
                if not finished:
                    # 回滚这句提问（空的 turns 结构保留，与旧行为一致）
                    turns.pop()
            turns.append({"role": "assistant", "text": "".join(acc)})
            data["train"] = trains
            yield sse({"done": True})

        return stream_response(gen)

    @app.route("/report/answer/<qid>/stream", methods=["POST"])
    def report_answer_stream(qid):
        """满分范文（流式版）：点开就开写，边写边显示，结束后写进会话缓存。"""
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告。"}), 400
        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400

        cache = data.setdefault("demo_answers", {})
        if cache.get(qid):
            # 这是会话级范文缓存命中：没有 chat 调用，补记一行 cache_hit，
            # 否则账本里的命中率会漏掉流式路径。
            runlog.record("answer", duration_ms=0, ok=True, cache_hit=True)

            def cached():
                yield sse({"delta": cache[qid]})
                yield sse({"done": True, "cached": True})

            return stream_response(cached)

        answers = data.get("answers") or []
        a = next((x for x in answers if x.get("id") == qid), {}) or {}

        from llm import LLMError
        from services.interview import generate_model_answer_stream

        def gen():
            acc = []
            try:
                with runlog.action("answer"):
                    for piece in generate_model_answer_stream(q, a.get("turns") or []):
                        acc.append(piece)
                        yield sse({"delta": piece})
            except LLMError as e:
                yield sse({"error": str(e)})
                return
            cache[qid] = "".join(acc).strip()
            yield sse({"done": True})

        return stream_response(gen)

    @app.route("/report/train/<qid>", methods=["POST"])
    def report_train(qid):
        """报告页逐题深度训练：追加一条求职者回答 → 生成面试官下一步回应。

        同步等待 LLM（短回复，失败时 llm.py 超时兜底）。**问答型，绝不进 LLM 缓存。**
        只读 report 校验；训练对话存 session[\"train\"]。返回 {reply} 或 {error}+错误状态码。
        """
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告，再进入逐题训练。"}), 400
        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400
        msg = (request.form.get("msg", "") or "").strip()
        if not msg:
            return jsonify({"error": "还没写内容。"}), 400

        trains = data.setdefault("train", {})
        turns = trains.setdefault(qid, {}).setdefault("turns", [])
        turns.append({"role": "user", "text": msg})  # 先暂存，失败则回滚

        from llm import LLMError
        from services.interview import generate_train_reply

        try:
            with runlog.action("train"):
                reply = generate_train_reply(q, turns)
        except LLMError as e:
            # 回滚本次 user turn，避免残留下一条没人答的问题
            turns.pop()
            if not turns and qid in trains:
                trains.pop(qid, None)
            return jsonify({"error": str(e)}), 500
        turns.append({"role": "assistant", "text": reply})
        data["train"] = trains
        return jsonify({"reply": reply})

    @app.route("/report/answer/<qid>", methods=["POST"])
    def report_answer(qid):
        """按需生成某题的满分示范回答（报告页「点开再生成」）。

        背景：评估报告原先要求 6 题各写 200 字范文，一次要吐 2000+ token，
        实测 41 秒。模板里范文本来就是折叠的，所以拆成懒加载：
        报告先出（10-15 秒），用户点开某题再单独调一次（3-6 秒），结果缓存在会话里。
        """
        data = _get_session()
        if not data.get("report"):
            return jsonify({"error": "请先生成面试评估报告。"}), 400

        questions = data.get("questions", [])
        q = next((x for x in questions if x.get("id") == qid), None)
        if not q:
            return jsonify({"error": "未知的面试题目。"}), 400

        answers = data.get("answers") or []
        a = next((x for x in answers if x.get("id") == qid), {}) or {}
        turns = a.get("turns") or []
        # 对话全文参与指纹：用户补充/修改过答案后，范文必须跟着重算。
        # 带上 role 是为了区分「用户说的」和「AI 追问的」，避免两段拼接撞键。
        convo_text = "\n".join(
            f"{t.get('role', '')}：{t.get('text', '')}"
            for t in turns
            if isinstance(t, dict)
        )

        from llm import LLMError
        from services.interview import generate_model_answer

        def _compute_answer():
            text = generate_model_answer(q, turns)
            if not text:
                # 空结果宁可不写缓存：否则用户重试也永远拿到空，只能重启会话。
                raise LLMError("AI 没有返回内容，请重试。")
            return text

        # 同一道题反复点开是对照改答案的常见操作，命中的就是“点开即出”。
        sid = flask_session.get("sid")
        try:
            with runlog.action("answer"):
                text, hit = cache_util.cached(
                    sid, "answer", (qid, q.get("q") or "", convo_text), _compute_answer
                )
                if hit:
                    runlog.record("answer", duration_ms=0, ok=True, cache_hit=True)
        except LLMError as e:
            return jsonify({"error": str(e)}), 502

        # 仍写回 demo_answers：流式接口（/report/answer/<qid>/stream）按它做本会话缓存，
        # 两层缓存共享同一份结果，迁移期间不会出现“同步刚生成、流式又重算”。
        cache = data.setdefault("demo_answers", {})
        cache[qid] = text
        return jsonify({"answer": text, "cached": bool(hit)})

    @app.route("/report/download/docx")
    def report_download_docx():
        """下载面试评估报告（Word）。"""
        data = _get_session()
        report = data.get("report")
        if not report:
            return _flash_redirect("请先生成面试评估报告。", "interview_result")
        try:
            b = text_to_docx(report_to_text(report, data.get("questions")), title="职途AI · 模拟面试评估报告")
        except Exception as e:
            return _flash_redirect(f"Word 导出失败（{e}），请改用 txt 或 PDF 下载。", "interview_result")
        return download_bytes(b, "interview_report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    @app.route("/report/download/pdf")
    def report_download_pdf():
        """下载面试评估报告（PDF）。"""
        data = _get_session()
        report = data.get("report")
        if not report:
            return _flash_redirect("请先生成面试评估报告。", "interview_result")
        try:
            b = text_to_pdf(report_to_text(report, data.get("questions")), title="职途AI · 模拟面试评估报告")
        except Exception as e:
            return _flash_redirect(f"PDF 导出失败（{e}），请改用 txt 或 Word 下载。", "interview_result")
        return download_bytes(b, "interview_report.pdf", "application/pdf")

