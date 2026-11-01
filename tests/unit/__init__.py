# -*- coding: utf-8 -*-
"""单元测试包标记（无真实模型调用，全部 mock）。

整套单测把本地数据目录指到临时目录：面试评估/诊断成功后会写分数轨迹，
不能让跑测试顺手改用户 %USERPROFILE%\.zhitu_ai\ 下的真实文件。
"""
import atexit
import os
import shutil
import tempfile

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="zhitu_unit_data_")
os.environ["ZT_DATA_DIR"] = _TEST_DATA_DIR
atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)
