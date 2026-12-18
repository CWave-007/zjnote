# labs-taxonomy 独立核算

**结论：可独立开源：门类数据随包、分类可解释、搬移有回滚尝试（回滚不完整）**　—— 独立部署验收：✓ 通过（耗时 13.0 s）

- 包名：`labs_taxonomy`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：4 个模块 / 891 行；随包数据/资源 1 个文件
- 依赖：labs-core　实际引用：core
- 契约测试：11 个测试函数（`opensource/contracts/taxonomy.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试验证 taxonomy.yaml 落在包目录内（与 cwd 无关）、16 门类/177 方向全带关键词、明显命中给 top1+置信度、空泛输入必须 unclassified、弱命中仍弃权、两次调用（清缓存后）结果一致、`move_paper` 真搬移后目录/meta/索引三处一致。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_taxonomy`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-taxonomy/lib/python3.14/site-packages/labs_taxonomy/__init__.py |
| `python -m labs_taxonomy --selftest` | ok |
| `pytest tests -q` | exit=0，4.0 s |

## 独立使用的边界（已实测的退化与缺陷）

`PyYAML` 是硬依赖（缺 yaml 的兜底解析会崩，F-01）；搬移失败的回滚只回目录不回索引（F-04）；无 PDF 的库跨方向改分类必失败（F-07）；关键词裸子串匹配有误判（F-08）。

## 生成记录

- 源文件：5 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：1 处　→　`taxonomy.py`：门类数据随包发布（labs_taxonomy/data/taxonomy.yaml）
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
