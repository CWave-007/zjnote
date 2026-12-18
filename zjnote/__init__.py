#!/usr/bin/env python3
"""zjnote —— 本地优先的科研阅读与问答工作台。

包结构（单向依赖，L0→L5）：
    config            配置与路径解析（库根 / 数据目录 / provider / 预算）
    core              存储层：SQLite + migrations + 文件真源读写
    llm               适配层：profiles / router / client / cache / budget
    ingest            入库：元数据 / 分域 / 笔记生成 / 四桶流水
    rag               检索与问答：index / retrieve / answer / verify
    reading           阅读与翻译：layout / locator / translate / figures / render
    notes             用户笔记：excerpt / note，双向同步 md
    survey            综述：slices / compile / runs / merge / compare / triggers
    recommend         每日推荐：profile / fetch / rank
    qa                质量门：gold set + flash judge + 结构门
    api               FastAPI 路由层
"""

__version__ = "1.54.0"
