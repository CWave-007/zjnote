# labs-rag 独立核算

**结论：可独立开源：判栏/索引/检索/引用自检/历史全离线可证**　—— 独立部署验收：✓ 通过（耗时 18.9 s）

- 包名：`labs_rag`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：10 个模块 / 3365 行；随包数据/资源 0 个文件
- 依赖：labs-core, labs-llm, labs-reading　实际引用：core, llm, reading
- 契约测试：9 个测试函数（`opensource/contracts/rag.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试验证双栏判定（gutter 0.47、28 行、栏号 {0,1}）、阅读序（左栏整栏在前）、单栏不误判、合成库建索引 3 块、检索命中第 1 页并带标题/分数、无命中返回空、引用落地 strong/weak 与重叠率 0.667、内置 resource 闸门可用、问答历史往返。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_rag`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-rag/lib/python3.14/site-packages/labs_rag/__init__.py |
| `python -m labs_rag --selftest` | ok |
| `pytest tests -q` | exit=0，2.6 s |

## 独立使用的边界（已实测的退化与缺陷）

`answer` 需要 LLM；`rag/cli.py` 不随仓发布；内置副本 `_compat/resource.py` 与主仓 `qa/resource.py` 逐字节相同（sha256 在 .generated.json）。

## 生成记录

- 源文件：11 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
