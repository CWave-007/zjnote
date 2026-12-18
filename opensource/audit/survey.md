# labs-survey 独立核算

**结论：可独立开源：切片/合并/对比/大纲/骨架编译在无模型时也有确定输出**　—— 独立部署验收：✓ 通过（耗时 18.5 s）

- 包名：`labs_survey`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：15 个模块 / 4787 行；随包数据/资源 0 个文件
- 依赖：labs-core, labs-llm, labs-taxonomy　实际引用：core, llm, taxonomy
- 契约测试：10 个测试函数（`opensource/contracts/survey.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试验证切片入选集合与 fingerprint/spec_hash 确定性、合并去重与编号首次出现序、版本对比三态、大纲快照落在库根内、大纲校验三条中文问题、分类黄金 topic/置信度、`use_llm=False` 的骨架文稿（引言/参考文献/白名单）、legacy 基线 sha256 与归档 TSV。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_survey`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-survey/lib/python3.14/site-packages/labs_survey/__init__.py |
| `python -m labs_survey --selftest` | ok |
| `pytest tests -q` | exit=0，2.6 s |

## 独立使用的边界（已实测的退化与缺陷）

`compare/merge/batch` 存在隐藏建 LLM 的路径（F-09）；`compile.py` 的 locked 重试缺 `import time`（F-10）；同秒两次保存会覆盖快照（F-11）。

## 生成记录

- 源文件：16 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
