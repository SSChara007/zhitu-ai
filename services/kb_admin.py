# -*- coding: utf-8 -*-
"""知识库可视化编辑层（开发者控制台专用）。

对 knowledge_base/*.json 做全 CRUD + 上移/下移排序 + 字段级校验，就地写回磁盘。

铁律：
- 本模块只被 /kb 用户页及其 API 调用（OPC 控制台已从代码库移除）。
- kb.py 每次从磁盘 _load_json 读，故写回立即生效，kb.py / services/* 零改动。
- 三个 JSON 的顶层 version/description 键一律保留，只增改 data 数组里的条目。
- 测试/开发环境可用 DRY_RUN=1 只校验不落盘。
"""
import json
import os
import re
import shutil
import tempfile
import time
import uuid

import config
import kb
from store.jsonfile import _replace_with_retry

# 三个库的 schema 定义：data 数组键名 + 条目内可编辑字段 + 必填字段 + 类型校验。
# 字段类型 'list' 表示由前端字符串拆分而来（按中英文逗号/顿号/换行切片）。
LIBS = {
    "pitfalls": {
        "desc": "简历硬伤",
        "filename": "seed_resume_pitfalls.json",
        "data_key": "pitfalls",
        "fields": [
            {"key": "id", "label": "ID", "required": True, "type": "str"},
            {"key": "title", "label": "标题", "required": True, "type": "str"},
            {"key": "keywords", "label": "关键词", "required": True, "type": "list"},
            {"key": "advice", "label": "建议", "required": False, "type": "str"},
        ],
        "search_fn": lambda text: [
            {"title": p["title"], "advice": p.get("advice", ""), "hits": p.get("hits", [])}
            for p in kb.search_pitfalls(text or "", n=8)
        ],
        "search_prompt": "粘贴一段真实简历文本，下方会列出命中哪些硬伤条目",
    },
    "jd": {
        "desc": "JD 品类关键词",
        "filename": "seed_jd_keywords.json",
        "data_key": "categories",
        "fields": [
            {"key": "id", "label": "ID", "required": True, "type": "str"},
            {"key": "label", "label": "品类名", "required": True, "type": "str"},
            {"key": "keywords_hint", "label": "检索词", "required": True, "type": "list"},
            {"key": "keywords", "label": "输出关键词", "required": True, "type": "list"},
        ],
        "search_fn": lambda text: [kb.search_jd_keywords(text or "")] if text else [],
        "search_prompt": "粘贴一段目标岗位 JD，下方会列出最贴近命中的品类的输出关键词",
    },
    "questions": {
        "desc": "高频面试题",
        "filename": "seed_interview_questions.json",
        "data_key": "questions",
        "fields": [
            {"key": "id", "label": "ID", "required": True, "type": "str"},
            {"key": "category", "label": "分类", "required": True, "type": "str"},
            {"key": "tags", "label": "标签", "required": True, "type": "list"},
            {"key": "q", "label": "题目", "required": True, "type": "str"},
            {"key": "focus", "label": "考察点", "required": False, "type": "str"},
            {"key": "followup", "label": "追问", "required": False, "type": "str"},
        ],
        "search_fn": lambda text: [
            {"category": q["category"], "q": q["q"], "focus": q.get("focus", "")}
            for q in kb.search_questions(text or "", n=8)
        ],
        "search_prompt": "粘贴简历/JD 片段，下方会列出命中的面试题参考",
    },
}

_LIB_ORDER = ["pitfalls", "jd", "questions"]
_ID_RE = re.compile(r"^[a-z0-9_]+$")

# 整库校验一次最多回 20 条：坏文件往往从头坏到尾，几百条错误只会把页面刷爆，
# 真正要修的还是前几处。
MAX_VALIDATION_ERRORS = 20

# 每次保存前留一份，最多 10 份：足够覆盖「刚写坏一次」的回滚窗口，
# 又不会让备份目录无限增长。
BACKUP_KEEP = 10

# 备份目录跟其他本机数据放在一起；ZT_DATA_DIR 是测试/演示的统一覆盖点，
# 与 store.paths.data_dir() 保持同一口径。
_BACKUP_DIRNAME = "kb_backups"


def _type_name(value) -> str:
    """错误信息里的中文类型名（数字/字符串/列表/对象…），避免把 Python 类名甩给用户。"""
    if value is None:
        return "空值"
    if isinstance(value, bool):
        return "布尔值"
    if isinstance(value, str):
        return "字符串"
    if isinstance(value, (int, float)):
        return "数字"
    if isinstance(value, list):
        return "列表"
    if isinstance(value, dict):
        return "对象"
    return type(value).__name__


def _lib_spec(lib: str) -> dict:
    spec = LIBS.get(lib)
    if not spec:
        raise ValueError(f"未知库：{lib}")
    return spec


def _path(spec: dict) -> str:
    """写入路径：打包环境写持久目录，源码运行写仓库（行为不变）。"""
    return config.knowledge_base_write_path(spec["filename"])


def _read_path(spec: dict) -> str:
    """读取路径：打包后用户编辑过的文件优先，没编辑过则用内置文件兜底。"""
    return config.knowledge_base_read_path(spec["filename"])


def _invalidate_caches() -> None:
    """知识库写盘后清掉进程内缓存。

    原先 trainer 的题库缓存、question_bank 的关键词缓存都是「首次读盘后永久
    有效」，/kb 保存成功页面却仍返回旧题。这里统一失效，并清空会话级 LLM
    判定缓存——它的键里没有知识库版本，不清就会继续命中旧题目。
    清理失败不影响已经写好的文件（保存本身才是用户意图）。
    """
    try:
        from services import question_bank, trainer

        trainer.invalidate_cache()
        question_bank.invalidate_cache()
    except Exception:  # noqa: BLE001 —— 缓存失效是旁路
        pass
    try:
        from services import cache_util

        cache_util.clear_all()
    except Exception:  # noqa: BLE001 —— 缓存失效是旁路
        pass


_LAST_ERROR: dict = {}


class KBCorruptError(Exception):
    """知识库文件存在但读不出来（JSON 坏了 / 编码坏了）。

    单独一个类型是为了和"文件不存在"区分开：不存在可以当空库，
    损坏绝不能当空库——那样下一次保存就会用空骨架覆盖掉用户的数据。
    """


def _load_full(spec: dict) -> dict:
    """读整份 JSON。

    文件不存在 → 返回骨架（首次使用，正常）。
    文件存在但解析不了 → 抛 KBCorruptError（不能当空库，否则一次保存就毁掉原文件）。
    """
    path = _read_path(spec)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except FileNotFoundError:
        data = {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise KBCorruptError(
            f"知识库文件损坏，读不出来：{os.path.basename(path)}。"
            "请先在「知识库」页面用备份恢复，不要直接保存。"
        ) from exc
    data.setdefault("version", "1.0")
    data.setdefault("description", spec.get("desc", ""))
    data.setdefault(spec["data_key"], [])
    return data


def _write_all(spec: dict, data: dict, dry: bool = False) -> None:
    """把整份 JSON 原子写回磁盘。调用方必须先做过整库校验（见 _commit）。

    直接 open(..., "w") 会在截断原文件的瞬间留下「半个 JSON」：进程被杀、
    磁盘写满或 json.dump 中途异常，用户下次打开知识库就是损坏状态。
    与 store/jsonfile.py 同一套做法：同目录唯一临时文件写完整，再 os.replace
    原子替换；失败时删掉临时文件，正式文件一个字节都不动。
    """
    if dry:
        return
    path = _path(spec)
    # 打包环境第一次编辑时持久目录还不存在；先建目录再写。
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=parent or "."
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        _replace_with_retry(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


# ---------- 整库校验 ----------


def _validate_content(spec: dict, data) -> tuple[bool, list[str]]:
    """校验一份「已经解析成 Python 对象」的库内容。

    抽成独立函数是为了让两条路径共用同一套规则：
    - validate_library() 校验磁盘上的当前文件；
    - restore() 校验备份文件（恢复前必须证明备份本身是好的）。
    错误最多 20 条，超出的不再追加（见 MAX_VALIDATION_ERRORS）。
    """
    errors: list[str] = []

    def add(message: str) -> None:
        if len(errors) < MAX_VALIDATION_ERRORS:
            errors.append(message)

    if not isinstance(data, dict):
        add(f"顶层必须是 JSON 对象，实际是{_type_name(data)}")
        return False, errors

    data_key = spec["data_key"]
    if data_key not in data:
        add(f"缺少列表键「{data_key}」")
        return False, errors

    items = data[data_key]
    if not isinstance(items, list):
        add(f"列表键「{data_key}」必须是列表，实际是{_type_name(items)}")
        return False, errors

    for index, item in enumerate(items, 1):
        if len(errors) >= MAX_VALIDATION_ERRORS:
            break
        if not isinstance(item, dict):
            add(f"第 {index} 条：必须是对象，实际是{_type_name(item)}")
            continue

        for field in spec["fields"]:
            key = field["key"]
            label = field.get("label") or key
            # 必填只看「键是否存在」；空串交给 validate_fields 的 UI 校验，
            # 整库校验的目的是防止出题时 ctrl+F 到不存在的字段直接崩。
            if key not in item:
                if field.get("required"):
                    add(f"第 {index} 条：缺少必填字段 {key}（{label}）")
                continue

            value = item[key]
            if value is None:
                add(f"第 {index} 条：字段 {key} 不能为 null")
                continue

            if field["type"] == "list":
                if not isinstance(value, list):
                    add(
                        f"第 {index} 条：字段 {key} 应为字符串列表，"
                        f"实际是{_type_name(value)}"
                    )
                    continue
                bad = next(
                    (
                        (pos, elem)
                        for pos, elem in enumerate(value, 1)
                        if not isinstance(elem, str)
                    ),
                    None,
                )
                if bad is not None:
                    pos, elem = bad
                    add(
                        f"第 {index} 条：字段 {key} 必须是字符串列表，"
                        f"第 {pos} 项是{_type_name(elem)}"
                    )
            else:
                if not isinstance(value, str):
                    add(
                        f"第 {index} 条：字段 {key} 应为字符串，"
                        f"实际是{_type_name(value)}"
                    )

    return not errors, errors


def validate_library(lib: str) -> tuple[bool, list[str]]:
    """整库校验：顶层结构、列表类型、每条的必填字段与类型。

    返回 (ok, errors)；errors 每条形如
    「第 3 条：字段 score 应为字符串，实际是数字」。
    """
    spec = _lib_spec(lib)
    path = _read_path(spec)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return False, [f"文件不存在：{spec['filename']}"]
    except json.JSONDecodeError as exc:
        return False, [
            f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}"
        ]
    except Exception as exc:  # noqa: BLE001 —— 读文件失败要给原因，不能把 /kb 打成 500
        return False, [f"无法读取 {spec['filename']}：{type(exc).__name__}: {exc}"]
    return _validate_content(spec, data)


def read_library(lib: str) -> dict:
    """读取整份库文件（原样，不补默认键）。

    为什么不复用 _load_full：dry-run 的输入框要给出「磁盘上真正的内容」。
    如果这里补了 version/description 默认值，用户什么都没改就提交，diff 会
    显示 0 条但写回却多出字段——看起来没变，实际变了。
    """
    spec = _lib_spec(lib)
    with open(_read_path(spec), "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("顶层必须是 JSON 对象")
    return data


def validate_content(lib: str, data) -> tuple[bool, list[str]]:
    """校验一份「来自表单、还没落盘」的库内容。

    与 validate_library 共用同一套规则；dry-run 必须校验待写入的这份，
    而不是磁盘上的旧文件——否则用户看到「通过」但真正写进去的是另一份东西。
    """
    return _validate_content(_lib_spec(lib), data)


# ---------- 自动备份 / 回滚 ----------


def _backup_root() -> str:
    override = os.environ.get("ZT_DATA_DIR")
    if override:
        base = override
    else:
        home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        base = os.path.join(home, "." + config.APP_DIR_NAME)
    return os.path.join(base, _BACKUP_DIRNAME)


def _backup_dir(lib: str) -> str:
    return os.path.join(_backup_root(), lib)


def _backup_seq(name: str) -> int:
    """同一秒内多次保存会追加 -1/-2 后缀；排序时按这个序号区分先后。"""
    m = re.match(r"^\d{8}-\d{6}(?:-(\d+))?\.json$", name)
    if not m:
        return 0
    return int(m.group(1) or 0)


def _unique_backup_path(directory: str) -> str:
    """生成不冲突的备份路径：正常是 YYYYmmdd-HHMMSS.json，同秒再加 -N。

    为什么不直接用微秒：备份文件名要能一眼看出时间；同秒碰撞只在连续保存
    时发生，加序号既保持可读，又保证 12 次连点不会只剩 1 份。
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = os.path.join(directory, stamp + ".json")
    if not os.path.exists(candidate):
        return candidate
    for seq in range(1, 10000):
        candidate = os.path.join(directory, f"{stamp}-{seq}.json")
        if not os.path.exists(candidate):
            return candidate
    # 理论上到不了这里；真到了就用时间戳兜底，仍落在备份目录内。
    return os.path.join(directory, f"{stamp}-{uuid.uuid4().hex[:6]}.json")


def backup(lib: str) -> str | None:
    """保存当前文件到备份目录，返回相对路径；库不存在则 None。

    只在开发者模式下执行：普通用户只应看到 /kb 写回，不该凭空多出
    %USERPROFILE%\\.zhitu_ai\\kb_backups（与本项目 runlog 的门控口径一致）。
    备份失败（权限/磁盘满）不阻断保存——保存本身才是用户意图。
    """
    if not getattr(config, "DEV_MODE", False):
        return None
    try:
        spec = _lib_spec(lib)
    except ValueError:
        return None
    # 备份「当前生效」的文件：打包后可能还是内置版本，恢复时才有东西可回滚。
    source = _read_path(spec)
    if not os.path.isfile(source):
        return None
    try:
        directory = _backup_dir(lib)
        os.makedirs(directory, exist_ok=True)
        target = _unique_backup_path(directory)
        with open(source, "rb") as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
        return os.path.join(_BACKUP_DIRNAME, lib, os.path.basename(target))
    except Exception:  # noqa: BLE001 —— 备份是旁路，失败只返回 None
        return None


def _backup_entries(lib: str) -> list[tuple[int, int, str]]:
    """返回 [(mtime_ns, 序号, 绝对路径)]，按新到旧排序。"""
    try:
        directory = _backup_dir(lib)
        names = os.listdir(directory)
    except Exception:  # noqa: BLE001 —— 目录不存在/不可读都按「没有备份」
        return []
    entries = []
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        try:
            if not os.path.isfile(path):
                continue
            stat = os.stat(path)
        except OSError:
            continue
        entries.append((stat.st_mtime_ns, _backup_seq(name), path))
    entries.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return entries


def list_backups(lib: str) -> list[dict]:
    """列出备份，新的在前：[{name, size, mtime}]。mtime 是可直接展示的本地时间。"""
    rows = []
    for mtime_ns, _seq, path in _backup_entries(lib):
        try:
            stat = os.stat(path)
        except OSError:
            continue
        rows.append(
            {
                "name": os.path.basename(path),
                "size": stat.st_size,
                "mtime": time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.localtime(mtime_ns / 1_000_000_000)
                ),
            }
        )
    return rows


def _prune_backups(lib: str) -> None:
    """只保留最新 BACKUP_KEEP 份；删不掉就下次再删，绝不影响保存结果。"""
    try:
        entries = _backup_entries(lib)
        for _mtime, _seq, path in entries[BACKUP_KEEP:]:
            try:
                os.remove(path)
            except OSError:
                pass
    except Exception:  # noqa: BLE001 —— 清理失败不影响已经写好的文件
        pass


def _safe_backup_name(name) -> bool:
    """只接受备份目录内的纯 .json 文件名，挡住 ../config.json 这类目录穿越。"""
    if not isinstance(name, str):
        return False
    candidate = name.strip()
    if not candidate or candidate != name:
        return False
    if candidate in (".", "..") or ".." in candidate:
        return False
    if "/" in candidate or "\\" in candidate:
        return False
    if os.path.isabs(candidate) or ":" in candidate:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.json", candidate):
        return False
    return True


def restore(lib: str, name: str) -> tuple[bool, str]:
    """用一份备份覆盖当前库。先校验备份内容，不合格拒绝恢复。

    返回 (ok, message)；所有异常都收敛成可读消息，不让 /__dev/kb 500。
    """
    try:
        spec = _lib_spec(lib)
    except ValueError as exc:
        return False, str(exc)

    if not _safe_backup_name(name):
        return False, "拒绝恢复：备份文件名不合法（只能是备份目录内的 .json 文件名）"

    directory = os.path.abspath(_backup_dir(lib))
    source = os.path.abspath(os.path.join(directory, name))
    # 双重保险：即使上面的字符检查以后被改松，路径也必须还落在备份目录里。
    if os.path.dirname(source) != directory:
        return False, "拒绝恢复：备份路径越界"
    if not os.path.isfile(source):
        return False, f"备份不存在：{name}"

    try:
        with open(source, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:  # noqa: BLE001 —— 坏备份要拒绝并说明原因
        return False, f"备份文件无法解析：{type(exc).__name__}: {exc}"

    ok, errors = _validate_content(spec, data)
    if not ok:
        return False, "备份校验失败，已拒绝恢复：" + "；".join(errors)

    target = _path(spec)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temp = target + ".restore.tmp"
    try:
        shutil.copyfile(source, temp)
        os.replace(temp, target)
    except Exception as exc:  # noqa: BLE001 —— 恢复失败不能留下半截文件
        try:
            os.remove(temp)
        except OSError:
            pass
        return False, f"恢复失败：{type(exc).__name__}: {exc}"
    _invalidate_caches()
    return True, f"已恢复 {spec['filename']}（来源备份：{name}）"


def reset_to_default(lib: str) -> tuple[bool, str]:
    """恢复内置知识库：删掉用户目录里的那份，下次读取自动回落到 exe 内置版本。

    为什么需要它：打包环境下用户副本位于 %USERPROFILE% 下的 .zhitu_ai/knowledge_base/，
    **优先于**内置文件。那份文件一旦被改坏/写坏，就没有任何界面能回到出厂状态——
    备份只在开发者模式生成，普通用户连回滚都没有。这是唯一的兜底出口。

    源码运行时没有"内置副本"这一说（写的就是仓库里的文件），给出诚实的指引，
    而不是假装恢复了一份不存在的东西。
    """
    try:
        spec = _lib_spec(lib)
    except ValueError as exc:
        return False, str(exc)

    if not config.is_frozen():
        return False, (
            "源码运行时知识库就是仓库里的 knowledge_base/%s，"
            "要回到默认版本请用 git 恢复这个文件" % spec["filename"]
        )

    target = config.knowledge_base_write_path(spec["filename"])
    if not os.path.isfile(target):
        return True, "当前使用的就是内置版本，无需恢复"

    try:
        os.remove(target)
    except OSError as exc:
        return False, "删除本机副本失败：%s" % exc

    _invalidate_caches()
    return True, "已恢复为内置版本（删掉了本机改动的那一份）"


def _commit(lib: str, spec: dict, data: dict, dry: bool) -> str:
    """保存前的统一收口：先备份 → 再写盘 → 最后裁剪备份。

    返回空串表示成功，否则返回给用户看的失败原因。
    """
    if dry:
        return ""
    try:
        backup(lib)
        _write_all(spec, data)
    except Exception as exc:  # noqa: BLE001 —— 写盘失败要可读，不能 500
        return f"写盘失败：{type(exc).__name__}: {exc}"
    # 写盘成功才失效缓存；校验失败/写失败时磁盘没变，缓存也不该被无谓清空。
    _invalidate_caches()
    _prune_backups(lib)
    return ""


def save_library(lib: str, data: dict) -> tuple[bool, list[str]]:
    """dry-run 的「确认写入」：再校验一次，然后走原有的 backup + _write_all。

    写之前必须重新校验，不能相信页面上那个「已通过」标记：表单里的 JSON 是
    用户可以改的，隐藏字段也可能被绕过。校验不过返回错误列表，一个字节都不写。
    成功返回 (True, [])；写盘失败返回 (False, [原因])。
    """
    spec = _lib_spec(lib)
    ok, errors = _validate_content(spec, data)
    if not ok:
        return False, errors
    error = _commit(lib, spec, data, dry=False)
    if error:
        return False, [error]
    return True, []


def _save_and_report(lib: str, spec: dict, data: dict, dry: bool, message: str) -> tuple:
    """写入口的公共后半段：整库校验 → 备份/写盘。错误统一返回列表。"""
    ok, errors = _validate_content(spec, data)
    if not ok:
        # 关键：校验失败时一个字节都不写，也不产生备份。
        return False, errors
    error = _commit(lib, spec, data, dry)
    if error:
        return False, [error]
    return True, message


def _new_id(spec: dict) -> str:
    """生成不与现有冲突的短 id：优先用库缩写前缀 + 时间/随机串。"""
    data = _load_full(spec)
    existing = data.get(spec["data_key"])
    used = (
        {it.get("id") for it in existing if isinstance(it, dict)}
        if isinstance(existing, list)
        else set()
    )
    for _ in range(40):
        cand = f"{spec['data_key'][:3]}x{uuid.uuid4().hex[:8]}"
        if cand not in used:
            return cand
    return f"{spec['data_key'][:3]}x{uuid.uuid4().hex[:8]}"


def _split_list(v) -> list:
    """把前端字符串切成去重、去空的字符串列表。"""
    if isinstance(v, list):
        return v
    if v is None:
        return []
    return [x.strip() for x in str(v).replace("，", ",").replace("、", ",").replace("\n", ",").split(",") if x.strip()]


def _to_text(v) -> str:
    return "" if v is None else str(v).strip()


def validate_fields(spec: dict, payload: dict) -> tuple:
    """按 schema 校验并清洗。返回 (ok_cleaned_dict, errors_list)。"""
    fields = spec["fields"]
    by_key = {f["key"]: f for f in fields}
    errors = []
    cleaned = {}

    for f in fields:
        key = f["key"]
        raw = payload.get(key)
        if f["type"] == "list":
            vals = _split_list(raw)
            if f["required"] and not vals:
                errors.append(f"{f['label']} 至少填一个")
            cleaned[key] = vals
        else:
            val = _to_text(raw)
            if f["required"] and not val:
                errors.append(f"{f['label']} 不能为空")
            cleaned[key] = val

    # ID 格式校验（唯一性由调用方在新增/修改时检查）
    if "id" in cleaned and cleaned["id"] and not _ID_RE.match(cleaned["id"]):
        errors.append("ID 只能含小写字母、数字、下划线")

    if errors:
        return None, errors
    return cleaned, errors


def last_error() -> str:
    """最近一次 list_items 的失败原因（''=正常）。

    页面用它区分"库里就是空的"和"库读不出来"——两者都渲染成空列表，
    但后者必须显示警示并禁止写入，否则用户会以为库被清空了。
    """
    return _LAST_ERROR.get("msg", "")


def list_items(lib: str) -> list:
    """返回条目列表，附带 index 供上移/下移/编辑使用。"""
    spec = _lib_spec(lib)
    _LAST_ERROR.clear()
    try:
        data = _load_full(spec)
    except KBCorruptError as exc:
        _LAST_ERROR["msg"] = str(exc)
        return []
    items = [dict(it) for it in data.get(spec["data_key"], [])]
    for i, it in enumerate(items):
        it["_idx"] = i
    return items


def get_item(lib: str, idx: int) -> dict | None:
    items = list_items(lib)
    if not 0 <= idx < len(items):
        return None
    return items[idx]


def add_item(lib: str, payload: dict, dry: bool = False) -> tuple:
    """新增。返回 (ok, msg)；失败时 msg 是错误列表。"""
    spec = _lib_spec(lib)
    p = dict(payload or {})
    # ID 缺省时先自动生成，让校验通过（仅新增支持留空自动生成）
    if not (p.get("id") or "").strip():
        p["id"] = _new_id(spec)
    cleaned, errors = validate_fields(spec, p)
    if errors:
        return False, errors
    try:
        data = _load_full(spec)
    except KBCorruptError as exc:
        return False, [str(exc)]
    arr = data.get(spec["data_key"])
    if arr is None:
        arr = data[spec["data_key"]] = []
    if not isinstance(arr, list):
        return False, [
            f"列表键「{spec['data_key']}」必须是列表，实际是{_type_name(arr)}"
        ]
    used = {it.get("id") for it in arr if isinstance(it, dict)}
    if cleaned["id"] in used:
        return False, [f"ID 「{cleaned['id']}」已存在"]
    arr.append(cleaned)
    return _save_and_report(
        lib, spec, data, dry, "已新增，写回 " + spec["filename"]
    )


def update_item(lib: str, idx: int, payload: dict, dry: bool = False) -> tuple:
    """修改。返回 (ok, msg)；失败时 msg 是错误列表。"""
    spec = _lib_spec(lib)
    cleaned, errors = validate_fields(spec, payload)
    if errors:
        return False, errors
    try:
        data = _load_full(spec)
    except KBCorruptError as exc:
        return False, [str(exc)]
    arr = data.get(spec["data_key"])
    if not isinstance(arr, list):
        return False, [
            f"列表键「{spec['data_key']}」必须是列表，实际是{_type_name(arr)}"
        ]
    if not 0 <= idx < len(arr):
        return False, ["索引越界"]
    cur = arr[idx]
    new_id = cleaned.get("id")
    if new_id and new_id != cur.get("id"):
        if any(isinstance(it, dict) and it.get("id") == new_id for it in arr):
            return False, [f"ID 「{new_id}」已被其他条目占用"]
    arr[idx] = cleaned
    return _save_and_report(
        lib, spec, data, dry, "已保存，写回 " + spec["filename"]
    )


def delete_item(lib: str, idx: int, dry: bool = False) -> tuple:
    spec = _lib_spec(lib)
    try:
        data = _load_full(spec)
    except KBCorruptError as exc:
        return False, [str(exc)]
    arr = data.get(spec["data_key"])
    if not isinstance(arr, list):
        return False, [
            f"列表键「{spec['data_key']}」必须是列表，实际是{_type_name(arr)}"
        ]
    if not 0 <= idx < len(arr):
        return False, ["索引越界"]
    arr.pop(idx)
    return _save_and_report(
        lib, spec, data, dry, "已删除，写回 " + spec["filename"]
    )


def move_item(lib: str, idx: int, direction: str, dry: bool = False) -> tuple:
    """direction in {'up','down'}：上移/下移一条。"""
    spec = _lib_spec(lib)
    data = _load_full(spec)
    arr = data.get(spec["data_key"])
    if not isinstance(arr, list):
        return False, [
            f"列表键「{spec['data_key']}」必须是列表，实际是{_type_name(arr)}"
        ]
    if not 0 <= idx < len(arr):
        return False, ["索引越界"]
    target = idx - 1 if direction == "up" else idx + 1
    if not 0 <= target < len(arr):
        return False, ["已在最" + ("前" if direction == "up" else "后")]
    arr[idx], arr[target] = arr[target], arr[idx]
    return _save_and_report(
        lib, spec, data, dry, "排序已保存，写回 " + spec["filename"]
    )


def search_preview(lib: str, text: str) -> dict:
    """供「真实简历/JD 检索命中预览」：调用 kb 检索层，返回命中的内容。"""
    spec = _lib_spec(lib)
    text = (text or "").strip()
    result = spec["search_fn"](text)
    # jd 返回可能为 None / 空 list，统一成可序列化结构
    if lib == "jd":
        if isinstance(result, list):
            result = result[0] if result and result[0] else None
        if not isinstance(result, dict):
            result = None
    return {
        "items": result if result else [],
        "prompt": spec["search_prompt"],
    }


def lib_meta() -> dict:
    """给前端 tab 用的库元信息（顺序 + 名称 + 字段 schema）。"""
    return {
        "order": _LIB_ORDER,
        "names": {k: LIBS[k]["desc"] for k in _LIB_ORDER},
        "filenames": {k: LIBS[k]["filename"] for k in _LIB_ORDER},
        "fields": {k: LIBS[k]["fields"] for k in _LIB_ORDER},
        "searchPrompts": {k: LIBS[k]["search_prompt"] for k in _LIB_ORDER},
    }
