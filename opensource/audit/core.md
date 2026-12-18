# labs-core 独立核算

**结论：可独立开源：存储/配置/引用三层都能在空库根上自证**　—— 独立部署验收：✓ 通过（耗时 6.3 s）

- 包名：`labs_core`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：8 个模块 / 1824 行；随包数据/资源 17 个文件
- 依赖：无（仅标准库）　实际引用：—
- 契约测试：15 个测试函数（`opensource/contracts/core.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试覆盖 迁移幂等、设置项读写、真源原子写、note 小节与标注往返、三种引用样式的黄金串、memo 失效、设置落盘；全部与主仓 v1.44.28 输出逐字一致。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_core`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-core/lib/python3.14/site-packages/labs_core/__init__.py |
| `python -m labs_core --selftest` | ok |
| `pytest tests -q` | exit=0，2.1 s |

## 独立使用的边界（已实测的退化与缺陷）

独立安装后库根默认 = 当前工作目录（必须设 `ZJNOTE_HOME`，否则 `secrets.json` 也跟着 cwd）。`core/meminfo.py`（跨仓缓存登记表）不随本仓发布。

## 生成记录

- 源文件：43 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：1 处　→　`config.py`：独立安装后 __file__ 在 site-packages 内，包父目录不再是库根
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
