# labs-reading 独立核算

**结论：可独立开源：吃已抽好的页行数据即可产出块语义/译文/像素路，无需主仓**　—— 独立部署验收：✓ 通过（耗时 25.8 s）

- 包名：`labs_reading`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：23 个模块 / 22159 行；随包数据/资源 2 个文件
- 依赖：labs-core, labs-llm　实际引用：core, llm, rag
- 契约测试：12 个测试函数（`opensource/contracts/reading.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试用主仓实测固化的 `DEMO_PAGE`（12 行单栏）验证 7 个块的角色序列与首块文本、block_id 稳定、渲染 PNG 与页尺寸、`ink_boxes` 像素路、题注/代码样判定黄金值、段落切分空转、翻译契约（路由/词表注入/prompt 版本键/预算错误/空文本短路）。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_reading`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-reading/lib/python3.14/site-packages/labs_reading/__init__.py |
| `python -m labs_reading --selftest` | ok |
| `pytest tests -q` | exit=0，12.5 s |

## 独立使用的边界（已实测的退化与缺陷）

取词→聚行判栏在 labs-rag（本仓输入是 `page_layout` 行）；页面自愈重排需 labs-rag（未装则 lv 回落、跳过）；`batch.py`（批处理驱动）不随仓发布；OCR 需 `ocr` extra。

## 生成记录

- 源文件：28 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：2 处　→　`zjnote.reading.layout`→`zjnote.rag.index`（页面自愈重排要读 rag 的 LAYOUT_VERSION 触发重索引；两处都是 try/except 包裹的可选增强）；`zjnote.reading.figures`→`zjnote.rag.index`（同上：图卡侧车版本号与 LAYOUT_VERSION 对齐，缺失时回落固定值）

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
