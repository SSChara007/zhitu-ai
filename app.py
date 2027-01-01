# -*- coding: utf-8 -*-
"""职途 AI —— 大学生求职面试与简历优化 Agent（Flask 入口）。

数据合规设计（隐私边界见 README「Privacy & Compliance」）：
- 简历 / JD / 作答正文只保存在服务器内存（会话 dict）与临时目录（瞬时文件，处理完
  即删除）；**默认不落盘**，但有几类白名单数据会写在本机 `~/.zhitu_ai/`：API Key
  与 provider（config.json）、主动点「保存到本机」的面试复盘（history.json）、分数
  轨迹（trail.json）、知识库编辑，以及开发者端的工单/情报/反馈。白名单与字段过滤
  见 store/ 与 docs/ARCHITECTURE.md；不收集身份信息、无账号、无遥测。
- 仅向你配置的模型服务（硅基流动 / DeepSeek 官网 / 智谱 / Kimi / 通义 / 自定义 ——
  见 config.PROVIDER）发起语义分析调用，结果即为生成内容回传；不接第三方、无遥测。
  唯一的额外出站是开发者端（--dev / ZT_DEV=1）的行业动态抓取（services/intel.py）：
  只拉公开求职资讯源，不携带简历、JD 或任何本机数据；普通模式不加载该模块、不发请求。
- 页面全局展示“AI 生成内容仅供参考，请人工复核”警示。

本文件为「入口 + 装配」层（瘦身版）：
- 路由 handler 已拆分到 web/ 包（home/resume/flow/interview/report/system，
  按业务流程划分）与 routes_analyze.py（异步思考流）。
- 拆零原则保持行为不变：view function 名与 URL 路径一字未改，
  模块只在 app 构造完成后在「模块顶层」调用 register(app) 装配。
  因自动化测试均 `import app as app_module` 再 `.app.test_client()`，
  装配必须发生在 import 阶段（而非仅 __main__），否则测试拿不到路由。
"""

import os
import sys
from urllib.parse import urlparse
import secrets
import socket
import threading
import time
import uuid
from datetime import date  # E5-① 每日一格素材轮换（取模轮换按日更新）

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session as flask_session,
    url_for,
)

import config
import thinking

# ---------- 内存会话存储（key: session_id -> dict） ----------
# 只在进程内存中，应用重启即清空；带 TTL 过期清理，防止内存无限增长。
_SESSIONS: dict[str, dict] = {}

# 会话锁：保护 _SESSIONS 的增删/遍历（前台请求线程 + 后台分析线程并发访问）。
# 用 RLock 允许 _get_session 内部嵌套；critical section 仅 µs 级内存操作，
# LLM/网络等耗时调用绝不持锁。锁随 _SESSIONS 一起经 _APP_DEPS 注入 routes_*，
# 保证所有模块操作的是同一把锁（锁不共享 = 等于没锁）。
_SESSIONS_LOCK = threading.RLock()

# 当前服务监听端口（启动时由 _pick_port 决定，供页脚/提示展示）
app_port = 5000


def _new_session() -> dict:
    now = time.time()
    # _created_at 只用于诊断；TTL 判活必须看 _last_seen——用创建时间判活会把
    # 正在用着的会话在第 30 分钟整点回收掉（旧实现的坑）。
    return {"_created_at": now, "_last_seen": now, "data": {}}


def _get_session() -> dict:
    """取当前会话数据。不存在则新建（锁内 get-or-create，避免并发首次访问覆盖）。

    顺手做一次过期清理（2027-01-01 审核修复）：以前只有 /resume/process 与
    /resume/build/process 两个**同步**路由会调 `_cleanup_expired()`，可它们在前端
    都被 data-async 拦到 /api/analyze 了——正常用下来清理永远走不到，`_SESSIONS`
    与缓存随使用天数单调增长。挂在这里后，任何页面/接口只要摸过会话就会顺便回收。
    """
    _cleanup_expired()
    sid = flask_session.get("sid")
    if not sid:
        sid = secrets.token_hex(8)
        flask_session["sid"] = sid
    with _SESSIONS_LOCK:
        rec = _SESSIONS.get(sid)
        if rec is None:
            rec = _new_session()
            _SESSIONS[sid] = rec
        else:
            # 只要还在用，就别让它过期：TTL 是「无活动 30 分钟」而不是「存在 30 分钟」。
            rec["_last_seen"] = time.time()
        return rec["data"]


def _cleanup_expired():
    """惰性清理过期会话（30 分钟无活动即回收）。锁内遍历 + 逐删，避免与
    并发 get-or-create 争抢 _SESSIONS（R5：迭代期间被改尺寸报 RuntimeError）。"""
    from services.cache_util import drop_sid

    now = time.time()
    # 当前请求自己的会话一律不删：清理是"顺手回收"，不是"把正在用的也收拾掉"。
    try:
        current_sid = flask_session.get("sid")
    except Exception:
        current_sid = None
    with _SESSIONS_LOCK:
        expired = [
            sid
            for sid, rec in _SESSIONS.items()
            if sid != current_sid
            and now - (rec.get("_last_seen") or rec.get("_created_at") or now)
            > config.SESSION_TTL_SECONDS
        ]
        for sid in expired:
            _SESSIONS.pop(sid, None)
            # 缓存与 _SESSIONS 同生命周期，但存在两个独立的 dict 里：只回收会话
            # 会让该 sid 的缓存变成再也拿不到的孤儿，长跑进程里越积越多。
            drop_sid(sid)
            # 任务代数表（thinking._GENERATIONS）同理，顺手清掉（2027-01-02）。
            try:
                from thinking import forget_session as _forget_task_gen

                _forget_task_gen(sid)
            except Exception:  # noqa: BLE001
                pass


def _flash_redirect(msg: str, endpoint: str, *, category: str = "error", **kwargs):
    """flash 一个提示并重定向。category 是 flash 的分类（error/ok），不入 URL 查询串。"""
    flash(msg, category)
    return redirect(url_for(endpoint, **kwargs))


# ---------- 工具函数 ----------
def _gen_id() -> str:
    return uuid.uuid4().hex[:12]


def _store_tmp(path: str, data_key: str):
    """把路径记录到会话里以便后续删除；实际删除在视图处理后统一做。"""
    return path


# ---------- 应用初始化 ----------
# 构造时直接指定 static/template 目录：
#  - 源码运行：resource_path 解析到项目目录
#  - PyInstaller 打包运行：解析到 _MEIPASS 解包目录
# 这样 Flask 初始化时即注册好内置 static 路由，指向正确位置，无需二次覆盖。
app = Flask(
    __name__,
    static_folder=config.resource_path("static"),
    template_folder=config.resource_path("templates"),
)
app.secret_key = secrets.token_hex(16)  # 临时密钥，每次启动随机


@app.after_request
def no_cache(resp):
    """全局禁止浏览器缓存：每次打开都是最新页面（版本号见 config.APP_VERSION）。"""
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


# ---------- 辅助 ----------
def _default_tmp_dir() -> str:
    import tempfile

    return tempfile.gettempdir()


# ---------- E5-① 首页「每日一格」：每日一条求职小贴士（自包含，不读磁盘） ----------
# 素材内置在源码里（knowledge_base 于 2026-09-22 起已打进 exe）。
# 「当日新闻感」设计：7 条素材按「星期几」锚定（周一=第0条…周日=第6条），
# 主题随星期固定（今天星期二 → 今日主题=关键词对齐），并用「从锚点日算起的连续期号 VOL.N」
# 让期号每天都在递增（昨天 VOL.21、今天 VOL.22）—— 真实日期 + 真实星期 + 连号期数，
# 三者全是真的，撑起「每日新闻」观感，零外部依赖、可打进 exe。
_DAILY_TIPS = [
    {"title": "量化成果", "theme": "简历开门红", "text": "把「负责了项目」改成「主导了 X、触达 Y、带来 Z」，数字比形容词更有说服力。",
     "cta": "去把简历量化一下", "cta_endpoint": "resume_page"},
    {"title": "关键词对齐", "theme": "岗位瞄准", "text": "把目标 JD 里出现 3 次以上的词，写进你的技能/项目描述——但必须真实。",
     "cta": "贴上我的 JD", "cta_endpoint": "jd_page"},
    {"title": "一页简历", "theme": "排版瘦身", "text": "HR 平均 30 秒看一份简历。一页以内、时间倒序、重点前置。",
     "cta": "检查我的简历排版", "cta_endpoint": "resume_page"},
    {"title": "行为面 STAR", "theme": "面试叙事", "text": "面试讲故事用 STAR：情境(S)→任务(T)→行动(A)→结果(R)，先给结论再展开。",
     "cta": "来一场模拟面试", "cta_endpoint": "interview_start"},
    {"title": "自我评价", "theme": "自我推销", "text": "「学习能力强」谁都写。改成 2-3 条带证据的结论，才有区分度。",
     "cta": "补强我的自我评价", "cta_endpoint": "resume_page"},
    {"title": "时间线一致", "theme": "逻辑校验", "text": "经历一律倒序、时间格式统一（2025.06-2025.09），别让面试官抓到时间漏洞。",
     "cta": "检查我的时间线", "cta_endpoint": "resume_page"},
    {"title": "模拟面试", "theme": "面试演练", "text": "面试前用职途 AI 模拟一题，把自己的回答念出来回放，比背稿有用。",
     # 文案说的是"练一题"，落点必须是单题训练场：指向 interview_start 会要求
     # 简历/JD，还会把进行中的面试清空，与这句文案对不上。
     "cta": "今天就练一题", "cta_endpoint": "train_home"},
]

# 期号锚点：取整份改造首次提交基线日（2026-09-22 前的一版）。VOL = 今天距锚点的天数 + 1，
# 使期号每天都在递增（昨天 VOL.21 → 今天 VOL.22），与主题取模轮换无关、纯按日期单调增长。
_VOL_ANCHOR = date(2026, 9, 1)
_WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _daily_tip() -> dict:
    """按今天日期挑一条小贴士，附「日报感」报头：真实日期、星期、连续期号、当日主题。

    实现要点：
    - 主题按「星期几」锚定：weekday()（周一=0…周日=6）正好对应 _DAILY_TIPS 下标 0-6，
      于是「今天是星期二 → 今日主题=关键词对齐」成为成立的可验证事实（而非随机）。
    - 展示期号 VOL 用日期差连续递增（昨天 VOL.21，今天 VOL.22），让人一眼确认「每天都更新」。
    - 均自包含、不读磁盘、可打进 exe。
    """
    today = date.today()
    wd = today.weekday()  # 周一=0 … 周日=6
    tip = dict(_DAILY_TIPS[wd])
    tip["weekday"] = _WEEKDAY_CN[wd]
    tip["date_str"] = f"{today.year}年{today.month}月{today.day}日"
    tip["vol"] = max(1, today.toordinal() - _VOL_ANCHOR.toordinal() + 1)
    tip["index"] = wd + 1
    tip["total"] = len(_DAILY_TIPS)
    return tip


def _daily_tips_rotated() -> list:
    """头条轮播序列：把 7 条素材「今日锚定那条排首位」，其余按原序轮播。

    让首页顶部像新闻快讯那样逐条循环展示全部技巧；第 1 条即今天的主题，
    保留「日期 + 星期 + VOL」与当日主题的真实感，同时可滚动浏览全部内容。
    返回带报头信息的完整 dict 列表（每项含 theme/title/text/cta/cta_endpoint/index/total）。
    """
    today = date.today()
    wd = today.weekday()
    items = []
    total = len(_DAILY_TIPS)
    for i in range(total):
        src = _DAILY_TIPS[(wd + i) % total]  # 从今日下标起循环
        item = dict(src)
        item["index"] = (wd + i) % total + 1
        item["total"] = total
        items.append(item)
    return items


def _export_font_status():
    """PDF 导出用的中文字体探测结果（缓存；启动时已探测过一次）。"""
    from services import export

    return export.cjk_font_status()


def _export_pdf_hint():
    """缺中文字体时导出页上的白话提示（字体齐全时不会显示）。"""
    from services import export

    return export.PDF_FONT_MISSING_HINT


@app.context_processor
def inject_globals():
    """注入全局模板变量：合规警示 + 顶部步骤条状态（供 steps_bar 宏回溯跳转用）。"""
    data = _get_session()
    # 各步骤"已完成"判定（会话中已有对应结果，不重新调用大模型）
    done = {
        1: bool((data.get("resume_plain") or data.get("resume_raw") or "").strip()),
        2: bool(data.get("diagnosis")),
        3: bool(data.get("match")),
        4: bool(data.get("report")),
        5: bool(data.get("optimized") and str(data.get("optimized")).strip()),
    }
    # 每个步骤的结果页路由（GET，仅读取会话）
    # 全部指向只读回溯路由（均从会话读结果，不重新调用大模型）
    link = {
        1: "resume_result",
        2: "diagnosis_result",
        3: "match_result",
        4: "interview_result",
        5: "optimize_result",
    }
    labels = {
        1: "上传简历",
        2: "简历诊断",
        3: "岗位匹配",
        4: "模拟面试",
        5: "简历优化",
    }
    # 构造 5 个 step 项；state 由模板的 steps_bar(current) 在渲染时根据 current 判定，
    # 这里只提供 done 布尔 + link，供宏区分可点击(<a>)与不可点击(<span title=提示>)。
    # 每步做的怎么样：用户唯一能感知"我变好了"的证据，就是这几个数字。
    # 只显示已有的，缺的不编造。
    detail = {}
    _diag = data.get("diagnosis") or {}
    if isinstance(_diag, dict) and _diag.get("score") is not None:
        detail[2] = f"{_diag.get('score')} 分"
    _match = data.get("match") or {}
    if isinstance(_match, dict) and _match.get("score") is not None:
        detail[3] = f"匹配 {_match.get('score')}"
    _report = data.get("report") or {}
    if isinstance(_report, dict) and _report.get("overall_score") is not None:
        detail[4] = f"{_report.get('overall_score')} 分"
    # 第 4 步没做完但已经答过题：把"去模拟面试"换成"继续（第 N/M 题）"
    _state = data.get("interview_state") or {}
    _ex = _state.get("exchanges") or [] if isinstance(_state, dict) else []
    if _ex and not done[4]:
        _answered = sum(1 for e in _ex if (e.get("turns") or []) and (e.get("answer") or "").strip())
        if _answered:
            detail[4] = f"已答 {_answered}/{len(_ex)} 题"

    step_states = [
        {"num": i, "label": labels[i], "link": link[i], "done": done[i],
         "detail": detail.get(i, "")}
        for i in range(1, 6)
    ]
    # 复盘入口是否显示：读一次本机 history.json（≤20 条，很小），只用来决定
    # 顶栏/面试页要不要出现链接。读失败一律当"没有"，不要因为一个装饰性入口把页面搞挂。
    try:
        from store import history as _history
        has_history = bool(_history.load_all())
    except Exception:
        has_history = False
    return {
        "ai_disclaimer": "AI 生成内容仅供参考，请人工复核。",
        "step_states": step_states,
        "has_history": has_history,
        "has_api_key": bool(config.SILICONFLOW_API_KEY),
        # 截取提示由会话数据决定（简历/JD 超长时写入），匹配结果页等需要展示；
        # resume_view 仍用显式 render 参数覆盖这里的值。
        "trunc_note": data.get("trunc_note") or "",
        # 服务商展示信息（名称/控制台地址/申请提示）：首页「没 Key」引导卡片用，
        # 跟着当前服务商走，避免写死某一家把用户引到错误的地方申请 Key。
        "provider": config.provider_info(),
        # PDF 导出前的中文字体自检（2027-01-01）：缺字体时导出页先给白话提示，
        # 而不是让用户下载到一份中文显示不出来 / 被省略的 PDF。
        "pdf_font_ok": _export_font_status()["ok"],
        "pdf_font_hint": _export_pdf_hint(),
        # 表单要能选服务商（Key 是哪家申请的），所以把内置几家的展示信息都给到页面；
        # 当前生效那家由 provider.key 决定默认选中项。
        "provider_options": [
            config.provider_info("siliconflow"),
            config.provider_info("deepseek"),
            config.provider_info("zhipu"),
            config.provider_info("moonshot"),
            config.provider_info("dashscope"),
        ],
        # 设置页下拉：内置几家 + 任意 OpenAI 兼容平台。与 provider_options
        # 分开是因为首页引导卡片只该推荐有统一控制台的内置服务商；
        # custom 的 console_url 为空，混进去会渲染出空链接。
        "provider_choices": [
            config.provider_info("siliconflow"),
            config.provider_info("deepseek"),
            config.provider_info("zhipu"),
            config.provider_info("moonshot"),
            config.provider_info("dashscope"),
            config.provider_info("custom"),
        ],
        # 预设只给界面「一键填地址/模型」用，不落盘；见 config.CUSTOM_PRESETS。
        "custom_presets": config.CUSTOM_PRESETS,
        # 端口从 app.config 读而非模块全局 app_port：pyinstaller/双模块路径下
        # 全局变量可能被 `__main__` 与 `app` 两份各自持有，config 是 Flask 实例
        # 自带的、路由注册到哪个实例就一致；_pick_port 在 __main__ 分支写入。
        "app_port": app.config.get("PORT", app_port),
        "app_version": config.APP_VERSION,  # 页脚版本号：唯一来源 config.APP_VERSION
        # 演示模式横幅只出现在 /__dev/*：普通用户页面上写「快照数据」既不相关，
        # 也会让人误以为整个产品都在用假数据。is_dev_page 由请求路径判定，
        # 不要求每个开发者模板各自传一遍。
        "demo_mode": bool(getattr(config, "DEMO_MODE", False)),
        "is_dev_page": request.path.startswith("/__dev"),
        # 导航里的链接全部指向开发者端路由。DEV_MODE 关闭时这些路由根本没注册，
        # 直接在模板里 url_for 会让 /__dev 的 404 页自己报 500；用已注册端点
        # 作为开关，比再复制一份配置判断更贴近事实。
        "dev_console_enabled": "dev_opc_home" in app.view_functions,
        "daily_tip": _daily_tip(),  # E5-① 今日一格：每日自动轮换，自包含不读磁盘（exe 内无知识库目录）
        "daily_news": _daily_tips_rotated(),  # 头条轮播序列：今日条排首、其余循环（同上自包含）
    }


# ---------- 跨站防护 + Host 校验 ----------
# 这个应用跑在 127.0.0.1 上，没有登录、没有 CSRF token。浏览器里任何一个网页
# 都可以向 localhost 提交表单——实测能改写保存的接口地址，之后用户的简历就会被
# 发到那台服务器。这不是理论风险，是"打开一个恶意网页就中招"。
#
# 2027-01-01 审核修复：
#  1) 写请求（除 GET/HEAD/OPTIONS 外全部）带 Origin/Referer 时，必须来自本机，
#     而且端口要是本程序在用的端口——以前只比主机名，同机的 localhost:8080
#     之类的页面也能发写请求；也没有 Origin/Referer 的请求（curl、测试、脚本）
#     仍放行：它们不是浏览器发起的，防护针对的恰恰是浏览器。
#  2) 校验 Host：只接受 127.0.0.1 / localhost / ::1。防 DNS 重绑定——恶意域名
#     解析到 127.0.0.1 后能让浏览器把本机服务当成同源站点读/写。
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# 浏览器给的「请求来自哪」：same-origin（自己页面里发的）与 none（地址栏/书签/程序打开）
# 放行；cross-site / same-site（别的站点、别的端口）一律拒。2027-01-02 验收修复 P1-3：
# 以前只按路径白名单挡了三个会调模型的页面，漏了 /interview/start、/health 等，
# 恶意页面用 <img> 就能在用户会话里触发真实计费调用。
_ALLOWED_FETCH_SITES = {"same-origin", "none"}


def _url_port(url: str, default: int = 0) -> int:
    """从 URL 取端口；缺省时按 scheme 给 80/443。取不到返回 default。"""
    try:
        p = urlparse(url)
    except Exception:
        return default
    try:
        if p.port:
            return p.port
    except ValueError:
        return default
    if p.scheme == "https":
        return 443
    if p.scheme == "http":
        return 80
    return default


def _app_running_port() -> int:
    """本程序实际在用的端口（与 inject_globals 的取值口径一致）。"""
    try:
        return int(app.config.get("PORT") or app_port or 5000)
    except Exception:
        return 5000


def _deny_page(msg: str, code: int = 403):
    return (
        render_template("error.html", msg=msg, code=code),
        code,
    )


@app.before_request
def _reject_cross_site_write():
    # Host 校验：只认本机主机名（无 Host 头按本机处理——测试客户端可能不带）。
    try:
        req_host = (urlparse("//" + (request.host or "")).hostname or "").lower()
    except Exception:
        req_host = ""
    if req_host and req_host not in _LOCAL_HOSTS:
        return _deny_page(
            "这个地址不对：职途 AI 只在本机运行，请用 127.0.0.1 或 localhost 访问。"
        )

    site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if request.method in _SAFE_METHODS:
        if site and site not in _ALLOWED_FETCH_SITES:
            return _deny_page("这个请求来自别的网页，已拒绝。请直接在程序窗口里操作。")
        # 浏览器预取/预渲染（同源也会发）：不能让它顺手触发一次模型调用。
        purpose = (
            request.headers.get("Sec-Purpose") or request.headers.get("Purpose") or ""
        ).lower()
        if "prefetch" in purpose or "prerender" in purpose:
            return _deny_page("预取请求不会触发分析，请回到程序窗口里操作。")
        return None
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if not origin:
        return None
    try:
        origin_host = (urlparse(origin).hostname or "").lower()
    except Exception:
        origin_host = ""
    if origin_host in _LOCAL_HOSTS:
        # 端口也要对：只接受「当前这次请求的端口」或「程序在用的端口」。
        # 同机其它端口的页面（比如本地起的另一个 dev server）不算同源。
        origin_port = _url_port(origin, -1)
        if origin_port in (_url_port(request.host_url, -2), _app_running_port()):
            return None
    return _deny_page("这次请求来自别的网页，已拒绝。请直接在程序窗口里操作。")


# ---------- 模板过滤器 ----------
# 模型偶尔会返回超出 0-100 的分数，或者干脆没给分数（实测见过 120 和空值）。
# 直接塞进模板会变成"进度条 120%"（溢出容器）和"圆环里写着 None"。
def _score_text(value) -> str:
    try:
        n = int(float(value))
    except Exception:  # noqa: BLE001 —— 含 Jinja Undefined：缺失一律显示破折号
        return "—"
    return str(max(0, min(100, n)))


def _score_pct(value) -> int:
    try:
        n = int(float(value))
    except Exception:  # noqa: BLE001 —— 同上
        return 0
    return max(0, min(100, n))


app.jinja_env.filters["score_text"] = _score_text
app.jinja_env.filters["score_pct"] = _score_pct


# ---------- 错误处理 ----------
# Flask 3.1 默认把表单体上限压在 500KB（MAX_FORM_MEMORY_SIZE）。中文经 URL 编码后
# 一个字约 9 字节，于是「粘贴 6 万字的简历」在进入路由之前就被框架挡下，
# 用户看到的是英文页 "Request Entity Too Large"——一个没有出口的死胡同。
# 产品自己本来有 50000 字的上限和中文提示，让那条先说话即可。
app.config["MAX_FORM_MEMORY_SIZE"] = 8 * 1024 * 1024   # 8MB：远大于任何合法输入
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024    # 64MB：给文件上传留余量


@app.errorhandler(413)
def on_413(e):
    """兜底：万一还是超了（例如上传了超大文件），也要说人话。"""
    return (
        render_template(
            "error.html",
            msg="这次提交的内容太大了。简历请精简到 5 万字以内，或直接上传文件。",
            code=413,
        ),
        413,
    )


@app.errorhandler(405)
def on_405(e):
    return render_template("error.html", msg="这个页面不接受直接打开，请从首页重新进入。", code=405), 405


@app.errorhandler(500)
def on_500(e):
    return render_template("error.html", msg=str(e)), 500


@app.errorhandler(404)
def on_404(e):
    """404 也要给出路：开发者端有个容易记错的地址（/dev 而不是 /__dev）。"""
    path = (request.path or "").lower()
    if path.startswith(("/dev", "/__dev")):
        return (
            render_template(
                "error.html",
                msg=(
                    "开发者端的地址是 /__dev（两个下划线）。"
                    + ("" if config.DEV_MODE else "而且现在没有开启开发者端："
                       "需要以 --dev 参数启动。")
                ),
                code=404,
            ),
            404,
        )
    return render_template("error.html", msg="页面不存在", code=404), 404


@app.route("/dev")
@app.route("/dev/")
@app.route("/dev/<path:rest>")
def dev_alias(rest: str = ""):
    """有人会手敲 /dev。给个重定向，别让人对着"页面不存在"发愣。"""
    if not config.DEV_MODE:
        return (
            render_template(
                "error.html",
                msg=(
                    "开发者端没有开启：它需要以 --dev 参数启动"
                    "（演示时再加 --demo，用预先存好的样例而不是联网抓取）。"
                ),
                code=404,
            ),
            404,
        )
    target = "/__dev/" + rest if rest else "/__dev"
    return redirect(target)



def _pick_port(preferred: int = 5000) -> int:
    """端口自检：preferred 被占用则按序尝试下一端口。

    返回实际可用端口。占用检测用「尝试独占监听」的方式，避免主动探测被安全软件
    拦截；探测失败即视为端口被占用（旧版本 exe 正在运行等）。
    """
    for port in range(preferred, preferred + 20):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", port))
            finally:
                s.close()
            return port
        except OSError:
            continue
    return port  # 20 个都被占，仍用最后一次尝试的端口，交由 run 报错


def _warn(title: str, message: str):
    """给用户的提示：优先 Windows 原生弹框；无 GUI/测试环境用 print 兜底。

    --windowed 打包的 exe 没有控制台，print 不可见，因此必须弹框。
    ZT_HEADLESS=1（自动化测试用）时只 print、不弹框。
    """
    if os.environ.get("ZT_HEADLESS") == "1":
        print("[" + title + "] " + message)
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, title, 0x40)  # 0x40 = MB_ICONINFORMATION
    except Exception:
        try:
            print("[" + title + "] " + message)
        except Exception:
            pass


def _open_browser(port: int = 5000):
    """延迟打开默认浏览器到首页（在选中端口上）。无头测试下不打开。"""
    if os.environ.get("ZT_HEADLESS") == "1":
        return
    import threading
    import webbrowser

    # 用 --dev 启动时直接把浏览器落到控制台，而不是首页：
    # 开发者打开这个实例就是为了看账本，而不是再点一次自己的产品。
    url = f"http://127.0.0.1:{port}/__dev" if config.DEV_MODE else f"http://127.0.0.1:{port}/"

    def _go():
        for _ in range(30):
            try:
                import urllib.request

                urllib.request.urlopen(url, timeout=0.5)
                webbrowser.open(url)
                return
            except Exception:
                time.sleep(0.5)

    threading.Thread(target=_go, daemon=True).start()


# ---------- 路由装配（import 阶段执行，测试依赖 `import app` 拿到完整路由） ----------
# web/ 各流程模块与 routes_analyze 顶层不 import app（避免循环依赖），
# 各自暴露 register(app, deps)，仅在 app 构造完成后被这里调用，
# 把 handler 挂到同一个 Flask 实例。
#
# 依赖注入（deps）：web/ 与 routes_analyze 内部一律不再 `from app import ...`，
# 改为从 deps 取。
# 根治「python app.py 双模块副本」：app.py 以 __main__ 执行时若 routes 模块内部
# `from app import _get_session` 会触发 app.py 作为 app 模块二次执行，产生两套
# _SESSIONS —— 路由写入一份、context_processor(inject_globals) 读另一份，
# 导致步骤条 done 永远读空（回溯跳转失效）。deps 全部取自已执行的当前模块作用域，
# 保证 inject_globals 与路由处理器引用同一份会话存储（import app 与 python app.py
# 两条路径均一致）。
# 知识库 /kb 对普通用户放开。
_APP_DEPS = {
    "_SESSIONS": _SESSIONS,
    "_SESSIONS_LOCK": _SESSIONS_LOCK,  # 会话锁：与 _SESSIONS 同源注入，保证所有模块持同一把锁
    "_get_session": _get_session,
    "_new_session": _new_session,
    "_cleanup_expired": _cleanup_expired,
    "_flash_redirect": _flash_redirect,
    "_gen_id": _gen_id,
    "_default_tmp_dir": _default_tmp_dir,
}

import web.home
import web.feedback
import web.resume
import web.flow
import web.interview
import web.trainer
import web.report
import web.system
import routes_analyze

web.home.register(app, deps=_APP_DEPS)
web.feedback.register(app, deps=_APP_DEPS)
web.resume.register(app, deps=_APP_DEPS)
web.flow.register(app, deps=_APP_DEPS)
web.interview.register(app, deps=_APP_DEPS)
web.trainer.register(app, deps=_APP_DEPS)
web.report.register(app, deps=_APP_DEPS)
web.system.register(app, deps=_APP_DEPS)
routes_analyze.register(app, deps=_APP_DEPS)


def _register_dev_console(app, deps=None) -> bool:
    """开发者端门控：关闭时连模块都不 import，/__dev 不存在 → 标准 404。

    为什么把 import 放进函数：只要顶层写了 `import web.opc`，无论是否注册，
    模块里的路由/模板路径/依赖就已经进了进程；「门控」就只剩下一个 URL 判断，
    以后任何一次误注册都会把开发者端暴露给普通用户。
    """
    if not config.DEV_MODE:
        return False
    import web.opc

    web.opc.register(app, deps=deps or _APP_DEPS)
    return True


_DEV_CONSOLE_ON = _register_dev_console(app, _APP_DEPS)

def _intel_autofetch_enabled() -> bool:
    """情报自动抓取的开关（默认开）。

    自动化测试显式设 ZT_INTEL_AUTOFETCH=0：否则每个 ZT_DEV=1 的子进程都会
    真的访问外网，违背「单测全部离线」的前提。
    --run-once 自己会跑完整流水线（含采集），启动时再预热一次就是抢跑。
    """
    if "--run-once" in sys.argv[1:]:
        return False
    value = (os.environ.get("ZT_INTEL_AUTOFETCH") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def _warm_intel() -> None:
    """后台抓一次行业动态。失败只记日志——它不在任何页面的关键路径上。"""
    try:
        from services import intel

        intel.refresh()
    except Exception as exc:  # noqa: BLE001 —— 抓取失败不能让启动或页面受影响
        app.logger.warning("行业动态抓取失败（不影响页面）：%s: %s", type(exc).__name__, exc)


def _run_once_main() -> int:
    """`--run-once`：无窗口跑一次整条流水线（采集→筛选∥自查→工单），当天跑过就跳过。

    这是 Windows 任务计划用的入口：登录时 + 每天 08:00 兜底两条触发可能一天里
    都来一次，所以用「今天的自迭代记录有没有」去重，保证一天只跑一次。
    不监听端口、不开浏览器；失败返回非 0 让任务计划能看到。
    """
    try:
        from services import iteration_log, pipeline_run

        if iteration_log.has_today_record():
            print("[run-once] 今天已经跑过，跳过。", flush=True)
            return 0
        pipeline_run.start_run(force=True)
        timeout = float(os.environ.get("ZT_RUN_ONCE_TIMEOUT") or 240)
        if not pipeline_run.wait_idle(timeout=timeout):
            print(f"[run-once] 等了 {timeout:.0f} 秒还没跑完，退出。", flush=True)
            return 1
        state = pipeline_run.status()
        ticket = (state.get("stages") or {}).get("ticket") or {}
        ok = ticket.get("state") == "done"
        print(
            f"[run-once] {'完成' if ok else '失败'}："
            f"{ticket.get('headline') or ''} {ticket.get('detail') or ''}".strip(),
            flush=True,
        )
        return 0 if ok else 1
    except Exception as exc:  # noqa: BLE001 —— 任务计划靠退出码判断成败
        print(f"[run-once] 失败：{type(exc).__name__}: {exc}", flush=True)
        return 1


if config.DEV_MODE:
    # 开发者端启动即跑一遍只读检查器并缓存：打开 /__dev/daily 不必等按钮。
    # 这里不跑单测，只读 README/本机账本/模板，几十毫秒；dev 关闭时整段不执行。
    import web.opc

    web.opc.warm_daily()

    # 第四段（采集）每天第一次启动时抓一次；refresh() 自带当天缓存判断，
    # 所以同一天重启也不会重复联网。放后台线程：最坏 8 秒超时，绝不能拖住启动。
    # 演示模式不预热：快照随用随读，没必要在启动时白等 3.4 秒模拟耗时。
    if _intel_autofetch_enabled() and not config.DEMO_MODE:
        threading.Thread(
            target=_warm_intel,
            name="intel-refresh",
            daemon=True,
        ).start()


# ---------- 入口 ----------
if __name__ == "__main__":
    # 任务计划调用的无窗口模式：跑一次流水线就退出（不监听端口、不开浏览器）。
    if "--run-once" in sys.argv[1:]:
        raise SystemExit(_run_once_main())

    # 打包 exe / 源码运行：无论是否有 Key，服务都照常启动。
    # 无 Key 时由首页的「设置 API Key」网页兜底（替代 tkinter 弹窗，exe 下更可靠）。

    # 端口自检：5000 被占用（旧版 exe 仍在运行）则自动切到 5001 等下一可用端口，
    # 并弹框提示用户，而不是直接崩溃。端口写入 app.config["PORT"]（inject_globals
    # 从 config 读，避免依赖模块全局 app_port —— 双模块路径下可能读到另一份副本的旧值）。
    port = _pick_port(5000)
    app_port = port
    app.config["PORT"] = port
    if port != 5000:
        _warn(
            "端口已被占用",
            "检测到旧版本（或另一实例）正在运行并占用 5000 端口，\n"
            f"已自动改用端口 {port} 启动。\n\n"
            "为避免误连旧缓存，建议：关闭之前打开的所有职途AI窗口，再重新双击启动。",
        )

    # 启动自检：PDF 导出用的中文字体。缺了当场在控制台说一句，导出页（读同一份结果）
    # 也会在「下载 PDF」旁边提示改用 Word——别让用户下载到一份中文全看不到的 PDF。
    _font_status = _export_font_status()
    if not _font_status["ok"]:
        print("[字体] 没有找到中文字体：导出 PDF 里的中文会显示不出来；导出页会提示改用 Word。", flush=True)

    # 开发者端提示：只在门控真的打开时打印，避免普通用户误以为进了开发模式。
    # 打包 exe 是 --windowed（无控制台），这行看不到；因此 /__dev 页面顶部还有
    # 一条常驻的「开发者端 · 只在 --dev 启动时存在」，两种运行方式都不会误判。
    if config.DEV_MODE:
        print("", flush=True)
        print("=" * 64, flush=True)
        print(f"[DEV] 开发者端已开启：http://127.0.0.1:{port}/__dev", flush=True)
        print("      这是开发模式；不带 --dev 或 ZT_DEV=1 启动时该地址不存在。", flush=True)
        if config.DEMO_MODE:
            print(
                "[DEMO] 演示模式：采集/筛选读快照，自查/工单真实运行；不联网。",
                flush=True,
            )
            print(f"       演示脚本：http://127.0.0.1:{port}/__dev/demo", flush=True)
        print("=" * 64, flush=True)

    # 打包/常驻运行时自动打开浏览器（选中端口）；debug 模式不自动开（便于开发）
    if not app.debug:
        _open_browser(port)

    # threaded=True 显式写出来：界面里有几个几十秒的重活（完整自检约 37 秒、
    # 流水线约 4 秒），单线程会把期间所有请求堵住——用户看到的就是
    # "正在启动 AI 分析…"一直不动。Flask 默认就是 True，这里固定它。
    app.run(host="127.0.0.1", port=port, debug=app.debug, threaded=True)
