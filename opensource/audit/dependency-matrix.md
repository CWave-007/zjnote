# 子仓依赖矩阵（自动生成，勿手改）

- 主仓版本：`1.54.0`
- 生成：`python3 opensource/build_repos.py`；校验：`--check`
- 源 commit：`849c42fa096e`

| 子仓 | 包名 | 实际依赖（由 import 实测） | 声明 deps | 允许的上行引用（可选增强） |
|---|---|---|---|---|
| labs-core | `labs_core` | — | — | — |
| labs-llm | `labs_llm` | core | core | — |
| labs-taxonomy | `labs_taxonomy` | core | core | — |
| labs-reading | `labs_reading` | core, llm, rag | core, llm | `zjnote.reading.layout`→`zjnote.rag.index`（页面自愈重排要读 rag 的 LAYOUT_VERSION 触发重索引；两处都是 try/except 包裹的可选增强）; `zjnote.reading.figures`→`zjnote.rag.index`（同上：图卡侧车版本号与 LAYOUT_VERSION 对齐，缺失时回落固定值） |
| labs-rag | `labs_rag` | core, llm, reading | core, llm, reading | — |
| labs-survey | `labs_survey` | core, llm, taxonomy | core, llm, taxonomy | — |
| labs-ingest | `labs_ingest` | bibverify, core, llm, rag, reading, survey, taxonomy | core, llm, reading, rag, taxonomy, survey, bibverify | — |
| labs-bibverify | `labs_bibverify` | core, reading | core | `zjnote.ingest.authors`→`zjnote.reading.pdfsrc`（PDF 词级兜底抽作者；try/except 包裹，未装 labs-reading 时退回 pdfplumber 文本层）; `zjnote.ingest.authors`→`zjnote.ingest.authors_llm`（可选 VLM 复核（authors_llm 本就不在主仓内，缺了就是跳过）） |
| labs-recommend | `labs_recommend` | core, llm, rag, taxonomy | core, llm, rag, taxonomy | — |
