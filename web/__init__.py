# -*- coding: utf-8 -*-
"""Web 路由包：按业务流程拆分原主流程路由，URL / endpoint 名保持不变。

装配仍由 app.py 在模块顶层逐个调用各模块的 register(app, deps) 完成；
包内任何模块都不允许反向导入 app 模块（会造成 python app.py 双模块副本）。
"""
