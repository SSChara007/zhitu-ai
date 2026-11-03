# -*- coding: utf-8 -*-
"""演示预检：六个状态点的判定逻辑。

为什么单独成模块：控制台打开时最怕「页面能开，但模型一调就炸」。预检要能在
一次刷新内回答「现在这台机器能不能演示」，所以判定必须是纯函数、可单测，
不能把网络/线程/模型调用混进来。

纯函数（输入事实 → 输出状态），测试直接传边界值：
    api_key_status / kb_schema_status / cache_status / disk_status / unit_tests_status
薄采集层（读文件、探目录）：
    read_kb_docs / probe_disk / gather / summary

状态统一为 {key, label, level, message}，level ∈ green / amber / red。
配色不在服务层决定，模板复用现有 token。
"""
import json
import os
import time

import config
from store import paths as store_paths

# 三个知识库文件与它们的数组键：schema 不对时页面会静默丢条目，
# 所以预检只认「能解析 + 顶层数组存在」，不校验每条内容。
KB_SPEC = (
    ("seed_resume_pitfalls.json", "pitfalls", "简历硬伤"),
    ("seed_jd_keywords.json", "categories", "JD 关键词"),
    ("seed_interview_questions.json", "questions", "面试题库"),
)

GREEN = "green"
AMBER = "amber"
RED = "red"


def _status(key: str, label: str, level: str, message: str) -> dict:
    return {"key": key, "label": label, "level": level, "message": message}


def api_key_status(has_key: bool, provider: str = "") -> dict:
    """API Key：没有 Key 时主流程第一步就会失败，这是最硬的红灯。"""
    if has_key:
        who = f"（{provider}）" if provider else ""
        return _status("api_key", "API Key", GREEN, f"已配置{who}")
    return _status("api_key", "API Key", RED, "未配置，模型调用会直接失败")


def kb_schema_status(docs: dict) -> dict:
    """知识库 schema：三个文件都必须能解析且顶层数组存在。

    缺一个算黄灯（其余功能还能演示），三个都缺/全坏算红灯。
    """
    ok_parts = []
    bad_parts = []
    for filename, key, label in KB_SPEC:
        data = docs.get(filename)
        if isinstance(data, dict) and isinstance(data.get(key), list):
            ok_parts.append(f"{label} {len(data[key])} 条")
        else:
            bad_parts.append(label)
    if not bad_parts:
        return _status("kb", "知识库结构", GREEN, " · ".join(ok_parts))
    if len(ok_parts) == 0:
        return _status("kb", "知识库结构", RED, "三个库都缺失或结构损坏")
    return _status(
        "kb",
        "知识库结构",
        AMBER,
        "异常：" + "、".join(bad_parts) + "；正常：" + "、".join(ok_parts),
    )


def cache_status(available: bool, calls: int, hits: int) -> dict:
    """缓存：模块可用 + 今日是否真的命中过。

    没命中过不代表坏了（可能全是很长的首次调用），所以是黄灯而不是红灯；
    模块导入/结构不可用才是红灯。
    """
    if not available:
        return _status("cache", "缓存", RED, "缓存模块不可用")
    calls = max(0, int(calls or 0))
    hits = max(0, int(hits or 0))
    if hits > 0:
        # 只报"N 次命中"看不出好坏：命中只可能发生在重复请求上，
        # 给个比例，读的人才知道这是常态还是偶然（1 次 / 9 次 = 11%）。
        rate = round(hits * 100.0 / calls) if calls else 0
        return _status("cache", "缓存", GREEN, f"今日命中 {hits}/{calls} 次（{rate}%）")
    if calls == 0:
        return _status("cache", "缓存", AMBER, "今日还没有模型调用")
    return _status("cache", "缓存", AMBER, f"今日 {calls} 次调用尚未命中")


def _short_path(path: str) -> str:
    """路径只显示最后一段：完整路径会把卡片撑成五行，演示时也不该露本机目录。"""
    if not path:
        return ""
    return path.replace("\\", "/").rstrip("/").split("/")[-1]


def disk_status(writable: bool, path: str = "") -> dict:
    """磁盘可写：账本/复盘/trail 都写本机数据目录，不可写时统计会静默丢失。"""
    if writable:
        short = _short_path(path)
        where = f"（{short}）" if short else ""
        return _status("disk", "磁盘可写", GREEN, "数据目录可写" + where)
    return _status("disk", "磁盘可写", RED, "数据目录不可写，账本无法落盘")


def reports_dir_status(writable: bool, path: str = "") -> dict:
    """报告目录可写：工单/报告都写这里，不可写时页面上看起来像「没生成」。

    和磁盘可写分开成两盏灯：数据目录能写不代表报告目录能写（例如用户手动
    建了一个同名文件、或把 ZT_OPC_REPORTS_DIR 指到只读盘）。打包后最怕的是
    一整套流程跑完才发现工单没落盘，所以要在预检条上直接红。
    """
    if writable:
        short = _short_path(path)
        where = f"（{short}）" if short else ""
        return _status("reports", "报告目录可写", GREEN, "可写" + where)
    return _status(
        "reports", "报告目录可写", RED, "报告目录不可写，生成的工单会丢失"
    )


def unit_tests_status(test_files: list, test_cases: int = 0) -> dict:
    """单测：静态检查测试资产，不在页面请求里跑整套测试。

    真正的通过与否由 `python -m unittest discover -s tests/unit -t .` 保证；
    这里红灯只表示连测试目录都没有。

    显示用例数而不是文件数：演示时"663 条用例"是实打实的工作量，
    "60 个测试文件"对听众没有意义（评委问的也是用例数）。
    用例数由调用方扫描统计后传入，拿不到就退回文件数。
    """
    count = len(test_files or [])
    if count:
        if test_cases:
            return _status(
                "tests", "单测", GREEN,
                # 不能说"全部通过"：这里只数了 def test_ 的个数，一条都没执行。
                # 真跑没跑过由「完整自检」回答，两处口径必须一致。
                f"{test_cases} 条用例 · {count} 个文件（未执行，点完整自检才跑）",
            )
        return _status("tests", "单测", GREEN, f"tests/unit 下 {count} 个测试文件")
    return _status("tests", "单测", RED, "未找到 tests/unit 测试文件")


def count_test_cases(test_files: list, tests_dir: str = "") -> int:
    """数一数这些文件里有多少个测试用例（def test_ 的个数）。

    list_test_files 返回的是文件名（不是绝对路径），所以要把目录传进来拼。
    只读文本，不 import、不执行——预检在页面请求里跑，不能有副作用。
    """
    total = 0
    for name in test_files or []:
        path = os.path.join(tests_dir, name) if tests_dir else name
        try:
            with open(path, "r", encoding="utf-8") as fh:
                total += sum(1 for line in fh if line.lstrip().startswith("def test_"))
        except Exception:  # noqa: BLE001 —— 统计失败就当 0，不影响预检红灯逻辑
            continue
    return total


def read_kb_docs(base_dir: str | None = None) -> dict:
    """读取三个知识库 JSON；读不到/解析失败记为 None，由 kb_schema_status 判定。

    base_dir 显式传入时按该目录读（如仓库自检）；不传时逐个走
    knowledge_base_read_path——打包后用户编辑过的文件优先，内置文件兜底，
    预检校验的必须是实际生效的那一份。
    """
    docs = {}
    for filename, _key, _label in KB_SPEC:
        path = (
            os.path.join(base_dir, filename)
            if base_dir
            else config.knowledge_base_read_path(filename)
        )
        try:
            with open(path, "r", encoding="utf-8") as f:
                docs[filename] = json.load(f)
        except Exception:
            docs[filename] = None
    return docs


def probe_disk(data_dir: str) -> bool:
    """实际写一个探针文件再删掉：os.access 在 Windows 上不可靠。

    只在开发者端页面打开时执行；开发模式本身就是允许写本机数据目录的。
    """
    probe = os.path.join(data_dir, ".opc_preflight_probe")
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except Exception:
        try:
            os.remove(probe)
        except Exception:
            pass
        return False


def list_test_files(tests_dir: str) -> list:
    """列出 tests/unit 下的 test_*.py；目录不存在返回空列表。"""
    try:
        return sorted(
            name
            for name in os.listdir(tests_dir)
            if name.startswith("test_") and name.endswith(".py")
        )
    except Exception:
        return []


def gather(
    rows: list[dict],
    *,
    project_root: str | None = None,
    data_dir: str | None = None,
    reports_dir: str | None = None,
) -> list[dict]:
    """采集六盏灯需要的全部事实，顺序固定（模板按这个顺序渲染）。"""
    root = project_root or config.resource_path(".")
    tests_dir = os.path.join(root, "tests", "unit")
    data_dir = data_dir or _default_data_dir()
    # 报告写的是可写目录（不是资源目录）：打包后 resource_path 指向临时解包目录，
    # 重启即清空。这里探的就是实际落盘位置。
    reports_dir = reports_dir or store_paths.reports_dir(create=False)

    today_rows = _today_rows(rows)
    calls = [r for r in today_rows if not r.get("cache_hit")]
    hits = [r for r in today_rows if r.get("cache_hit")]

    try:
        from services import cache_util

        cache_ok = bool(cache_util.CACHED_ACTIONS)
    except Exception:
        cache_ok = False

    ok, _hint = config.check_api_key()
    return [
        unit_tests_status(
            list_test_files(tests_dir),
            count_test_cases(list_test_files(tests_dir), tests_dir),
        ),
        api_key_status(ok, config.PROVIDER),
        kb_schema_status(read_kb_docs(os.path.join(root, "knowledge_base"))),
        cache_status(cache_ok, len(calls), len(hits)),
        disk_status(probe_disk(data_dir), data_dir),
        reports_dir_status(probe_disk(reports_dir), reports_dir),
    ]


def summary(rows: list[dict], today: str | None = None) -> dict:
    """三个数字卡：今日调用（成功/失败）、缓存命中率、平均/最慢响应。

    缓存命中记录不是模型调用：单独算 hits，并从平均响应里剔除（duration_ms=0
    会把平均值拉低，看起来像模型变快了）。
    """
    rows = _today_rows(rows, today=today)
    calls = [r for r in rows if not r.get("cache_hit")]
    hits = [r for r in rows if r.get("cache_hit")]
    durations = [max(0, int(r.get("duration_ms") or 0)) for r in calls]
    events = len(rows)
    return {
        "calls": len(calls),
        "success": sum(1 for r in calls if r.get("ok")),
        "failed": sum(1 for r in calls if not r.get("ok")),
        "hits": len(hits),
        "events": events,
        "hit_rate": round(len(hits) * 100 / events) if events else 0,
        "avg_ms": round(sum(durations) / len(durations)) if durations else 0,
        "max_ms": max(durations) if durations else 0,
    }


def _default_data_dir() -> str:
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        return override
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(home, "." + config.APP_DIR_NAME)


def _today_rows(rows: list[dict], today: str | None = None) -> list[dict]:
    """只留今天（本机时区）的记录；ts 缺失/格式不对的行直接跳过。"""
    prefix = today or time.strftime("%Y-%m-%d")
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        ts = str(row.get("ts") or "")
        if ts.startswith(prefix):
            out.append(row)
    return out
