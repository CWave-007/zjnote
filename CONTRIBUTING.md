# 贡献指南（CONTRIBUTING）

> 主仓已是 git 仓库（有提交历史与发布 tag），分支、提交与门禁规则如下。
> 本文件描述的是**当前实际协作方式**，不是"未来规划"。

## 0. 先读什么

| 顺序 | 文件 | 为什么 |
|---|---|---|
| 1 | `README.md` | 它是什么、怎么跑起来、质量门有哪些 |
| 2 | `docs/ARCHITECTURE.md` | 文件放哪、数据怎么流（10 分钟读完） |
| 3 | `docs/介绍-总体架构与数据流.html` | 对外介绍版：六条链路 + 分层 + 真源边界 |
| 4 | `docs/2026-10-14-知识库架构规范.md` | 架构规范真源（冻结版） |
| 5 | `CONTRIBUTING.md`（本文件） | 协作与门禁规则 |

## 1. 六条硬纪律

1. **数据防火墙**：不得把 `papers/`、`new/`、`data/`、`index/`、`bib/`、`notes/surveys/`、`notes/reports/`、`archive/` 下的任何内容纳入版本管理或推到远端。判据只有一句：*"换台机器 clone 后缺了它就跑不起来"才入库*。
2. **文件即真源**：任何功能不得把状态只写进 SQLite。派生数据必须能通过 `zjnote index build --rebuild` 重建。
3. **零编造**：模型产出的每条论断必须携带可解析锚点（`doc_id + page + char_range`）或库内引用 key（`[[@bibkey]]`）；解析不出就降级或删除，不许默默保留。
4. **契约不静默变更**：改 `meta.json` / `note.md` / `survey_spec.json` / HTTP 契约 / 侧车签名常量前，先写文档并同步 `docs/api-contracts.md` 与记忆文件里的决策记录。
5. **默认行为零漂移**：任何重构都必须让默认路径的**输出逐字节不变**（九类快照 + 行为指纹 + 既有断言一条不改）。要改行为，就单开一次改动并配回归测试。
6. **冻结纪律**：每个里程碑结束执行 `python3 scripts/repo_tool.py freeze --tag vX.Y.Z`，产出可复算清单与可复原快照。

## 2. 本地开发环境

```bash
# 依赖装到本地目录（不污染系统 Python；v1.53 L1-B 起含 PyMuPDF/AGPL-3.0-or-later）
python3 -m pip install --target .pylibs -r requirements.txt
python3 -m pip install --target .pylibs pytest ruff
export PYTHONPATH=$PWD:$PWD/.pylibs

# 环境体检 / 起服务 / 跑测试
python3 -m zjnote doctor
python3 -m zjnote serve --port 8788
python3 -m pytest tests -q                 # 离线可跑，不需要密钥
make lint                                  # ruff 静态检查
```

> **关于可选的重型后端**：图表"真值层"支持一个可选后端（AGPL 许可，见 `README.md` 的"许可与第三方"与
> `NOTICE`）。它**默认不安装、普通开发不需要**，也**不进任何发行物**；只有你要改那条路径时才按需自行安装。
> 贡献者的默认依赖里不应包含 AGPL 组件。

### 2.1 密钥与真库

- 密钥只走环境变量（或库根下已被忽略的 `secrets.json`）；**不要把任何密钥写进代码、测试或提交**。
- 测试必须能**离线**跑通；需要模型的地方用注入的假客户端（`FakeLLM`）或录制样本。
- **不要让测试或脚本写用户真库**：需要真实数据的测试用只读开关（`page_blocks(write=False)`、`create_app(settings, readonly=True)` 等）或临时库（`ZJNOTE_HOME=/tmp/...`）。

## 3. 开发流程

| 步骤 | 做法 |
|---|---|
| 1. 分支 | 从当前基线切功能分支（`feat/<简述>` / `fix/<简述>`）；`main` 只放可发布状态 |
| 2. 并行改 | 需要同时开多个工作树时用 `git worktree add`，避免弄脏主工作树（发布面要求干净树） |
| 3. 改代码 | 先读对应模块与门禁；**改默认行为前先改测试契约**，并把"为什么"写进提交信息 |
| 4. 自检 | 跑 §5 的提交前自检（四道门 + 八条硬门），红了先修，不要 `--no-verify` 绕 |
| 5. 提交 | 见 §4 的提交信息规范；一处逻辑一个提交，不混"顺手重构" |
| 6. 冻结 | 里程碑收口跑 `python3 scripts/repo_tool.py freeze --tag <版本>`，再走发布流水线（见 §6） |

## 4. 提交信息

```
<type>(<scope>): <简述>

<可选正文：为什么改、改前改后行为差异、验证证据（命令/输出摘要）>
```

- `type`：`feat` / `fix` / `docs` / `refactor` / `test` / `chore`
- `scope`：模块名（如 `ingest` / `rag` / `survey` / `reading` / `qa` / `opensource`）
- 涉及**行为变化**必须在正文写清"改前 vs 改后"，并给出可复跑的命令。
- 涉及**数据面**（迁移、删除、重写侧车）必须写"影响清单 + 回滚方式"。

## 5. 提交前自检

### 5.1 四道基础门

| 门 | 命令 | 通过标准 |
|---|---|---|
| 语法 | `python3 -m compileall -q scripts zjnote` | 无输出 |
| 单测 | `python3 -m pytest tests -q` | 全绿（离线） |
| 静态 | `make lint`（ruff） | 无新增告警 |
| 治理 | `python3 scripts/repo_tool.py readiness` | 数据泄漏 / 密钥 / 个人路径均为 ✅ |

### 5.2 一条命令跑完验收

```bash
python3 -m zjnote qa accept --subset full        # 日常：结构门 + 活体门 + 轻硬门
python3 -m zjnote qa accept --subset release     # 发布前：再加重门（可复现 / 性能 / 打包）
python3 -m zjnote qa accept --only <门名> --force # 单门复跑
```

### 5.3 八条硬门（改了对应面就必须跑）

| 门 | 何时必须跑 | 命令 |
|---|---|---|
| 静默失败棘轮 | 改任何 `except` / 错误处理 | `python3 scripts/r48_silent_audit.py` |
| 尾巴绝对计数 | 改数据面（侧车 / 版面 / 翻译 / 术语） | `python3 scripts/r48_tails_audit.py --no-deep` |
| 发布面审计 | 改版本号、文档、生成物、发布脚本 | `python3 scripts/r48_release_audit.py` |
| 可复现门 | 改快照器 / 索引 / 指纹相关 | `python3 scripts/r48_reproduce.py --quick` |
| 真库隔离 | 改测试、门禁、任何可能写库的路径 | `python3 scripts/r48_isolate_probe.py`（pytest 门已内嵌） |
| 快照等价 | 改默认路径行为（重构/优化） | `python3 -m pytest tests/test_round47_equivalence.py -q` |
| 性能不退化 | 改热路径（导入 / 检索 / 翻译 / 图内文字） | `python3 scripts/r48_perf_baseline.py --aa` |
| 打包冒烟 | 改 `pyproject.toml` / `MANIFEST.in` / 前端定位 / 随包数据 | `python3 -m zjnote qa accept --subset release --only pkg` |

> **skip 不是 pass**：缺真库或缺基线时门会记 `skip` 并打印原因；不要把 skip 当通过写进提交信息。

## 6. 子仓与发布流水线

主仓是唯一真源，`opensource/` 是生成器目录（细节见 `opensource/README.md` 与 `opensource/RELEASE-PIPELINE.md`）：

```bash
python3 opensource/build_repos.py                  # 生成/覆盖 opensource/repos/labs-*
python3 opensource/build_repos.py --check          # 漂移检查（CI 必跑）
python3 opensource/verify_repos.py                 # 9 个仓的独立部署验收（干净 venv）
python3 opensource/build_repos.py --print-matrix   # 刷新依赖矩阵
```

- **`opensource/repos/**` 是生成物，禁止手改**——改了会被 `--check` 抓出来，一律回主仓改再重新生成。
- 子仓发布顺序按拓扑序（`core → llm → taxonomy → bibverify → reading → rag → survey → ingest → recommend`），因为子仓之间是精确版本依赖。
- 发布前跑 `bash scripts/release_preflight.sh`（密钥 / AGPL / 个人路径 / 数据防火墙 / 文档新鲜度）。

## 7. 文档纪律

- 用户可感知的变化必须同时更新 `CHANGELOG.md`（只写能感知的，不写内部重构流水）。
- 对外文档（`README.md`、`docs/介绍-*.html`）**不写内部轮次代号、不写个人绝对路径、不写会漂的数字**；
  需要数字时给命令让读者自己取。
- 版本号只有一个真源：`zjnote/__init__.py` 的 `__version__`；元数据与文档跟随它，不各写一份。
