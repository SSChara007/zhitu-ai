# -*- coding: utf-8 -*-
"""结果页可视化：纯函数把已有数据拼成内联 SVG。

设计约束（与产品离线卖点一致）：
- 只用标准库，不引任何前端图表库；服务端出 SVG，模板 `| safe` 内联。
- 不碰 Flask、不读文件、不调模型：入参就是会话里已经算好的结果。
- 所有用户文本（题干、追问、关键词、题型）先转义再进 SVG，避免一段带 `<`
  的简历把整页结构撑坏。
- 数据缺失/为空一律返回空串，由模板 `{% if viz %}` 决定是否渲染。
"""
from xml.sax.saxutils import escape

from services.diagnosis import normalize_category as norm_category

# ---------- 视觉常量（与深空主题一致） ----------
BG = "#0d1424"
TEXT = "#e8edf7"
MUTED = "#97a4bd"
CYAN = "#22d3ee"
PURPLE = "#7c5cff"
RED = "#f87171"
AMBER = "#fbbf24"
GREEN = "#34d399"
FOLLOWUP_TEXT = "#a5f3fc"
FONT = "Microsoft YaHei, PingFang SC, sans-serif"

VIEW_W = 1120


# ---------- 基础工具 ----------

def _text(value) -> str:
    """把任意值整理成单行文本（SVG 的 <text> 不认换行）。"""
    s = str(value or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return " ".join(s.split())


def _truncate(value, limit: int) -> str:
    s = _text(value)
    return s[:limit] + "…" if len(s) > limit else s


def _num(value):
    """尽量转成有限数字；失败返回 None。布尔值不算分数。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n or n in (float("inf"), float("-inf")):
        return None
    return n


def _fmt_num(value) -> str:
    n = _num(value)
    if n is None:
        return "—"
    if n.is_integer():
        return str(int(n))
    return f"{n:.1f}".rstrip("0").rstrip(".")


def _clamp_score(value) -> float:
    n = _num(value)
    if n is None:
        return 0.0
    return max(0.0, min(100.0, n))


def _txt(x, y, content, size=13, color=MUTED, weight=None, anchor=None, role=None) -> str:
    """生成一个已转义的 <text> 元素。

    role 只给流水线拓扑的活节点用：前端靠 data-role 定位 headline/detail/
    elapsed，不用猜第几个 <text>。其它图不传 role，输出与以前完全一致。
    """
    attrs = [f'x="{x}"', f'y="{y}"', f'font-size="{size}"', f'fill="{color}"']
    if weight:
        attrs.append(f'font-weight="{weight}"')
    if anchor:
        attrs.append(f'text-anchor="{anchor}"')
    if role:
        attrs.append(f'data-role="{role}"')
    return f"<text {' '.join(attrs)}>{escape(_text(content))}</text>"


def _svg_open(height: int, label: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {VIEW_W} {height}" '
        f'width="100%" preserveAspectRatio="xMidYMid meet" role="img" '
        f'aria-label="{escape(label)}" font-family="{FONT}">'
        f'<rect width="{VIEW_W}" height="{height}" rx="16" fill="{BG}"/>'
    )


# ---------- 1) 面试逐题得分条带 ----------

SCORE_TOP = 96          # 标题区
SCORE_ROW_H = 56        # 每题行高
SCORE_FOOT = 58         # 脚注区
SCORE_BAR_X = 390
SCORE_BAR_W = 560
SCORE_BAR_H = 11


def score_strip(report: dict, questions: list[dict]) -> str:
    """报告页：每道题的得分条形（含平均分虚线、最高/最低题）。"""
    report = report if isinstance(report, dict) else {}
    questions = [q for q in questions if isinstance(q, dict)] if isinstance(questions, list) else []
    per_question = report.get("per_question")
    if not questions or not isinstance(per_question, list):
        return ""

    scored_by_id = {}
    for item in per_question:
        if isinstance(item, dict) and item.get("id") is not None:
            scored_by_id[str(item.get("id"))] = item

    rows = []
    for i, q in enumerate(questions):
        entry = None
        if q.get("id") is not None:
            entry = scored_by_id.get(str(q.get("id")))
        # id 对不上时退回同位置匹配，尽量不让数据整块消失
        if entry is None and i < len(per_question) and isinstance(per_question[i], dict):
            entry = per_question[i]
        score = _num(entry.get("score")) if isinstance(entry, dict) else None
        rows.append((i + 1, _text(q.get("q")), score))

    scored = [r for r in rows if r[2] is not None]
    if not scored:
        return ""

    avg_raw = sum(r[2] for r in scored) / len(scored)
    highest = max(scored, key=lambda r: r[2])
    lowest = min(scored, key=lambda r: r[2])
    subtitle = (
        f"平均 {_fmt_num(round(avg_raw, 1))} 分 · "
        f"最高第 {highest[0]} 题（{_fmt_num(highest[2])}）· "
        f"最低第 {lowest[0]} 题（{_fmt_num(lowest[2])}）"
    )

    height = SCORE_TOP + len(rows) * SCORE_ROW_H + SCORE_FOOT
    parts = [_svg_open(height, "面试逐题得分")]
    parts.append(_txt(24, 38, "面试逐题得分", 20, TEXT, "bold"))
    parts.append(_txt(24, 66, subtitle, 13, MUTED))

    # 平均分虚线：一条竖线贯穿所有题行
    avg_x = SCORE_BAR_X + SCORE_BAR_W * _clamp_score(avg_raw) / 100.0
    parts.append(
        f'<line x1="{avg_x:.1f}" y1="{SCORE_TOP}" x2="{avg_x:.1f}" '
        f'y2="{SCORE_TOP + len(rows) * SCORE_ROW_H}" stroke="{MUTED}" '
        f'stroke-width="1" stroke-dasharray="3 4" opacity="0.6"/>'
    )

    for number, stem, score in rows:
        top = SCORE_TOP + (number - 1) * SCORE_ROW_H
        if score is None:
            color = MUTED
            fill_w = 0.0
            score_text = "—"
        else:
            if score >= 70:
                color = GREEN
            elif score >= 50:
                color = AMBER
            else:
                color = RED
            fill_w = SCORE_BAR_W * _clamp_score(score) / 100.0
            score_text = _fmt_num(score)

        parts.append(_txt(24, top + 18, f"第 {number} 题", 12, MUTED))
        parts.append(_txt(24, top + 38, _truncate(stem, 22), 13, TEXT))
        parts.append(
            f'<rect x="{SCORE_BAR_X}" y="{top + 26}" width="{SCORE_BAR_W}" '
            f'height="{SCORE_BAR_H}" rx="{SCORE_BAR_H / 2}" fill="rgba(255,255,255,.06)"/>'
        )
        if fill_w > 0:
            parts.append(
                f'<rect class="zt-viz-bar" style="--i:{number - 1}" '
                f'x="{SCORE_BAR_X}" y="{top + 26}" width="{fill_w:.1f}" '
                f'height="{SCORE_BAR_H}" rx="{SCORE_BAR_H / 2}" fill="{color}"/>'
            )
        parts.append(
            _txt(SCORE_BAR_X + SCORE_BAR_W + 16, top + 36, score_text, 17, color, "bold")
        )

    parts.append(
        _txt(
            24,
            height - 24,
            "低于 50 分的题，建议先在报告页用「深度训练」把这类题练透，再回来重答一遍。",
            12.5,
            MUTED,
        )
    )
    parts.append("</svg>")
    return "".join(parts)


# ---------- 2) 简历体检卡 ----------

HEALTH_LEFT_X = 24
HEALTH_TRACK_X = 132
HEALTH_TRACK_W = 300
HEALTH_COUNT_X = 444
HEALTH_RIGHT_X = 600
HEALTH_COL_TITLE_Y = 96
HEALTH_ROW_TOP = 112
HEALTH_ROW_H = 38
HEALTH_CHIP_TOP = 144
HEALTH_CHIP_H = 27
HEALTH_CHIP_GAP_X = 10
HEALTH_CHIP_STEP_Y = 36
CATEGORY_ORDER = ("缺量化", "关键词", "表达", "排版", "其他")


def health_card(diagnosis: dict, match: dict) -> str:
    """匹配页：左边问题类别分布，右边岗位要求缺口。"""
    diagnosis = diagnosis if isinstance(diagnosis, dict) else {}
    match = match if isinstance(match, dict) else {}
    issues = diagnosis.get("issues")
    if not match or not isinstance(issues, list) or not issues:
        return ""

    total = len(issues)
    counts = {cat: 0 for cat in CATEGORY_ORDER}
    for issue in issues:
        cat = norm_category(issue.get("category")) if isinstance(issue, dict) else "其他"
        counts[cat] = counts.get(cat, 0) + 1
    drawn = [(cat, counts[cat]) for cat in CATEGORY_ORDER if counts.get(cat, 0) > 0]

    matched = match.get("matched_keywords")
    missing = match.get("missing_keywords")
    matched = matched if isinstance(matched, list) else []
    missing = missing if isinstance(missing, list) else []
    missing_words = [_text(w) for w in missing if _text(w)]
    hit_n = len(matched)
    miss_n = len(missing)

    parts = []
    # 先按内容估算高度，再拼 SVG 头（避免二次遍历）
    left_bottom = HEALTH_ROW_TOP + len(drawn) * HEALTH_ROW_H
    shown_chips = missing_words[:9]
    extra_n = len(missing_words) - len(shown_chips)

    chip_layout = []
    chip_x = HEALTH_RIGHT_X
    chip_y = HEALTH_CHIP_TOP
    for word in shown_chips:
        width = 14 + len(word) * 12.5
        if chip_x > HEALTH_RIGHT_X and chip_x + width > VIEW_W - 24:
            chip_x = HEALTH_RIGHT_X
            chip_y += HEALTH_CHIP_STEP_Y
        chip_layout.append((chip_x, chip_y, width, word))
        chip_x += width + HEALTH_CHIP_GAP_X
    right_bottom = HEALTH_CHIP_TOP if shown_chips else 132
    if shown_chips:
        right_bottom = chip_y + HEALTH_CHIP_H
    note_y = None
    if extra_n > 0:
        note_y = right_bottom + 18
        right_bottom = note_y + 4

    content_bottom = max(150, left_bottom, right_bottom)
    foot_y = content_bottom + 32
    height = int(foot_y + 28)

    parts.append(_svg_open(height, "简历体检"))
    parts.append(_txt(24, 38, "简历体检", 20, TEXT, "bold"))
    parts.append(_txt(24, 66, "左边是这份简历弱在哪 · 右边是这个岗位还差什么", 13, MUTED))

    # 左栏：问题分布
    parts.append(
        _txt(
            24,
            HEALTH_COL_TITLE_Y,
            f"问题分布 · 诊断 {_fmt_num(diagnosis.get('score'))} 分 · 共 {total} 条",
            14,
            TEXT,
            "bold",
        )
    )
    for i, (cat, count) in enumerate(drawn):
        top = HEALTH_ROW_TOP + i * HEALTH_ROW_H
        bar_w = HEALTH_TRACK_W * count / total
        color = RED if count * 2 >= total else AMBER
        parts.append(_txt(HEALTH_LEFT_X, top + 21, cat, 12.5, MUTED))
        parts.append(
            f'<rect x="{HEALTH_TRACK_X}" y="{top + 12}" width="{HEALTH_TRACK_W}" '
            f'height="9" rx="4.5" fill="rgba(255,255,255,.06)"/>'
        )
        parts.append(
            f'<rect class="hc-bar" x="{HEALTH_TRACK_X}" y="{top + 12}" width="{bar_w:.1f}" '
            f'height="9" rx="4.5" fill="{color}"/>'
        )
        parts.append(_txt(HEALTH_COUNT_X, top + 21, f"{count} 条", 12, "#94a3b8"))

    # 右栏：岗位要求
    parts.append(
        _txt(
            HEALTH_RIGHT_X,
            HEALTH_COL_TITLE_Y,
            f"岗位要求 · 匹配 {_fmt_num(match.get('score'))} 分",
            14,
            TEXT,
            "bold",
        )
    )
    parts.append(
        f'<text x="{HEALTH_RIGHT_X}" y="124" font-size="13">'
        f'<tspan fill="{GREEN}">已命中 {hit_n} 项</tspan>'
        f'<tspan fill="{MUTED}" dx="16">·</tspan>'
        f'<tspan fill="{RED}" dx="16">还缺 {miss_n} 项</tspan>'
        f"</text>"
    )
    for cx, cy, width, word in chip_layout:
        parts.append(
            f'<rect class="hc-chip" x="{cx:.1f}" y="{cy}" width="{width:.1f}" '
            f'height="{HEALTH_CHIP_H}" rx="{HEALTH_CHIP_H / 2}" '
            f'fill="rgba(248,113,113,.10)" stroke="rgba(248,113,113,.32)"/>'
        )
        parts.append(
            _txt(
                cx + width / 2,
                cy + 18,
                word,
                12.5,
                "#fca5a5",
                anchor="middle",
            )
        )
    if note_y is not None:
        parts.append(
            _txt(
                HEALTH_RIGHT_X,
                note_y,
                f"…另有 {extra_n} 项，见匹配页完整表",
                12,
                MUTED,
            )
        )

    parts.append(
        _txt(
            24,
            foot_y,
            "口径：左边按诊断结果的问题类别计数（占比 = 该类条数 / 总问题数）；"
            "右边取岗位匹配对 JD 的逐条比对结果。",
            13,
            MUTED,
        )
    )
    parts.append("</svg>")
    return "".join(parts)


# ---------- 3) 迭代流水线拓扑 ----------

# 四个节点不是一条链：② 筛选与 ③ 自查并行，同时汇入 ④ 工单。
# 坐标刻意让 ②/③ 纵向对齐（同一列 = 同一条分支的两个端点），
# 再从右侧收拢到同一个汇合点——如果按 ①→②→③→④ 排成一行，语义就错了。
PIPE_NODE_W = 250
PIPE_NODE_H = 176
PIPE_POS = {
    "collect": (40, 290),
    "filter": (400, 120),
    "selfcheck": (400, 470),
    "ticket": (830, 290),
}
PIPE_MERGE_X = 792
PIPE_MERGE_Y = 378
PIPE_LEVEL_COLOR = {
    "ok": GREEN,
    "warn": AMBER,
    "bad": RED,
    "idle": MUTED,
}
# 运行状态只有四种；颜色与 level 分开，是因为「有降级」可以是 done，
# 但旧静态图仍要沿用 warn 的琥珀色。
# 运行中改用蓝色：#38bdf8 与琥珀（有问题）在暗底上一眼能分开，
# 之前两者都是暖色，节点在转的时候分不清"还在跑"还是"跑完但有问题"。
PIPE_STATE_COLOR = {
    "idle": MUTED,
    "running": "#38bdf8",
    "done": GREEN,
    "warn": AMBER,
    "failed": RED,
}
PIPE_LEVEL_STATE = {
    "ok": "done",
    # 降级/部分失败不再是"完成"：画成黄色，读者才知道这一步没完全正常。
    "warn": "warn",
    "bad": "failed",
    "idle": "idle",
}
PIPE_EMPTY_NODES = {
    "collect": {
        "number": "①", "label": "采集", "level": "idle",
        "headline": "今天还没抓取过", "lines": [], "note": "点『重新抓取』",
    },
    "filter": {
        "number": "②", "label": "筛选", "level": "idle",
        "headline": "还没有候选条目", "lines": [], "note": "未抓到",
    },
    "selfcheck": {
        "number": "③", "label": "自查", "level": "idle",
        "headline": "今天还没跑过", "lines": [], "note": "五个检查器都还没跑",
    },
    "ticket": {
        "number": "④", "label": "工单", "level": "idle",
        "headline": "还没生成", "lines": [], "note": "",
    },
}


def _text_width(value, size: float) -> float:
    """粗估一行文字的像素宽：中文按字号，西文/数字按 0.6 字号。

    SVG 没有自动折行；按字符数硬切会把「共 10 条」这种混排切成两行，
    看起来像数据断了。按宽度估算能让中英混排都留在同一行。
    """
    total = 0.0
    for char in str(value):
        total += size if ord(char) > 0x2E7F else size * 0.6
    return total


def _wrap_lines(value, max_width: float, size: float, max_lines: int = 1) -> list[str]:
    """按像素宽度折行，放不下时最后一行用省略号收尾。"""
    text = _text(value)
    if not text:
        return []
    lines = []
    while text and len(lines) < max_lines:
        cut = 0
        width = 0.0
        for index, char in enumerate(text):
            char_width = size if ord(char) > 0x2E7F else size * 0.6
            if width + char_width > max_width:
                break
            width += char_width
            cut = index + 1
        if cut == 0:
            cut = 1
        lines.append(text[:cut])
        text = text[cut:]
    if text and lines:
        last = lines[-1]
        while last and _text_width(last + "…", size) > max_width:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines


def _pipe_rows(node: dict) -> list[tuple[str, float, str, bool, str]]:
    """节点正文最多 5 行，并给前两行固定 data-role。

    前端轮询只会改 headline/detail/elapsed 三处；如果标题折行后角色跑到
    第二行，JS 就会改错文本。因此第一行标题固定 headline、第一行正文固定
    detail（即使为空也保留占位），其余行不再参与轮询。

    静态首屏仍沿用旧数据：node["lines"] + node["note"]。活状态由
    pipeline_graph(status=...) 换成 headline + detail，互不干扰。
    """
    level = str(node.get("level") or "idle")
    color = PIPE_LEVEL_COLOR.get(level, MUTED)
    body_width = PIPE_NODE_W - 36
    rows: list[tuple[str, float, str, bool, str]] = []

    for index, line in enumerate(_wrap_lines(node.get("headline"), body_width, 13.5, 2)):
        rows.append((line, 13.5, TEXT, True, "headline" if index == 0 else ""))

    if node.get("detail") is not None:
        detail_text = node.get("detail")
        extra_lines = []
        note = ""
    else:
        lines = [_text(line) for line in (node.get("lines") or []) if _text(line)]
        detail_text = lines[0] if lines else ""
        extra_lines = lines[1:]
        note = node.get("note") or ""

    detail_line = (_wrap_lines(detail_text, body_width, 13, 1) or [""])[0]
    rows.append((detail_line, 13, MUTED, False, "detail"))

    for line in extra_lines:
        rows.append((line, 13, MUTED, False, ""))
    # 备注只在黄/红时用状态色；绿色节点写「未含单元测试」不该看起来像警告。
    note_color = color if level in ("warn", "bad") else MUTED
    for line in _wrap_lines(note, body_width, 13, 2):
        rows.append((line, 13, note_color, False, ""))
    return rows[:5]


def _fmt_elapsed(value) -> str:
    """耗时统一写成 1.2s；没跑过返回空串，占位元素仍然保留。"""
    n = _num(value)
    if n is None:
        return ""
    return f"{max(0.0, n):.1f}s"


def _pipe_node(key: str, node: dict) -> str:
    x, y = PIPE_POS[key]
    level = str(node.get("level") or "idle")
    explicit_state = node.get("state")
    state = str(explicit_state or PIPE_LEVEL_STATE.get(level, "idle"))
    # 活节点用运行状态上色（灰/黄/绿/红）；静态首屏仍用旧 level 色，
    # 这样「有降级」的琥珀色不会被 done 的绿色覆盖。
    color = (
        PIPE_STATE_COLOR.get(state, MUTED)
        if explicit_state
        else PIPE_LEVEL_COLOR.get(level, MUTED)
    )
    number = _text(node.get("number") or "")
    label = _text(node.get("label") or key)
    # 工单是末端产物：更大的圆角 + 双线边框，和前面三个流程环节区分开。
    radius = 24 if key == "ticket" else 14
    parts = [
        f'<g class="pipe-node pipe-{level} st-{escape(state)}" '
        f'data-node="{escape(key)}" data-level="{escape(level)}" '
        f'data-stage="{escape(key)}">',
        f'<rect class="pipe-frame" x="{x}" y="{y}" width="{PIPE_NODE_W}" '
        f'height="{PIPE_NODE_H}" rx="{radius}" fill="#111a2e" stroke="{color}" '
        f'stroke-opacity=".55" stroke-width="1.5"/>',
    ]
    if key == "ticket":
        parts.append(
            f'<rect class="pipe-frame-inner" x="{x + 6}" y="{y + 6}" '
            f'width="{PIPE_NODE_W - 12}" height="{PIPE_NODE_H - 12}" rx="{radius - 6}" '
            f'fill="none" stroke="{color}" stroke-opacity=".28" stroke-width="1"/>'
        )
    parts += [
        # 顶部 4px 色条：与开发者端其它卡片同一套「颜色只占一条边」的语言。
        f'<rect class="pipe-accent" x="{x + 1}" y="{y + 1}" '
        f'width="{PIPE_NODE_W - 2}" height="4" rx="2" fill="{color}"/>',
        f'<circle class="pipe-state-dot" data-role="state-dot" '
        f'cx="{x + 30}" cy="{y + 35}" r="15" fill="{color}" fill-opacity=".14" '
        f'stroke="{color}" stroke-opacity=".5"/>',
        _txt(x + 30, y + 41, number, 15, color, "bold", "middle"),
        _txt(x + 54, y + 42, label, 19, TEXT, "bold"),
        # 耗时放在右上角，每 100ms 由前端本地自增；后端轮询只负责校准。
        _txt(
            x + PIPE_NODE_W - 18,
            y + 42,
            _fmt_elapsed(node.get("elapsed_s")),
            13,
            MUTED,
            anchor="end",
            role="elapsed",
        ),
        f'<line x1="{x + 18}" y1="{y + 54}" x2="{x + PIPE_NODE_W - 18}" '
        f'y2="{y + 54}" stroke="#243049" stroke-width="1"/>',
    ]
    for index, (content, size, fill, bold, role) in enumerate(_pipe_rows(node)):
        parts.append(
            _txt(
                x + 18,
                y + 78 + index * 22,
                content,
                size,
                fill,
                "bold" if bold else None,
                role=role or None,
            )
        )
    parts.append("</g>")
    return "".join(parts)


def _live_detail(stage: dict) -> str:
    """活节点的 detail：失败时把具体原因也带上，不能让图只写「0 个源可用」。

    前端 JS 里有同样的拼接；两处保持一致，首屏与轮询后的文本才不会跳。
    """
    detail = _text(stage.get("detail"))
    error = _text(stage.get("error"))
    if stage.get("state") == "failed" and error and error not in detail:
        detail = f"{detail} · {error}" if detail else error
    return _truncate(detail, 30)


def pipeline_graph(overview: dict, status: dict | None = None) -> str:
    """迭代流水线拓扑：采集 → 筛选 ┐
                                      ├→ 工单
                         自查 ────────┘

    纯 SVG、无第三方库；入参只含已汇总好的节点文案与状态。
    连线元素带 data-from / data-to，测试用它守住「②③ 两条独立路径汇入 ④」，
    防止以后被改回一条直线。

    status 是 services/pipeline_run.status() 的快照。传了就把节点切成活状态
    （class + headline/detail/elapsed）；不传则保持旧的静态首屏，旧调用和旧
    测试完全不受影响。
    """
    overview = overview if isinstance(overview, dict) else {}
    given = overview.get("nodes") if isinstance(overview.get("nodes"), dict) else {}
    nodes = {}
    for key, fallback in PIPE_EMPTY_NODES.items():
        value = given.get(key)
        nodes[key] = dict(value) if isinstance(value, dict) else dict(fallback)
        nodes[key].setdefault("number", fallback["number"])
        nodes[key].setdefault("label", fallback["label"])

    live = isinstance(status, dict) and bool(status.get("run_id"))
    if live:
        stages = status.get("stages") if isinstance(status.get("stages"), dict) else {}
        for key in ("collect", "filter", "selfcheck", "ticket"):
            stage = stages.get(key) if isinstance(stages.get(key), dict) else {}
            nodes[key]["state"] = str(stage.get("state") or "idle")
            nodes[key]["elapsed_s"] = stage.get("elapsed_s")
            headline = _text(stage.get("headline"))
            if headline:
                nodes[key]["headline"] = headline
            nodes[key]["detail"] = _live_detail(stage)
            # 静态数据里的 lines/note 是旧口径；活状态下只保留一份 detail，
            # 否则轮询改了 headline/detail，底下还挂着上一轮的行。
            nodes[key].pop("lines", None)
            nodes[key].pop("note", None)

    # 690 而不是 660：底部还有一行脚注（y=666），砍到 660 会把它切掉一半。
    height = 690
    parts = [_svg_open(height, "迭代流水线拓扑")]
    # 页面本身已经有「迭代流水线」大标题，图里再写一遍就是重复；
    # 这里只留一句读法说明，把垂直空间省给四个节点。
    parts.append(
        _txt(
            24,
            40,
            "② 筛选与 ③ 自查互不依赖，两条线在 ④ 左侧汇合。",
            13,
            MUTED,
        )
    )

    # 图例：颜色含义直接写在图上，不要求读者去翻其它页面。
    # 五档：绿=完成、蓝=运行中、黄=有问题（降级/未判定）、红=失败、灰=还没跑。
    # "运行中"原来和"降级"共用琥珀色，转起来时分不清是在跑还是出了问题。
    legend = (
        (GREEN, "完成"),
        ("#38bdf8", "运行中"),
        (AMBER, "有问题"),
        (RED, "失败"),
        (MUTED, "还没跑"),
    )
    legend_x = 24
    for color, label in legend:
        parts.append(
            f'<circle cx="{legend_x + 5}" cy="96" r="5" fill="{color}"/>'
        )
        parts.append(_txt(legend_x + 16, 100, label, 13, MUTED))
        legend_x += 24 + len(label) * 13.5 + 22

    # 连线先画，节点盖在上面，箭头不会压住卡片正文。
    parts.append(
        f'<defs><marker id="pipe-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{MUTED}"/></marker></defs>'
    )
    parts.append(
        f'<path class="pipe-edge" data-from="collect" data-to="filter" '
        f'd="M 290 378 C 345 378, 345 208, 400 208" fill="none" '
        f'stroke="{MUTED}" stroke-width="1.8" stroke-opacity=".8" '
        f'marker-end="url(#pipe-arrow)"/>'
    )
    # 两条线各自从 ②/③ 出发，在 (792, 378) 汇合后一起进入 ④。
    # 两条 path 都保留到 ④ 左边缘：数据上仍是两条独立连线，
    # 视觉上最后 38px 完全重合，读起来就是「并成一条」。
    parts.append(
        f'<path class="pipe-edge" data-from="filter" data-to="ticket" '
        f'd="M 650 208 C 735 208, 735 378, {PIPE_MERGE_X} 378 L 830 378" '
        f'fill="none" stroke="{MUTED}" stroke-width="1.8" stroke-opacity=".8" '
        f'marker-end="url(#pipe-arrow)"/>'
    )
    parts.append(
        f'<path class="pipe-edge" data-from="selfcheck" data-to="ticket" '
        f'd="M 650 558 C 735 558, 735 378, {PIPE_MERGE_X} 378 L 830 378" '
        f'fill="none" stroke="{MUTED}" stroke-width="1.8" stroke-opacity=".8" '
        f'marker-end="url(#pipe-arrow)"/>'
    )
    # 汇合点画一个青点 + 「汇合」二字：只有两条线确实走到这里才画，
    # 这是拓扑与「一条链」最直观的区别。
    parts.append(
        f'<circle class="pipe-merge" cx="{PIPE_MERGE_X}" cy="{PIPE_MERGE_Y}" r="7" '
        f'fill="{BG}" stroke="{CYAN}" stroke-width="2"/>'
    )
    parts.append(
        f'<circle cx="{PIPE_MERGE_X}" cy="{PIPE_MERGE_Y}" r="2.5" fill="{CYAN}"/>'
    )
    parts.append(_txt(PIPE_MERGE_X, 362, "汇合", 13, CYAN, "bold", "middle"))

    for key in ("collect", "filter", "selfcheck", "ticket"):
        parts.append(_pipe_node(key, nodes[key]))

    # 末端收尾：工单节点下面一条短线 + 终点文字，明确「到这里就结束了」，
    # 而不是让读者以为节点右侧还会继续延伸。这条线不参与拓扑数据。
    end_x = PIPE_POS["ticket"][0] + PIPE_NODE_W / 2
    end_y = PIPE_POS["ticket"][1] + PIPE_NODE_H
    parts.append(
        f'<line class="pipe-end-line" x1="{end_x}" y1="{end_y}" '
        f'x2="{end_x}" y2="{end_y + 26}" stroke="{CYAN}" stroke-width="1.5" '
        f'stroke-dasharray="3 4" stroke-opacity=".7"/>'
    )
    parts.append(
        f'<circle cx="{end_x}" cy="{end_y + 32}" r="4" fill="{CYAN}"/>'
    )
    parts.append(
        _txt(end_x, end_y + 54, "流水线终点", 13, CYAN, "bold", "middle")
    )

    parts.append(
        _txt(
            24,
            666,
            "灰 = 未运行；蓝 = 运行中；绿 = 完成；红 = 失败。节点数字都取自真实运行数据。",
            13,
            MUTED,
        )
    )
    parts.append("</svg>")
    return "".join(parts)


# ---------- 4) 面试追问记录时间线 ----------

TL_TOP = 108
TL_ROW_H = 86
TL_FOOT = 56
TL_NODE_X = (330, 410, 490, 570)
TL_NODE_LABELS = ("问", "答", "追问", "补答")


def _followup_list(exchange: dict) -> list[str]:
    """取本题已问过的追问。旧数据没有 followups，就用 followup_prompt 判断 0/1 条。"""
    raw = exchange.get("followups")
    if isinstance(raw, list):
        return [_text(x) for x in raw if _text(x)]
    prompt = _text(exchange.get("followup_prompt"))
    return [prompt] if prompt else []


def _has_followup(exchange: dict) -> bool:
    return bool(_followup_list(exchange))


def followup_timeline(exchanges: list[dict]) -> str:
    """报告页：每题一行，展示问/答/追问/补答四个节点与最后一轮追问正文。"""
    exchanges = [x for x in exchanges if isinstance(x, dict)] if isinstance(exchanges, list) else []
    if not exchanges:
        return ""

    followed = [x for x in exchanges if _has_followup(x)]
    subtitle = f"{len(exchanges)} 道题里有 {len(followed)} 道触发了 AI 追问"
    if followed:
        cat_counts = {}
        for ex in followed:
            cat = _text(ex.get("category")) or "未分类"
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
        most_cat = max(cat_counts, key=cat_counts.get)  # 并列时取先出现的题型
        subtitle += f" · 追问最多的是「{most_cat}」（{cat_counts[most_cat]} 道）"

    height = TL_TOP + len(exchanges) * TL_ROW_H + TL_FOOT
    parts = [_svg_open(height, "面试追问记录")]
    parts.append(_txt(24, 38, "面试追问记录", 20, TEXT, "bold"))
    parts.append(_txt(24, 66, subtitle, 13, MUTED))

    for i, ex in enumerate(exchanges):
        top = TL_TOP + i * TL_ROW_H
        followups = _followup_list(ex)
        has_follow = bool(followups)
        node_y = top + 34

        # 题型胶囊（固定宽 66，超长题型截断）
        parts.append(
            f'<rect x="24" y="{top + 8}" width="66" height="24" rx="12" '
            f'fill="rgba(124,92,255,.16)" stroke="#c4b5fd"/>'
        )
        parts.append(
            _txt(
                57,
                top + 25,
                _truncate(ex.get("category") or "未分类", 5),
                12,
                "#c4b5fd",
                anchor="middle",
            )
        )
        parts.append(_txt(24, top + 56, _truncate(ex.get("q"), 17), 13, TEXT))

        # 时间线：连线 + 4 个节点
        parts.append(
            f'<line x1="{TL_NODE_X[0]}" y1="{node_y}" x2="{TL_NODE_X[-1]}" '
            f'y2="{node_y}" stroke="rgba(255,255,255,.12)" stroke-width="1"/>'
        )
        active = (True, True, has_follow, has_follow)
        # 追问节点带上轮数，一眼能看出这道题被深挖了几轮；0 轮仍只写「追问」。
        labels = (TL_NODE_LABELS[0], TL_NODE_LABELS[1],
                  f"追问×{len(followups)}" if has_follow else TL_NODE_LABELS[2],
                  TL_NODE_LABELS[3])
        for x, label, is_on in zip(TL_NODE_X, labels, active):
            fill = CYAN if is_on else "rgba(255,255,255,.18)"
            parts.append(f'<circle cx="{x}" cy="{node_y}" r="5" fill="{fill}"/>')
            parts.append(_txt(x, node_y + 24, label, 11, MUTED, anchor="middle"))

        # 右侧：最后一轮追问正文（多轮时前面几轮不再铺开，避免一行挤爆）
        if has_follow:
            prompt = _truncate(followups[-1], 29)
            parts.append(_txt(620, top + 32, f"「{prompt}」", 12.5, FOLLOWUP_TEXT))
            parts.append(_txt(620, top + 52, "—— 面试官针对你这句话追问", 11.5, MUTED))
        else:
            parts.append(_txt(620, top + 32, "未追问", 12.5, MUTED))
            parts.append(
                _txt(620, top + 52, "—— 这题的回答没有可深挖的具体点", 11.5, MUTED)
            )

    parts.append(
        _txt(
            24,
            height - 24,
            "快速模式每题最多追问 1 轮，深度模式最多 5 轮；追问回答可跳过，不影响后续题目与评估。",
            12,
            MUTED,
        )
    )
    parts.append("</svg>")
    return "".join(parts)
