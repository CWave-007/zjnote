"""核心存储与配置（SQLite 真源层 + 配置解析）（labs_core）。

本地知识库的存储层与配置层：SQLite schema/migrations、文件真源读写、 引用格式化、memo、配置解析（provider/route/budget）。零第三方运行时依赖。

由 opensource/build_repos.py 从主仓生成，请勿手改；改主仓或 repos.yml 后重跑。
"""
__version__ = "1.54.0"
