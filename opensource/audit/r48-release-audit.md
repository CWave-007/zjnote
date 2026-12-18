# 第四十八轮 P0-5 · 发布面审计报告（P0 基线）

> 本报告由 `scripts/r48_release_audit.py` 自动生成（**只读审计，不修改任何被审计文件**）。
> 生成时间：`2026-12-15T21:21:59`；工作区：`<repo>`；
> 机读结果：`.work/r48/evidence/p0-5-release-audit.json`（schema `p0-5-release-audit/1`）。

## 0. 结论

- 检查项 **64** 项：✅ PASS **52** / ⚠️ WARN **2** / ❌ FAIL **10**
- 其中必须修：FAIL **10** 项、WARN **0** 项；可接受（历史开发记录/开发残留）**6** 项（其中 PASS 4 项）
- 退出码：`1`（任一 FAIL ⇒ 1，可直接接 CI）
- **发布面被阻断**：存在 FAIL 项，修完前不得进入 P4 开源发布。

## 1. P0 阶段基线状态

| 基线项 | 值 | 说明 |
|---|---|---|
| 主版本（代码真源） | `1.53.0` | `zjnote/__init__.py` 的 `__version__` |
| 发布 tag | `v1.53.0` @ `11e115c51818b5f143fecb72d3953bcfe40c8c88` | `git rev-list -n1 v1.53.0` |
| HEAD | `11e115c51818`（等于 tag） | `git rev-parse HEAD`；分支 `dev/v1.53.0` |
| 离线包 | `/mnt/e/zjnote-v1.53.0-offline.zip` | VERSION `1.53.0`，1059 个条目 |
| git remote | 无 | 发布动作尚不存在 |
| 跟踪文件数 | 1757 | `git ls-files` |
| 9 子仓快照 | 9 个 .generated.json，version = 1.53.0 | 9/9 仓一致 = `11e115c51818` |
| 证据链（子仓验收 / 依赖矩阵） | 记录版本 1.52.0；记录时间 `2026-12-15T12:08:12`（文件 opensource/audit/verify-last.json） | 源 commit = `ee3c128ab26e726861b6207aeb948105f7154918`（dependency-matrix.md:5）；差异含非元数据文件：['LICENSE-AGPL-3.0-or-later.txt', 'NOTICE', 'SOURCE-OFFER.md'] |
| 冻结证据 | 缺失文件：docs/freeze/v1.53.0-freeze.md, docs/freeze/v1.53.0-manifest.tsv | `docs/freeze/` 是版本链资产（含 267 个历史文件） |
| CI 门 | 已包含；pytest / 生成物校验未加 | 见 G-06 / G-07 / G-08 |
| 工作树 | 被跟踪改动 0 项；未跟踪 0 项 | 基线冻结要求干净树（P0 阶段并行任务在写文件） |

> **P0 阶段基线结论**：代码基线已冻结在 `v1.53.0`（commit `11e115c51818`，HEAD 一致），离线包版本一致；但**冻结产物未入库、证据链仍停在上一版/上一轮、文档版本三处漂移、GitHub 侧零动作**，即「代码面就绪、发布面未就绪」。下表按「发布阻断 / 待收口 / 可接受」三层给出全部证据。

**P0 阶段其它交付物的现场状态**（只做存在性记录，不参与 PASS/FAIL 判定）：

| P0 任务 | 交付物 | 现场状态 |
|---|---|---|
| P0-1 冻结基线 | `docs/freeze/v1.53.0-freeze.md` + `docs/freeze/v1.53.0-manifest.tsv` | 缺失 / 缺失（见 V-06：未入库） |
| P0-2 G2 快照可复现 | `tests/golden/round47/MANIFEST.json` | 存在（旧 commit，见 E-05） |
| P0-3 全门基线 | `data/qa/` 留档 | 不在本审计的只读范围（需跑门禁，见 P0-3 报告） |
| P0-4 性能基线 | `data/perf/r48-baseline.json` | 缺失 |
| P0-5 发布面审计 | `scripts/r48_release_audit.py` + 本报告 + JSON 证据 | 存在（本文件） |
| P0-6 隔离审计 | `scripts/r48_isolate_probe.py` | 存在 |

## 2. ❌ 必须修 · 发布阻断（FAIL，退出码 1）

| ID | 分组 | 检查项 | 期望 | 实际 | 状态 | 修复建议 |
|---|---|---|---|---|---|---|
| V-05 | 版本一致性 | docs/freeze/ 最新冻结 tag 等于当前基线 | 存在 `docs/freeze/v1.53.0-{freeze.md,manifest.tsv}` 且为最新 | 最新冻结 tag = `v1.52.0`（共 105 个版本有冻结记录） | ❌ FAIL | 跑 `python3 scripts/repo_tool.py freeze --tag v&lt;版本&gt;`（P0-1） |
| V-06 | 版本一致性 | 当前基线的冻结产物已入库（git tracked） | `docs/freeze/v1.53.0-*` 存在且 `git ls-files` 可见（冻结即发布基线证据） | 缺失文件：docs/freeze/v1.53.0-freeze.md, docs/freeze/v1.53.0-manifest.tsv | ❌ FAIL | P0-1 收口时把冻结摘要 + 清单一起提交（未入库的冻结不算证据） |
| E-01 | 证据新鲜度 | opensource/audit/verify-last.json 记录的子仓验收版本等于当前基线 | 9 仓 import 实测版本 = `1.53.0`（验收=发布版本） | 记录版本 1.52.0；记录时间 `2026-12-15T12:08:12`（文件 opensource/audit/verify-last.json） | ❌ FAIL | 发布前在 v1.53.0 上重跑 `opensource/verify_repos.py` 并更新该 JSON（P0-3/P4） |
| E-03 | 证据新鲜度 | dependency-matrix.md 记录的主仓版本等于当前基线 | 主仓版本 = `1.53.0` | 主仓版本 = `1.52.0`（dependency-matrix.md:3） | ❌ FAIL | 重跑 `python3 opensource/build_repos.py` 重新生成依赖矩阵 |
| E-04 | 证据新鲜度 | dependency-matrix.md 记录的源 commit 等于当前 tag commit | 源 commit = 当前 tag `v1.53.0` 的 commit `11e115c51818b5f143fecb72d3953bcfe40c8c88` | 源 commit = `ee3c128ab26e726861b6207aeb948105f7154918`（dependency-matrix.md:5）；差异含非元数据文件：['LICENSE-AGPL-3.0-or-later.txt', 'NOTICE', 'SOURCE-OFFER.md'] | ❌ FAIL | 重跑 build_repos.py（生成器应记录发布 tag 的 commit） |
| E-05 | 证据新鲜度 | tests/golden/round47/MANIFEST.json 的 source_commit 等于当前 tag commit | source_commit = `11e115c51818b5f143fecb72d3953bcfe40c8c88`（tag `v1.53.0`） | source_commit = `ee3c128ab26e726861b6207aeb948105f7154918`（= tag `v1.52.0`）；差异含非元数据文件：['LICENSE-AGPL-3.0-or-later.txt', 'NOTICE', 'SOURCE-OFFER.md'] | ❌ FAIL | P0-2/P0-3 重拍基线后在冻结 commit 上重生成 MANIFEST（基线必须可反查到发布 commit） |
| E-06 | 证据新鲜度 | golden MANIFEST 记录的版本等于当前基线 | MANIFEST.version = `1.53.0` | MANIFEST.version = `1.52.0`（taken_at 2026-12-15T12:02:59） | ❌ FAIL | 与 E-05 一起重拍 |
| E-08 | 证据新鲜度 | v1.45.1 冻结摘要与清单同时存在 | 冻结摘要（可读）+ 逐文件清单（可复算）成对存在 | docs/freeze/v1.53.0-freeze.md: 缺失, docs/freeze/v1.53.0-manifest.tsv: 缺失 | ❌ FAIL | `python3 scripts/repo_tool.py freeze --tag v&lt;版本&gt;` |
| T-03 | 生成物可追溯 | 9 仓 source_dirty = false（生成时工作树干净） | 9/9 仓 `source_dirty = false`（RELEASE-PIPELINE.md §3 第 3 条） | 9/9 仓为 `True` | ❌ FAIL | 发布 tag 上从干净工作树重新生成子仓，并在生成器里记录 dirty 状态（否则外部无法反查） |
| G-01 | GitHub 就绪 | 主仓存在 git remote（发布动作存在的第一证据） | 至少一个 remote（origin），且指向目标 org 的仓库 | 无 remote（`git remote -v` 为空） | ❌ FAIL | 先拍板 org/仓名，再 `git remote add origin ...`（规划 §9.4 / §15-D1） |

## 3. ⚠️ 必须修 · 发布前应收口（WARN，不阻断退出码）

（无待收口项：无）

## 4. ✅ 可接受（历史开发记录 / 开发残留，登记备查）

| ID | 检查项 | 实际情况 | 状态 | 处置口径 |
|---|---|---|---|---|
| J-04 | .work/prof-* 开发残留档案数量与体积（开发残留，可接受） | 0 个目录 | ✅ PASS | — |
| J-08 | AGENTS.md 被跟踪且含个人工作区路径（发布面决策项） | 无本机路径 | ✅ PASS | — |
| D-07 | memory/MEMORY.md 的最新版本号已跟到当前基线 | 已包含 | ✅ PASS | — |
| D-08 | .jspace/WORKSPACE.md 的基线版本已更新 | 未包含；最高版本 `v1.50.0`（最后同步见文件头 2026-10-31） | ⚠️ WARN | P0 收口时更新收口档案（Goal/Verified/Open/Next） |
| D-09 | docs/api-contracts.md 已跟到当前基线（契约不许静默漂移） | 未包含；最高版本 `v1.52.0`；文件年龄 0 天 | ⚠️ WARN | P7 收口时补本轮契约变更；或明确其「随版本归档」的维护方式 |
| D-11 | docs/repo/github-readiness.md 不再是「预备未激活」状态 | 0 处 | ✅ PASS | — |

> 口径：这些项**不是发布阻断**——`memory/`、`.jspace/`、`.work/` 均被 `.gitignore` 忽略，不随产品发布；历史冻结记录（`docs/freeze/` 267 个文件）是版本链资产，保留。

## 5. ✅ 必须修口径通过项（48 项；可接受项的通过情况见 §4）

| ID | 分组 | 检查项 | 实际 |
|---|---|---|---|
| V-01 | 版本一致性 | 主版本号真源（zjnote/__init__.py）可解析 | __version__ = `1.53.0` |
| V-02 | 版本一致性 | pyproject.toml version 与代码真源一致（pip 元数据用这个） | version = `1.53.0`（pyproject.toml:7） |
| V-03 | 版本一致性 | CHANGELOG.md 最新条目与代码真源一致 | 最新条目 = `v1.53.0`（CHANGELOG.md:5） |
| V-04 | 版本一致性 | README.md 顶部版本块与代码真源一致 | 版本块 = `v1.53.0`（README.md:5） |
| V-07 | 版本一致性 | 9 个子仓 .generated.json 版本号一致且等于当前基线 | 9 个 .generated.json，version = 1.53.0 |
| V-08 | 版本一致性 | 子仓数量为 9（repos.yml 清单 = 实际生成物） | 目录 9 个 / 生成元数据 9 个 / repos.yml 顶层条目 9 个 |
| V-09 | 版本一致性 | 离线包 VERSION 内容与代码真源一致 | VERSION = `v1.53.0`；包版本 = `1.53.0`；条目 1059；文件 /mnt/e/zjnote-v1.53.0-offline.zip |
| V-10 | 版本一致性 | 子仓 pyproject 的精确依赖版本与主仓同号 | 全部同号 |
| E-02 | 证据新鲜度 | verify-last.json 的时间新鲜度（发布前应重拍） | `2026-12-15T12:08:12` ⇒ 距今 0.4 天 |
| E-07 | 证据新鲜度 | .work/os_deploy/fp_r47_final.json 可反查到版本/commit | 实际字段 ['digest', 'items', 'kind', 'pages', 'source_commit', 'taken_at', 'version']（126 项 / 126 页） |
| T-01 | 生成物可追溯 | 9 仓 .generated.json 的 source_commit 等于当前发布 tag 的 commit | 9/9 仓一致 = `11e115c51818` |
| T-02 | 生成物可追溯 | 9 仓 source_commit 彼此一致（同一批生成） | 1 种 commit：be1008cd6cdb |
| T-04 | 生成物可追溯 | 9 仓逐文件 sha256 可复算（源文件或生成物至少一侧对得上） | 校验 135 条：命中源文件 42 / 仅命生成物 93 / 两侧不符 0 / 缺失 0 |
| T-06 | 生成物可追溯 | .generated.json 的逐文件清单无重复/歧义记录 | 无重复记录 |
| T-05 | 生成物可追溯 | 主仓工作树无被跟踪文件的改动（可生成干净快照） | 被跟踪改动 0 项；未跟踪 0 项 |
| J-01 | 发布面杂物 | git 跟踪文件里没有 0 字节文件（如根目录 `server`） | 0 个：[] |
| J-02 | 发布面杂物 | git 跟踪文件里没有临时/备份后缀 | 0 个 |
| J-03 | 发布面杂物 | 无陈旧 worktree（.work/base-* 等历史基线检出的目录） | 仓库内额外 worktree 0 个；仓库外协作 worktree 3 个（不计入杂物） |
| J-05 | 发布面杂物 | scripts/ 无顶层 `import fitz`（AGPL 许可残余） | 顶层 0 处；函数内惰性导入 1 处：['r1_marksheet.py:81'] |
| J-06 | 发布面杂物 | 离线包内无备份/临时文件（发布物本身要干净） | 0 个 |
| J-07 | 发布面杂物 | 离线包内不含用户机密/运行时库（secrets.json / .env / *.sqlite） | 0 命中（1 个 zjnote.json 为种子配置，密钥字段为空，已核） |
| J-09 | 发布面杂物 | .gitignore 覆盖开发目录与产物目录（数据防火墙第一道） | 全部覆盖 |
| D-01 | 文档旧事实 | opensource/README.md 子仓数量口径 = 9（不再写「8 个」） | 无旧口径 |
| D-02 | 文档旧事实 | opensource/README.md 不再宣称 PyYAML 是硬依赖 | 无旧说法 |
| D-03 | 文档旧事实 | opensource/README.md 里的版本号/命令示例 = 当前基线 | 无旧版本引用 |
| D-04 | 文档旧事实 | CONTRIBUTING.md 不再写「尚未启用 git」 | 无旧表述 |
| D-05 | 文档旧事实 | CONTRIBUTING.md 与 L1-B 许可口径一致（不再宣称无 AGPL 依赖） | AGPL/PyMuPDF 说明 4 处；旧口径命中 0 处；样例：L28: # 依赖装到本地目录（不污染系统 Python；v1.53 L1-B 起含 PyMuPDF/AGPL-3.0-or-la; L40: &gt; **关于可选的重型后端**：图表"真值层"支持一个可选后端（AGPL 许可，见 `README.md` 的"许可与第; L42: &gt; 贡献者的默认依赖里不应包含 AGPL 组件。 |
| D-06 | 文档旧事实 | opensource/RELEASE-PIPELINE.md 的版本示例 = 当前基线 | 无旧版本引用 |
| D-10 | 文档旧事实 | .github/workflows/ci.yml 顶部注释不再写「当前本地无 git」 | 无旧注释 |
| G-02 | GitHub 就绪 | 9 个子仓可独立发布（生成物完整；推送时再 init） | 可发布 9/9（缺 无）；已 init 0/9（主仓内故意不 init） |
| G-03 | GitHub 就绪 | 子仓 pyproject 的 Homepage 不含 `&lt;org&gt;` 占位 | 0/9 仓仍为 `https://github.com/&lt;org&gt;/zjnote` 占位：[] |
| G-04 | GitHub 就绪 | opensource/repos.yml 的 homepage 不含 `&lt;org&gt;` 占位 | `https://github.com/zjnote/zjnote`（repos.yml:22） |
| G-05 | GitHub 就绪 | 主仓 pyproject.toml 有 [project.urls]（首页/仓库/问题） | 存在 |
| G-06 | GitHub 就绪 | .github/workflows/ci.yml 跑 pytest | 包含 |
| G-07 | GitHub 就绪 | .github/workflows/ci.yml 校验子仓生成物（build_repos --check） | python opensource/build_repos.py --check |
| G-08 | GitHub 就绪 | .github/workflows/ci.yml 跑子仓独立验收（verify_repos） | python opensource/verify_repos.py --report opensource/audit/verify-ci.json |
| G-09 | GitHub 就绪 | .github/workflows/ci.yml 已有数据防火墙门（readiness） | 已包含 |
| G-10 | GitHub 就绪 | 发布流程文档存在（RELEASE-PIPELINE.md） | 存在 |
| M-01 | 缺失文件 | tests/test_round47_graph.py 存在（规划声称有） | 存在 |
| M-02 | 缺失文件 | 发布必备文件齐全（LICENSE / NOTICE / SECURITY / README） | 全部存在 |
| M-03 | 缺失文件 | docs/api-contracts.md 存在（契约真源） | 存在，0 天未改（2026-12-15） |
| F-01 | 数据防火墙 | git 跟踪文件不含语料/派生目录（papers/ data/ new/ index/ bib/ archive/） | 0 命中 |
| F-02 | 数据防火墙 | git 跟踪文件不含密钥/本地配置（.env / secrets.json / zjnote.json） | 0 命中（仅 .env.example 在库，符合预期） |
| F-03 | 数据防火墙 | git 跟踪文件不含 PDF / zip / sqlite 等二进制大件 | 0 命中 |
| F-04 | 数据防火墙 | README/CONTRIBUTING 明写数据防火墙判据（机制可被新贡献者执行） | 已写明 |
| X-01 | 契约一致性 | repos.yml python_requires 与主仓 pyproject requires-python 一致 | repos.yml `&gt;=3.11`（L26） vs 主仓 pyproject `&gt;=3.11` |
| X-02 | 契约一致性 | L1-B：主仓 pyproject 声明 PyMuPDF（AGPL）且许可为 AGPL-3.0-or-later | 依赖命中 1 处；license AGPL=True |
| X-03 | 契约一致性 | L1-B：requirements.txt 含 PyMuPDF（与 pyproject/离线包一致） | 依赖行命中 1 处 |

## 6. 复跑与接入 CI

```bash
# 人类可读摘要 + 落盘 JSON/MD（默认）
python3 scripts/r48_release_audit.py

# 机读 JSON 到 stdout（管道给 CI / jq）
python3 scripts/r48_release_audit.py --json

# 只审不写（不产生任何文件）
python3 scripts/r48_release_audit.py --no-write

# CI 里当门禁：FAIL 直接退出 1
python3 scripts/r48_release_audit.py --json > r48-audit.json || exit 1
```

## 7. 审计边界（诚实声明）

- **只读**：脚本不修改任何被审计文件；只写 `.work/r48/evidence/p0-5-release-audit.json` 与 `opensource/audit/r48-release-audit.md`。
- **不联网、不跑 pytest、不装依赖**：验证的是「发布面事实一致性」，不是功能正确性；单元测试/门禁结果见 P0-3 与 P1 报告。
- **版本基线取自 `zjnote/__init__.py`**：本脚本可在后续轮次直接复跑（改版本号即跟随），不写死 v1.45.1。
- **离线包**默认取 `/mnt/e/zjnote-v*-offline.zip` 中最新一个，可用 `--offline-zip` 指定。
- **点快照**：报告是生成时刻的现场快照。P0 阶段其它任务在共享工作区并行写入（如 P0-2 改 `scripts/round47_snapshot.py` 与 `tests/golden/round47/*`），因此 T-05 等工作树类检查会随并行进度翻转——以复跑结果为准。
