# -*- coding: utf-8 -*-
r"""启动补丁：修「解释器装在盘符根目录」导致的依赖找不到。

背景（本机实测，2026-10-31）：Python 装在 ``D:\python.exe`` 这类盘根位置时，
``sys.prefix`` 会被算成 ``"D:"``（缺目录分隔符），site-packages 也随之变成
驱动器相对路径 ``D:Lib\site-packages``。只要当前目录在 D 盘（例如
``D:\我的项目\zhitu-ai``），这个相对路径就解析到 ``<当前目录>\Lib\site-packages``，
目录不存在，于是 ``python app.py`` 报 ``ModuleNotFoundError: No module named 'flask'``。

处理：把解释器自带的 site-packages 以绝对路径补回 ``sys.path``。

- 正常安装（``sys.prefix`` 带分隔符）的 Python 上什么都不做；
- 目录已在 ``sys.path`` 里时不重复添加；
- 打包成 exe 后 ``sys.base_prefix`` 是安装目录，不是盘符，同样不进这条分支。

本模块只在「项目根目录在 sys.path 上」时被 Python 自动导入
（``python app.py``、``python -m ...``、``python -c ...``），不影响其他项目。
"""

import os
import sys


def _ensure_base_site_packages() -> None:
    base = sys.base_prefix
    # 只有 "X:" 这种盘符形式才需要补；"X:\Python314" 之类正常安装直接跳过。
    if len(base) != 2 or base[1] != ":":
        return

    site_packages = os.path.join(base + os.sep, "Lib", "site-packages")
    if not os.path.isdir(site_packages) or site_packages in sys.path:
        return

    sys.path.append(site_packages)
    # 与正常解释器启动时的顺序保持一致（pywin32 的扩展目录）。
    for sub in ("win32", os.path.join("win32", "lib"), "pythonwin"):
        extra = os.path.join(site_packages, sub)
        if os.path.isdir(extra) and extra not in sys.path:
            sys.path.append(extra)


_ensure_base_site_packages()
