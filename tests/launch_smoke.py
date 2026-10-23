# -*- coding: utf-8 -*-
"""验证 app.py 主入口逻辑在"已有 Key + 不弹窗"路径下能正常启动并服务静态资源。"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import threading
import time

import config
config.SILICONFLOW_API_KEY = "sk-fake-smoke"  # 绕过弹窗

import app as app_module

# 用线程起一个真实(非 debug)的 Flask 服务，模拟 exe 打包后的启动方式
app_module.app.debug = False  # 同 exe 默认
srv = threading.Thread(target=app_module.app.run,
                       kwargs={"host": "127.0.0.1", "port": 5001},
                       daemon=True)
srv.start()
time.sleep(2)  # 等服务起来

import urllib.request
for path in ["/", "/resume", "/health", "/static/css/style.css", "/nope"]:
    try:
        code = urllib.request.urlopen(f"http://127.0.0.1:5001{path}", timeout=3).getcode()
        print(f"{path} -> {code}")
    except Exception as e:
        print(f"{path} -> FAIL {e}")

print("launch smoke done")
