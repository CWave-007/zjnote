# 发布检查单（Release Checklist）

> 一次发布 = 主仓 1 个 tag + 9 个子仓 tag + 1 个离线包 + 1 条 GitHub Release。
> 本检查单按**执行时间序**排（A → F，末尾两节是回滚与发布后核验），每一步都给**命令**与**期望证据路径**。
> 与 `RELEASE-PIPELINE.md`（为什么这么做）配套使用：本文是"勾选表"，那边是"原理与判据"。

## 0. 使用规则（先读，避免假绿）

1. **一份检查单只覆盖一次发布**；复制到 `.work/r48/release-<版本>-checklist.md` 逐项打勾，勾完归档。
2. **skip ≠ pass**：任何一项因环境缺失被跳过（无真库 / 无服务 / 无 Windows 机），必须在归档里写明
   `SKIPPED — 理由 + 补跑命令`，**不得打勾**。发布证据链里不允许出现"没跑但算过"。
3. **无证据 = 未通过**：每项的"期望证据"必须真实存在（路径 + rc + 时间），口头确认不算。
4. **版本占位统一**：全文 `v<版本>` 替换为本次发布版本。取值权威 = `python3 opensource/publish_dryrun.py`
   输出的 `version.release_version`（规则：README 开发线 `vX.Y.x` → 发布 `vX.Y.0`；无开发线则沿用 `__version__`）。
5. **命令环境**：除特别说明外均在**主仓根**执行；Python 门统一带 `PYTHONPATH=$PWD/.pylibs:$PWD`
   （漏了会因缺 `pdfplumber` 假红，见 `RELEASE-PIPELINE.md` §6.5）。
6. **一段不过，不许进下一段**。发现 FAIL 就停在那一段修，修完从该段第一项重跑。
7. **禁止在 `qa tasks` / 快照并发窗口里跑本检查单的重门**（G-REPRO / G-ISOLATE / G-TAIL 会合理变红）。

## A. 冻结与一致性（生成 9 子仓**之前**）

| # | 动作 | 命令 | 期望证据 |
|---|---|---|---|
| A-1 | ☐ 版本统一三处 | `grep -n '__version__' zjnote/__init__.py`；`grep -nE '^version' pyproject.toml`；`sed -n '1,12p' README.md` | 三处同号：`__version__` = pyproject `version` = 发布版本；README 写"以 `__version__` 为唯一真源 + 当前开发线 `vX.Y.x`" |
| A-2 | ☐ CHANGELOG 首条定稿 | 手工编辑：把 `## vX.Y.x（开发中，未发布）` 改写成 `## v<版本> — YYYY-MM-DD`，删掉"定稿时重写"占位句 | `CHANGELOG.md` 首个 `## v` 条目 = `v<版本>`；条目只写用户可感知变化 |
| A-3 | ☐ 工作树干净 | `git status --porcelain` | 输出为空（未跟踪产物也应清掉或入 `.gitignore`） |
| A-4 | ☐ 发布 commit | `git add -A && git commit -m "release: v<版本>"` | `git log -1 --format='%h %s'` 首条为 `release: v<版本>` |
| A-5 | ☐ 打 tag 并核对指向 | `git tag -a v<版本> -m "zjnote v<版本>"`；`git rev-list -n1 v<版本>`；`git rev-parse HEAD` | 两条 commit 相同；`git tag --points-at HEAD` 含 `v<版本>` |
| A-6 | ☐ 冻结基线 | `python3 scripts/repo_tool.py freeze --tag v<版本>` | `docs/freeze/v<版本>-freeze.md` + `docs/freeze/v<版本>-manifest.tsv` **已入库**（`git ls-files docs/freeze/v<版本>-*` 非空） |
| A-7 | ☐ 发布 dry-run 全绿 | `python3 opensource/publish_dryrun.py` | `rc=0`；`.work/r48/evidence/p4-publish-dryrun.json` 的 `summary.ready = true`、`blockers = []` |
| A-8 | ☐ 发布面审计 64 项 | `PYTHONPATH=$PWD/.pylibs:$PWD python3 scripts/r48_release_audit.py --json --no-write` | `rc=0`；`.work/r48/evidence/p0-5-release-audit.json` 的 `summary.must_fix_fail = 0`；报告 `opensource/audit/r48-release-audit.md` 头部回写 |
| A-9 | ☐ 发布就绪门（密钥/AGPL/路径/大文件） | `PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote qa release` | `rc=0`；输出 JSON 的 `fatal.secrets/agpl/missing` 全为空 |
| A-10 | ☐ remote 就位（只加不推） | `git remote -v`（缺则 `git remote add origin https://github.com/CWave-007/zjnote.git`） | `origin` = `https://github.com/CWave-007/zjnote.git`；**本段不 push** |
| A-11 | ☐ 分支名对齐 CI | `git branch --show-current` | `main`（CI 的 `push.branches` 写的是 main；当前是 master 时 `git branch -m main`） |

## B. 子仓重生成 / 独立部署验收（9/9）

| # | 动作 | 命令 | 期望证据 |
|---|---|---|---|
| B-1 | ☐ 重新生成 9 仓 | `python3 opensource/build_repos.py` | 9 行 `✓ labs-*: N 个文件`；生成期三道门（依赖声明/上行引用/遗留引用）全过 |
| B-2 | ☐ 生成物零漂移 | `python3 opensource/build_repos.py --check` | `rc=0`（CI 用同一命令挡漂移） |
| B-3 | ☐ 依赖矩阵刷新 | `python3 opensource/build_repos.py --print-matrix` | `opensource/audit/dependency-matrix.md` 的"主仓版本 = v<版本>"、"源 commit = HEAD 前 12 位" |
| B-4 | ☐ 独立部署验收 9/9 | `python3 opensource/verify_repos.py` | `opensource/audit/verify-last.json`：9 仓 `ok=true`、`version` = 发布版本、生成时间 ≤3 天 |
| B-5 | ☐ 每仓必备件齐备 | `python3 opensource/publish_dryrun.py --skip-subprocess`（看子仓矩阵） | 9/9 仓有 `LICENSE` / `NOTICE` / `README.md` / `tests/test_contract.py`（dry-run `S-*-F` PASS） |
| B-6 | ☐ 生成物可追溯 | `python3 opensource/publish_dryrun.py --skip-subprocess` | 9/9 仓 `.generated.json` 的 `source_commit == HEAD` 且 `source_dirty == false`（`S-*-G1` / `S-*-G2` PASS） |
| B-7 | ☐ 子仓是独立仓库 | `for d in opensource/repos/labs-*; do [ -d "$d/.git" ] && echo "✓ $d" \|\| echo "✗ $d"; done` | 9/9 有 `.git`（缺则是 F 段 `git init` 的输入，不算已发布） |
| B-8 | ☐ G-PKG 打包安装冒烟 | `python3 -m zjnote qa accept --subset release --only pkg --force` | `data/qa/accept/<版本>/pkg.json`：`state=pass`（wheel 命中 `zjnote/data/taxonomy.yaml` + `share/zjnote/web/**` ≥20 个前端资产） |

## C. 离线包重建 + `--verify` + 真机 `probe-full`

| # | 动作 | 命令 | 期望证据 |
|---|---|---|---|
| C-1 | ☐ 重建离线包（需网络下 Windows 轮子） | `python3 opensource/offline/build_offline.py --version-tag v<版本> --out <输出目录>` | `<输出目录>/zjnote-v<版本>-offline.zip`；构建日志含"白名单剔除 N 个文件"（剔除量应只有 `.pyc`/`gold/`/`.bak`） |
| C-2 | ☐ 只读校验 | `python3 opensource/offline/build_offline.py --verify <输出目录>/zjnote-v<版本>-offline.zip` | `rc=0`，输出 `✓ 校验通过：… 逐文件 sha256 一致 / 轮子 ≥20 / 版本一致 / 卫生/白名单/种子密钥全绿` |
| C-3 | ☐ 真机·无 Key 段探针 | Windows 解压后：`runtime\python.exe -X utf8 scripts\probe-full.py` | 0 FAIL（LLM 段 5 项 SKIP 属正常）；报告 `data\diag-offline-<ts>.json` |
| C-4 | ☐ 真机·发布门 `--with-llm --strict` | `runtime\python.exe -X utf8 scripts\probe-full.py --with-llm --strict` | **37/37 PASS、0 SKIP、rc=0**（`--strict` 下 SKIP 也算失败；含真 LLM 5 项 + 无 Key 降级 3 项） |
| C-5 | ☐ 报告 schema 自检 | `runtime\python.exe -X utf8 scripts\probe-full.py --check-report data\diag-offline-<ts>.json` | `rc=0`（`schema=zjnote-offline-probe/1`，`summary.total/ pass+fail+skip` 自洽） |
| C-6 | ☐ 真机自检脚本 | `scripts\win-verify.bat` | 全 PASS，诊断 `data\diag-offline-<ts>.txt` 归档 |
| C-7 | ☐ 包内版本一致 | C-2 已含（`VERSION` / 包内 `zjnote/__init__.py` / 主仓版本三方一致，README 版本块不滞后） | C-2 日志中三条版本断言全绿 |

> 本机（WSL）能做的等价流程：`--no-zip --skip-download --version-tag v<版本> --out /tmp/r48-offline-dir`
> 组装 + 自检（不写 `/mnt/e`、不重建大包）。真机 Windows 段仍必须人工跑一次，否则 C-3/C-4 记 SKIPPED。

## D. 文档 / CHANGELOG / README / 对外整体介绍

| # | 动作 | 命令 | 期望证据 |
|---|---|---|---|
| D-1 | ☐ 主仓 README 对外可读 | 人工过一遍 `README.md` | 第一屏有版本块 + 定位 + 安装命令；命令示例可复制即用；无内部代号 |
| D-2 | ☐ opensource/README 口径 | `python3 scripts/r48_release_audit.py --no-write`（看"文档旧事实"组） | 9 个子仓口径统一、"PyYAML 可选依赖"、示例版本无旧号（该组 FAIL=0） |
| D-3 | ☐ CONTRIBUTING / SECURITY 更新 | 人工过 `CONTRIBUTING.md` `SECURITY.md` | 无"尚未启用 git"；许可口径与 L1-B 一致（不再写"无 AGPL/仅 MIT"）；写清分支/提交/CI/子仓发布流程 |
| D-4 | ☐ 对外整体介绍存在 | `ls docs/` 找"总体架构与数据流"类文档 | 文档存在且与当前代码一致（架构图/数据流/目录说明）；`docs/` 里无内部计划稿混入对外面 |
| D-5 | ☐ CHANGELOG ↔ release notes 一致 | 对照 A-2 与 F-4 | 同一批亮点、同一版本号、同一日期口径 |
| D-6 | ☐ 发布面审计"文档旧事实"组 | `PYTHONPATH=$PWD/.pylibs:$PWD python3 scripts/r48_release_audit.py --json --no-write` | `summary.by_group["文档旧事实"].FAIL = 0` |

## E. 八条硬门（+ 打包门）

**一条命令跑完（推荐，产物最全）**：

```bash
PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote qa accept --subset release
# 证据：data/qa/accept/<版本>/summary.json（逐门 state=pass|fail|skip|missing）+ 每门 <门名>.json
```

| # | 门 | 单跑命令 | 判据（红 = 什么） | 需要真库/服务 |
|---|---|---|---|---|
| E-1 | ☐ **G-NOSILENT** 静默失败不许新增 | `python3 scripts/r48_silent_audit.py --json -` | 白名单外新增静默 `except` 即红；`MUST_FIX` 未修永远红 | 否 |
| E-2 | ☐ **G-TAIL** 尾巴绝对计数 | `python3 scripts/r48_tails_audit.py --no-deep --json -` | 五项尾巴（缺作者 / lv 旧页 / 图卡侧车 / 未译页 / 术语缺页）任一 > 0 即红 | **是** |
| E-3 | ☐ **G-PUBLISH** 发布面审计 | `python3 scripts/r48_release_audit.py --json --no-write` | 64 项中任一 `must_fix` FAIL 即红 | 否 |
| E-4 | ☐ **G-CONSIST** 版本/证据一致性 | 同 E-3（版本一致 + 证据新鲜度两组） | 版本号在 `__version__` / pyproject / 子仓 / 文档间漂移即红 | 否 |
| E-5 | ☐ **G-REPRO** 可复现 | `python3 scripts/r48_reproduce.py --quick` | 快照双跑 digest 不一致 / 九类与 golden 不一致 / 行为指纹漂移 → 红；`incomplete`（exit 2）≠ 通过 | **是**（无并发写） |
| E-6 | ☐ **G-ISOLATE** 真库隔离 | `python3 scripts/r48_isolate_probe.py --snapshot /tmp/b.json` → 跑门 → `--diff /tmp/b.json /tmp/a.json` | 真库指纹（papers/ + data/ + sqlite + `zjnote.json`/`secrets.json` 字节）有任何变化 → 红 | **是** |
| E-7 | ☐ **G-GOLDEN** 快照等价 | `python3 -m pytest tests/test_round47_equivalence.py -q -o addopts=""` | 九类快照与 golden 基线不等 → 红 | **是** |
| E-8 | ☐ **G-PERF** 性能不退化 | 先起服务 → `python3 scripts/r48_perf_baseline.py --aa --compare-baseline .work/r48/perf/r48-baseline.json` | A/A 噪声带外 `REGRESS` → 红（exit 4）；无正式基线 → 显式 skip（不写通过证据） | **是** + 需服务 |
| E-9 | ☐ **G-PKG** 打包安装冒烟（附门） | `python3 -m zjnote qa accept --subset release --only pkg --force` | wheel 资产命中 + `--target` 安装后 `web_dir()` 命中安装形态 | 否 |

**判定纪律**：`skip` 记 `state=skip + skip_reason`，**不产生通过证据**；不许用 `continue-on-error` 掩盖红门。

## F. tag / 推送 / Release notes

| # | 动作 | 命令 | 期望证据 |
|---|---|---|---|
| F-1 | ☐ 主仓首推 | `git push -u origin main --tags` | GitHub 上 `CWave-007/zjnote` 有 `main` + `v<版本>` tag；本地 `git ls-remote --tags origin` 与 `git tag` 一致 |
| F-2 | ☐ 子仓按拓扑序推 9 个 | 见 `python3 opensource/publish_dryrun.py` 的「发布计划」段（逐仓 `git init -b main` → `add` → `commit` → `tag` → `remote add origin` → `push -u origin main --tags`） | 9 个 `zjnote/zjnote-labs-<name>` 仓库各有 `main` + `v<版本>`；**顺序不能乱**（依赖是精确版本，先发上层会 404） |
| F-3 | ☐ 子仓依赖可解析 | 用干净 venv：`pip download --no-deps labs-ingest==<版本>`（在已发 9 仓后） | 9 个包都能从 `https://github.com/CWave-007/zjnote-labs-*` 拉到；无 404 |
| F-4 | ☐ 生成 Release notes | 以 `opensource/release-notes-TEMPLATE.md` 为模板，落 `.work/r48/release-notes-v<版本>.md` | 四段齐全（亮点 / 升级说明 / 已知限制 / 校验值）；无内部代号、无里程碑编号 |
| F-5 | ☐ 发布 GitHub Release | 主仓 `v<版本>` tag → Release：正文 = F-4；附件 = `zjnote-v<版本>-offline.zip` + `SHA256SUMS` | Release 页面可见 tag、正文、两个附件 |
| F-6 | ☐ 校验值入正文 | `sha256sum <输出目录>/zjnote-v<版本>-offline.zip` | release notes 的"校验值"段有 zip 的 sha256（与 `SHA256SUMS` 一致）+ 9 个子仓 tag 清单 |
| F-7 | ☐ 对外面去内部标记 | 通读 Release 正文 / README / CHANGELOG 新增段 | 无 `R48-P1-x` 类内部任务编号、无"本轮/待定"、无本机绝对路径 |

## 回滚（发布后发现致命问题时）

| 对象 | 回滚动作 | 注意事项 |
|---|---|---|
| 子仓 | `git revert` 到上一个 tag → 重新打同版本 tag 并强推该 tag | 依赖是精确版本，回滚单仓不连带其它仓；**已下载该版本的用户需要重装** |
| 离线包 | 直接换回上一版 zip（包内 `MANIFEST.md` + `VERSION` 自带 sha256 与版本） | 不重新构建；先 `build_offline.py --verify` 旧包确认它仍可用 |
| 主仓 | `git checkout <frozen-tag>` → 重跑 `python3 opensource/build_repos.py` 复原子仓生成物 | 生成物不参与运行；冻结文档 `docs/freeze/<tag>-freeze.md` 是回滚锚点 |
| GitHub Release | 改为草稿 / 删除 Release（tag 保留或一并撤销） | 删 tag 要在 Release 删除之后，否则页面 404 指向空 |

## 发布后核验（clone 验证，**新环境**跑，不在本机工作树里跑）

| # | 动作 | 命令 | 期望 |
|---|---|---|---|
| P-1 | ☐ 主仓 clone 可装 | `git clone https://github.com/CWave-007/zjnote /tmp/v && cd /tmp/v && python3 -m venv .venv && .venv/bin/pip install -e .` | 安装成功；`.venv/bin/zjnote version` = `v<版本>` |
| P-2 | ☐ 安装形态前端定位 | 在主仓 clone 里：`.venv/bin/python -m zjnote qa accept --subset release --only pkg` | `pkg` 门 pass（`share/zjnote/web/**` 随包可达） |
| P-3 | ☐ 9 个子仓 clone 可装 | 每仓：`git clone https://github.com/CWave-007/zjnote-labs-<name> && pip install .` → `python -m labs_<name> --selftest` → `pytest tests -q` | 9/9 装得上、自检过、契约测试绿 |
| P-4 | ☐ Release 附件可用 | 下载 zip → `sha256sum -c SHA256SUMS` → `python3 opensource/offline/build_offline.py --verify <zip>` | sha256 一致；`--verify` rc=0 |
| P-5 | ☐ README "快速开始"照抄能跑 | 严格照 README 命令逐条执行（不脑补补全） | 全部成功；失败即文档 bug，回 D 段 |
| P-6 | ☐ CI 全绿 | GitHub Actions：push job + tag/dispatch 的 release job | 全绿；skip 的门在日志里有 `::warning::` 点名（不是静默通过） |

---

**归档要求**：本检查单（打勾版）+ A-7/A-8 的 JSON + B-4 `verify-last.json` + C-2 日志 + C-4 报告 +
E 段 `summary.json` + F-6 sha256，打包进 `.work/r48/release-v<版本>/`。发布证据链缺失任一项，
本次发布记为"证据不全"（不算通过）。
