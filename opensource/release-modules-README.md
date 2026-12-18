# 独立功能模块（v1.53.0）

本目录是 zjnote 主仓的 9 个可独立安装功能模块，与主仓同版本、同源生成；每个目录都有自己的
README、LICENSE、NOTICE、pyproject 与 tests。

**L1-B 许可**：`labs-reading` 独立声明为 **AGPL-3.0-or-later**（核心依赖 PyMuPDF）；其余独立模块保持 MIT；
与 `labs-reading` 或离线包组合使用时按 AGPL-3.0-or-later 履行义务（详见各目录 `LICENSE`/`NOTICE` 与
仓库根 `LICENSE-AGPL-3.0-or-later.txt` / `SOURCE-OFFER.md`）。

| 模块 | 一句话 |
|---|---|
| labs-core | SQLite 真源层、迁移、文件读写、配置解析；零第三方运行时依赖 |
| labs-llm | 多模型接入、任务路由、长缓存、逐次预算、prompt 模板 |
| labs-reading | 版面/词层/页图、翻译、图内文字、页面渲染 |
| labs-rag | 检索、召回、重排、带引用回答、引用自检 |
| labs-taxonomy | 领域/方向分类、YAML 规则、可选 LLM 归类 |
| labs-survey | 切片、大纲、编译、版本、增量提案 |
| labs-bibverify | DOI/arXiv/Crossref 元数据核验、作者/标题清洗 |
| labs-ingest | 入库流水线、四桶、笔记生成、修复 |
| labs-recommend | 画像、抓取、评分、TLDR、经典补齐 |

安装顺序按依赖拓扑：core → llm/taxonomy/bibverify → reading/survey → rag → ingest/recommend。
详见各目录 README 与 `docs/功能模块索引.md`。
