# -*- coding: utf-8 -*-
"""产品页的反馈入口：提交 bug / 优化建议，并查看自己提交过的处理进度。

设计取舍（见共同理解清单）：
- 提交时**不定性**：没有"严重程度"选项，分类交给控制台的「分析反馈」动作；
- 重复提交按指纹合并计数，而不是各存一条；
- 编号 + 本机会话就能查进度，不引入登录。
"""
from __future__ import annotations

import config
from flask import flash, redirect, render_template, request, session as flask_session, url_for

from store import feedback
from web.common import unpack_deps


def register(app, deps=None):
    """注册 /feedback 与 /feedback/submit。

    deps 由 app.py 注入（_flash_redirect），模块里不 import app，避免循环依赖。
    """
    _flash_redirect = unpack_deps(deps, "_flash_redirect")._flash_redirect

    def _my_ids() -> list[str]:
        """本机会话里记着我提交过的编号（没有账号体系，靠这个查进度）。"""
        ids = flask_session.get("feedback_ids")
        return list(ids) if isinstance(ids, list) else []

    def _remember(item_id: str) -> None:
        ids = _my_ids()
        if item_id not in ids:
            ids.append(item_id)
            flask_session["feedback_ids"] = ids[-50:]

    @app.route("/feedback")
    def feedback_page():
        mine = [row for row in (feedback.get(i) for i in _my_ids()) if row]
        return render_template(
            "feedback.html",
            mine=mine,
            kinds=[("bug", "哪里出问题了"), ("idea", "我希望更好用")],
            app_version=config.APP_VERSION,
        )

    @app.route("/feedback/submit", methods=["POST"])
    def feedback_submit():
        from services import feedback_rules

        kind = (request.form.get("kind") or "").strip()
        if kind not in feedback.KINDS:
            return _flash_redirect("请先选这是「哪里出问题了」还是「我希望更好用」。", "feedback_page")

        try:
            title, detail = feedback_rules.validate(
                request.form.get("title"), request.form.get("detail")
            )
        except ValueError as exc:
            return _flash_redirect(str(exc), "feedback_page")

        # 页面来源：用户从哪一页点进来的。没有就用空串，不猜。
        page = (request.form.get("page") or request.referrer or "")[:120]

        item = feedback.create(kind, title, detail, page=page, source="user")
        if not item:
            return _flash_redirect("提交失败：标题或类型不合法。", "feedback_page")

        _remember(item["id"])
        if int(item.get("count") or 1) > 1:
            # 重复提交不惩罚：说明这事真的恼人，计数本身就是优先级信号。
            flash("这条之前有人提过（已出现 %d 次），已合并计数。编号 %s" % (
                item["count"], item["id"]), "ok")
        else:
            flash("已收到，编号 %s。可以在本页下方查看处理进度。" % item["id"], "ok")
        return redirect(url_for("feedback_page"))
