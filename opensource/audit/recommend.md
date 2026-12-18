# labs-recommend 独立核算

**结论：可独立开源：画像/经典检索词/配额/去重键/分数分解全部可复算**　—— 独立部署验收：✓ 通过（耗时 21.4 s）

- 包名：`labs_recommend`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：6 个模块 / 1707 行；随包数据/资源 0 个文件
- 依赖：labs-core, labs-llm, labs-rag, labs-taxonomy　实际引用：core, llm, rag, taxonomy
- 契约测试：19 个测试函数（`opensource/contracts/recommend.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试验证画像聚合（tags 频次前 12、domain 篇数前 3）、stated 隔离、关键词分隔符拆解、经典检索词来自 taxonomy（不是猜 slug）、方向检索式黄金值、配额与引用门槛、三档去重键、`log10(1+cites)×rel×type` 可复算、`run_daily` 排序与条目键集、已在库/已推过两道闸门、补充位去重、缓存与断网锚点兜底、关闭即 disabled、历史持久化。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_recommend`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-recommend/lib/python3.14/site-packages/labs_recommend/__init__.py |
| `python -m labs_recommend --selftest` | ok |
| `pytest tests -q` | exit=0，2.4 s |

## 独立使用的边界（已实测的退化与缺陷）

`fetch`/`classics` 联网路径需网络；去重窗口实际读进程全局 settings（F-20）；`classics` 有 `items` 未定义死代码与写死的 `evidence.source`（F-21）；arXiv 走明文 http（F-22）。

## 生成记录

- 源文件：7 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
