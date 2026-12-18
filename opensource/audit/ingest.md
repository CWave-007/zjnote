# labs-ingest 独立核算

**结论：可独立开源：元数据核验的离线层（XML/meta 标签/CSL-JSON/BibTeX）与笔记双写全部可证**　—— 独立部署验收：✓ 通过（耗时 32.5 s）

- 包名：`labs_ingest`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：23 个模块 / 7109 行；随包数据/资源 0 个文件
- 依赖：labs-core, labs-llm, labs-reading, labs-rag, labs-taxonomy, labs-survey, labs-bibverify　实际引用：bibverify, core, llm, rag, reading, survey, taxonomy
- 契约测试：9 个测试函数（`opensource/contracts/ingest.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试验证 arXiv Atom 与 abs 页解析黄金值、坏输入返回空 dict、CSL-JSON/BibTeX 归一（DOI 小写、bibkey 入 zotero_key）、标题碎裂判定与元数据标题过滤、入库诊断的 hard/soft/warnings 六段结构、笔记建/改/删/列表与 annotations.md 落盘。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_ingest`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-ingest/lib/python3.14/site-packages/labs_ingest/__init__.py |
| `python -m labs_ingest --selftest` | ok |
| `pytest tests -q` | exit=0，1.9 s |

## 独立使用的边界（已实测的退化与缺陷）

Crossref/arXiv 实抓需要网络（未测）；`zip_in.run` 依赖 v0.1 冻结脚本；`classify` 迁移依赖 PDF（F-07）；`meta.json` 有非原子写路径（F-12）。

## 生成记录

- 源文件：24 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
