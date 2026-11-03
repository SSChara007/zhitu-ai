# -*- coding: utf-8 -*-
"""本机 JSON 文件的读写原语。

读取策略与历史实现一致：文件不存在、没有权限、写了一半、根类型不对，
一律由调用方拿到 default——页面不能因为一个统计文件损坏而 500。
写入策略是「先写 .tmp 再 os.replace」：进程中断最多留下临时文件，
不会让正式文件变成半截 JSON。
"""
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager

# 每个数据文件一把进程内可重入锁。本项目单进程，进程内串行就足以避免
# 「读—改—写」互相覆盖；用 RLock 是因为 write_json_atomic 也会自己拿一次锁，
# 调用方在 file_lock(path) 里再调它时不能把自己锁死。
_FILE_LOCKS: dict[str, threading.RLock] = {}
_FILE_LOCKS_GUARD = threading.Lock()

# os.replace 在 Windows 上遇到另一个线程/杀毒软件短暂打开目标文件时会抛
# PermissionError(WinError 5)。这不是永久失败，短暂退避后重试即可。
_REPLACE_ATTEMPTS = 6
_REPLACE_DELAY = 0.02


def _file_lock(path: str) -> threading.RLock:
    """取得某个文件的进程内锁（按绝对路径归一，不同写法指向同一把锁）。"""
    key = os.path.abspath(path)
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = _FILE_LOCKS[key] = threading.RLock()
        return lock


@contextmanager
def file_lock(path: str):
    """文件级临界区：把「读—改—写」整段串起来，防并发丢更新。

    只包 write_json_atomic 不够——两个线程可能都读到旧列表，再先后写回，
    后写的会覆盖先写的。trail/history 的 append 都用它包住整段操作。
    """
    with _file_lock(path):
        yield


def read_json(path: str, default):
    """读取 JSON；任何异常（含内容损坏）都返回 default。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _replace_with_retry(tmp_path: str, path: str) -> None:
    """os.replace，遇到 Windows 瞬时占用时有限次退避重试。

    退避很短（20/40/60…ms，总共约 0.4s）：目标只是让「刚好有另一个线程
    在打开文件」这种瞬时窗口过去，不把一次写盘拖成秒级等待。
    """
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            # 最后一次仍失败就照常抛出，由调用方决定怎么上报。
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_DELAY * (attempt + 1))


def write_json_atomic(path: str, data) -> None:
    """原子写入 JSON：先落同目录临时文件，再替换正式文件。

    临时文件名必须唯一：固定 `path + ".tmp"` 时，两个线程同时写会让一方
    写到一半就被另一方截断，replace 后留下半截 JSON。tempfile.mkstemp 在
    同目录创建唯一文件，os.replace 仍是原子的。
    同一文件的并发写在进程内串行（见 file_lock）；Windows 上 replace 的
    瞬时 PermissionError 由 _replace_with_retry 兜住。
    """
    with _file_lock(path):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=parent or "."
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            _replace_with_retry(tmp_path, path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
