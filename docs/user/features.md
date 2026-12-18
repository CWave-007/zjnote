# zjnote · 功能模块与源码结构

离线包只分发集成工作台 `zjnote/`（包根），**不附带 `modules/` 子包**；需要独立部署/二次开发子模块时，从仓库 `opensource/repos/` 获取。

## 1. 工作台（包内 `zjnote/`）

| 子包 | 职责 |
|---|---|
| `zjnote/config.py` / `core/` | 配置、SQLite 真源层、迁移、文件读写、引用格式化 |
| `zjnote/llm/` | 多源 OpenAI 兼容接入、任务路由、长期缓存、逐次预算、prompt 模板 |
| `zjnote/reading/` | 版面/词层/页图、翻译、图内文字、页面渲染；PyMuPDF 真值层 |
| `zjnote/ingest/` | 入库流水线、元数据/分类、笔记生成、去重/修复 |
| `zjnote/rag/` | FTS + 中文 2-gram/短语检索、重排、带引用回答、引用自检 |
| `zjnote/survey/` | 切片、大纲、编译、版本、增量提案、重构建议 |
| `zjnote/recommend/` | 画像、抓取、评分、TLDR、经典补齐 |
| `zjnote/qa/`、`zjnote/api/` | 质量门、HTTP API 与任务控制 |
| `web/` | 原生 ESM 前端（无构建链；PDF.js 本地 vendor） |

## 2. 可拆分子包（仓库 `opensource/repos/`，不随离线包）

| 子包 | 独立简介 | 主要依赖 | 许可 |
|---|---|---|---|
| `labs-core` | SQLite 真源层、迁移、文件读写、引用格式化、配置解析 | 无 | MIT |
| `labs-llm` | 多源 OpenAI 兼容接入、任务路由、长期缓存、逐次预算、prompt | labs-core | MIT |
| `labs-reading` | 版面/词层/页图、翻译、图内文字、页面渲染；PyMuPDF 真值层 | labs-core、labs-llm、PyMuPDF | **AGPL-3.0-or-later** |
| `labs-rag` | FTS + 中文 2-gram/短语检索、重排、带引用回答、引用自检 | labs-core、labs-llm、labs-reading | MIT |
| `labs-taxonomy` | 领域/方向分类、YAML 规则、可选 LLM 归类 | labs-core、labs-llm | MIT |
| `labs-survey` | 切片、大纲、编译、版本、增量提案、重构建议 | labs-core、labs-llm、labs-taxonomy | MIT |
| `labs-bibverify` | DOI/arXiv/Crossref 元数据核验、作者/标题清洗 | labs-core、labs-reading | MIT |
| `labs-ingest` | 入库流水线、笔记生成、去重/修复 | 上述多个模块 | MIT |
| `labs-recommend` | 画像、抓取、评分、TLDR、经典补齐 | labs-core、labs-llm、labs-rag、labs-taxonomy | MIT |

- 子包有独立版本节奏（见各仓 `pyproject.toml`）；离线包运行使用包根集成的 `zjnote/` 代码。
- 独立安装：进入对应目录 `pip install .`；模块之间不依赖主仓 `zjnote`。
- 许可：`labs-reading` 独立声明并分发为 **AGPL-3.0-or-later**（核心依赖 PyMuPDF）；其他独立模块保持 MIT；与 `labs-reading` 或离线包组合使用时，组合物按 AGPL 履行义务。详见各目录 `LICENSE` / `NOTICE`、仓库根 `LICENSE-AGPL-3.0-or-later.txt` / `SOURCE-OFFER.md`。
