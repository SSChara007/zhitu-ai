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

# USERPROFILE 也必须隔离：config._config_file() 走的是 %USERPROFILE%\.zhitu_ai\config.json，
# 只改 ZT_DATA_DIR 管不到它。真出过事：跑一遍测试就把开发者本机的 API Key 清掉了
# （test_provider_config 直接调 config.clear_api_key()），表现为"程序突然又要我填 Key"。
_TEST_HOME = tempfile.mkdtemp(prefix="zhitu_unit_home_")
os.environ["USERPROFILE"] = _TEST_HOME
os.environ["HOME"] = _TEST_HOME
atexit.register(shutil.rmtree, _TEST_HOME, ignore_errors=True)
