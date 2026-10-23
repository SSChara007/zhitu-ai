# -*- mode: python ; coding: utf-8 -*-

import os
import pdfminer  # 动态定位 pdfminer 包，避免 hardcode 本机 site-packages 绝对路径


def _pdfminer_cmap_dir():
    """返回 pdfminer/smap 所在目录（跨平台、可移植）。
    PyInstaller 运行时此处用解析出的真实路径，其他人也能直接构建。
    """
    return os.path.join(os.path.dirname(os.path.abspath(pdfminer.__file__)), "cmap")


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('templates', 'templates'), ('static', 'static'), ('examples', 'examples'), ('knowledge_base', 'knowledge_base'),
           # pdfminer 用 os.path.dirname(__file__)+"/cmap" + gzip.open 直接读 CMap。
           # onefile 下若只靠自动收集它会被嵌进 PYZ/PKG，读到的是压缩层数据，gzip.open
           # 抛「incorrect header check」致 PDF 解析失败。显式加进 datas 强制落盘为真实 gzip。
           (_pdfminer_cmap_dir(), 'pdfminer/cmap')],
    # reportlab：PDF 引擎，需显式收集其 platypus/reportlab 子包（PyInstaller 偶发漏掉）。
    hiddenimports=['reportlab.graphics', 'reportlab.platypus', 'reportlab.pdfbase._cid', 'reportlab.pdfbase.cidfonts', 'reportlab.pdfbase.ttfonts'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='职途AI',
    icon='ui.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
