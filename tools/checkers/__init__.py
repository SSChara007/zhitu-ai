# -*- coding: utf-8 -*-
"""每日工单检查器包。

每个模块只回答一个问题：这个仓库现在有没有某一类毛病。统一接口：

    NAME / TITLE / PRIORITY
    run(root: Path) -> list[dict]

列表里每项形如 {title, detail, files, verify, priority?}；没有问题返回 []。
检查器自己不打印、不写盘、不调模型——它们只读仓库，方便并行和单测。

CHECKERS 的顺序就是「同优先级时的展示顺序」，不要按字母重排。
"""
from . import data_shape, docs_stale, privacy_wording, slow_calls, user_reports

CHECKERS = (
    # user_reports 读的是控制台反馈池里已判为「阻塞」的条目；
    # 它排在最前，因为"用户走不下去"优先于文档/数据类问题。
    user_reports,
    docs_stale,
    slow_calls,
    privacy_wording,
    data_shape,
)
