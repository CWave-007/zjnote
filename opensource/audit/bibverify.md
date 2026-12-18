# labs-bibverify 独立核算

**结论：可独立开源（第四十七轮 D1 解耦后新增）：元数据可信度层自成一体**　—— 独立部署验收：✓ 通过（耗时 10.3 s）

- 包名：`labs_bibverify`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：6 个模块 / 1863 行；随包数据/资源 0 个文件
- 依赖：labs-core　实际引用：core, reading
- 契约测试：9 个测试函数（`opensource/contracts/bibverify.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试验证 arXiv Atom/abs 页解析黄金值、坏输入返回空、标题碎裂判定与元数据标题过滤、DOI 语法/提取/arXiv-DOI 判定、norm_title 与 title_sim 黄金值、作者匹配与 person_key 归一；并**用 AST 断言**本仓不再 import 任何 zjnote/labs_ingest 模块（这就是它能拆出来的原因）。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_bibverify`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-bibverify/lib/python3.14/site-packages/labs_bibverify/__init__.py |
| `python -m labs_bibverify --selftest` | ok |
| `pytest tests -q` | exit=0，2.2 s |

## 独立使用的边界（已实测的退化与缺陷）

Crossref/arXiv 实抓需要网络（契约测试只覆盖离线解析层）；`authors` 的 PDF 词级兜底依赖 labs-reading（未装则退回 pdfplumber 文本层）；`authors_llm` 模块从不存在（已删死分支）。

## 生成记录

- 源文件：6 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：2 处　→　`zjnote.ingest.authors`→`zjnote.reading.pdfsrc`（PDF 词级兜底抽作者；try/except 包裹，未装 labs-reading 时退回 pdfplumber 文本层）；`zjnote.ingest.authors`→`zjnote.ingest.authors_llm`（可选 VLM 复核（authors_llm 本就不在主仓内，缺了就是跳过））

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
