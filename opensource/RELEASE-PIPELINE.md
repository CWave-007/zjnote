# 发布流水线（子仓 + 离线包）

本文件回答一个问题：**主仓改完之后，怎么把 9 个子仓和一个离线包稳定地发出去，且不发错。**

流水线分四段，每段都有一个"不通过就不许往下走"的检查点。

---

## 0. 前置：版本与真源

- 版本只在 `zjnote/__init__.py` 的 `__version__` 里定义一次；`repos.yml` 的 `meta.version_source` 指向它。
- 子仓版本与主仓**同号**（`labs-core==<版本>` ↔ `zjnote <版本>`），依赖写成 `labs-core==<同号>`，
  这样"哪个子仓配哪个主仓"永远可推。
- 主仓冻结流程见 `scripts/repo_tool.py freeze|verify`（冻结产物见 `docs/freeze/` 下最新 tag 的清单）。

### 0.1 发布目标版本怎么定（一次发布只定一次）

| 场景 | 发布版本 | 动作 |
|---|---|---|
| README 写了开发线 `vX.Y.x`（当前口径） | `vX.Y.0` | 三处统一升号：`zjnote/__init__.py`、`pyproject.toml`、`CHANGELOG.md` 首条；README 版本块保持"以 `__version__` 为唯一真源 + 当前开发线" |
| 没有开发线标注 | 沿用 `__version__` | 只需 pyproject 与之同号 |

**取谁作准不靠人记**：`python3 opensource/publish_dryrun.py` 输出里的 `version.release_version`
就是按上表算出来的；`M-02/M-03` 会指出三处哪一处没跟上。

### 0.2 发布 dry-run（生成之前的第一道门）

```bash
python3 opensource/publish_dryrun.py                    # 人读摘要（约 40 s，含三项子进程门）
python3 opensource/publish_dryrun.py --skip-subprocess  # 只查主仓+9 子仓结构（约 3 s）
python3 opensource/publish_dryrun.py --json > /tmp/plan.json   # 机读：checks / repos / plan / blockers
```

- **只读**：不联网、不执行任何 git 写命令；`--execute` 永远拒绝（远端正向操作必须人工逐条执行）。
- 退出码：`0` 可发布 / `1` 有阻断 / `2` 脚本自身错误或拒绝执行。
- 产物：`.work/r48/evidence/p4-publish-dryrun.json` + 同名 `.md`。
- **阻断项清单以它为准**（`blockers[]`），每项都带"期望 / 实际 / 修复命令"。典型阻断：
  版本未统一（`M-02/M-03`）、冻结产物缺失（`M-06`）、工作树 dirty（`M-07`）、tag 未指向 HEAD（`M-08`）、
  无 remote（`M-09`）、子仓无 `.git`（`S-*-R`）、`source_dirty=true`（`S-*-G2`）、
  三项子进程门非 0（`G-1/G-2/G-3`）。
- 开发期用 `--allow-dirty` 把 dirty 降级为 WARN（子仓 `source_dirty` 同理），**发布时不许带**。

## 1. 生成（`build_repos.py`）

```bash
python3 opensource/build_repos.py            # 生成/覆盖 opensource/repos/*
python3 opensource/build_repos.py --check    # CI：与已提交内容逐文件 sha256 比对，漂移即 exit 1
```

**检查点 A（生成期三道门，任一 fail 即退出非 0）**

| 门 | 判定 | 失败含义 |
|---|---|---|
| 依赖声明门 | 仓内 import 到的其它 `labs-*` 与 `deps:` 完全一致 | 漏包（装完跑不起来）或虚报依赖（引入无用安装） |
| 上行引用门 | 未声明依赖的仓必须在 `allow_upward` 里写明理由 | 循环依赖或"偷偷依赖上层仓" |
| 遗留引用门 | AST 里不得有 `zjnote` 开头的 import / 动态导入字符串 | 子仓仍会去 import 主仓 → 独立部署必炸 |

只有 A 通过，才允许提交 `opensource/repos/**`。

## 2. 独立部署验收（`verify_repos.py`）

```bash
python3 opensource/verify_repos.py                    # 全部（拓扑序）
python3 opensource/verify_repos.py --only reading,rag # 只验受影响的
```

每个仓在**干净 venv** 里跑：离线安装 → 导入且 `zjnote` 不可见 → `--selftest` → `pytest tests`。
结果落 `opensource/audit/verify-last.json`（含耗时与 pytest 输出尾部）。

**检查点 B**：9 个仓全 ✓，且 `verify-last.json` 的 `ok` 全为 true。任何一个 ✗ → **停止发布**。

## 3. 子仓发 GitHub

每个子仓是一个独立仓库（建议命名 `zjnote-labs-<name>`，与包名 `labs_<name>` 对应）：

```bash
cd opensource/repos/labs-reading
git init -b main
git add -A && git commit -m "labs-reading <版本> (from zjnote <版本>)"
git remote add origin git@github.com:<org>/zjnote-labs-reading.git
git tag v<版本> && git push -u origin main --tags
```

发布前逐条确认（缺一不可）：

1. `LICENSE` 与 `NOTICE` 存在，第三方许可能对上（`NOTICE` 由生成器写）；
2. `README.md` 的"快速开始"能照抄跑通（示例里的 API 名以 `repos.yml: api` 为准，改代码就同步改它）；
3. `.generated.json` 里的 `source_commit` 等于要发布的主仓 commit；
4. `python -m labs_x --selftest` 与 `pytest tests -q` 在本机也绿（不能只看 CI）。

**顺序**：由 `.generated.json` 的**声明 deps** 算拓扑序（`publish_dryrun.py` 的「发布计划」段直接给出，
并在每仓前标 `tier N`）：

| tier | 仓 | 为什么在这一层 |
|---|---|---|
| 1 | `labs-core` | 零依赖（所有仓的底座） |
| 2 | `labs-llm` / `labs-taxonomy` / `labs-bibverify` | 只声明 `labs-core==<版本>` |
| 3 | `labs-reading` / `labs-survey` | reading 依赖 core+llm；survey 依赖 core+llm+taxonomy |
| 4 | `labs-rag` | 依赖 core+llm+reading（`labs-reading==<版本>` 必须先存在） |
| 5 | `labs-ingest` / `labs-recommend` | ingest 依赖 8 个仓（含 survey）；recommend 依赖 core+llm+rag+taxonomy |

两条容易踩的坑：

1. **`labs-ingest` 必须排在 `labs-survey` 之后**——"survey 和 ingest 一起发"是错的：ingest 的
   `pyproject.toml` 里有 `labs-survey==<版本>`，survey 没先上就会装出 404。
2. **reading ↔ rag 是"声明上单向、运行期可选上行"**：`labs-reading` 只声明 `core+llm`，但两处
   `zjnote.reading.*→zjnote.rag.index` 是 `try/except` 包裹的 allow_upward（页面自愈重排要读
   `LAYOUT_VERSION`）。所以 reading 可以先发，`labs-rag` 后发；缺 rag 时 reading 回落 `lv=1`
   （`publish_dryrun.py` 的 `S-*-U` 会把这个差异报成 WARN，不是阻断）。

`--print-matrix` 生成的 `audit/dependency-matrix.md` 是这套顺序的**唯一权威**（手写顺序不作准）。

## 4. 离线包（`offline/build_offline.py`）

```bash
# 重建（需网络：pip download Windows 轮子 + 嵌入式 Python）
python3 opensource/offline/build_offline.py --version-tag v<版本> --out <输出目录>
# 只读校验（发布前必跑；13 s 左右）
python3 opensource/offline/build_offline.py --verify <输出目录>/zjnote-v<版本>-offline.zip
# 本机等价流程（不写 /mnt/e、不重建大包，自测构建器用）
python3 opensource/offline/build_offline.py --no-zip --skip-download --version-tag v<版本> --out /tmp/r48-offline-dir
```

**参数语义（`--skip-download` 曾是静默失效项，R48-P5 已修）**：

| 参数 | 语义 |
|---|---|
| `--version-tag v<版本>` | 包目录名与 `VERSION` 的版本来源（**不是 `--version`**；`docs/2026-12-02-开源预部署…md` §3.3 曾把该参数写成 `--version`，已勘误） |
| `--out <目录>` | 产物输出目录（**不是 `--output`**）；zip 落 `<目录>/zjnote-v<版本>-offline.zip` |
| `--skip-download` | **真不联网**：只用 `.cache/` 里已有的轮子/嵌入式 Python/VC++ 运行库；缓存缺件直接给可执行修复提示（旧实现只解析参数、仍会联网——已修） |
| `--force-download` | 忽略缓存强制重新下载（换依赖/换 Python 小版本时用） |
| `--no-zip` | 只留包目录、不打 zip（自测/接线用） |

> 其它参数（`--wheels-from` / `--platform` / `--python` / `--with-seeds`）已不是当前 CLI 的入参，
> 现存文档里若出现属旧版本残留——以 `python3 opensource/offline/build_offline.py --help` 为准。

**检查点 C（只读校验，构建器自动跑，也可单独跑）**

1. 必备文件齐全（`runtime/python.exe`、`wheels/*.whl`、`zjnote/`、`web/`、`library/`、启动器、
   `scripts/probe-full.py`、自检脚本）；
2. 打包白名单 + 卫生两向检查（`payload_violation` / `hygiene_violations` / `non_whitelisted_payload`）：
   `zjnote/`、`web/` 下只允许白名单扩展名，`.bak/.orig/.tmp/~/.pyc/.sqlite/.db/.pem/.env/secrets.json`
   出现即 FAIL（J-06 根因：旧包曾混进 `zjnote/data/taxonomy.yaml.bak-p2b`）；
3. 轮子是 `win_amd64` 或 `any`，数量 ≥ 20（防止"只下了 pure-python 轮子"）；
4. 版本三方一致：`VERSION` == 主仓 `__version__` == 包内 `zjnote/__init__.py`，且 README 版本块不滞后
   （开发线 `vX.Y.x` 只记 WARN，不阻断）；
5. 种子库 `library/zjnote.json` 的 providers/routes 为空；`secret_hits` 在 `library/**` 与配置件里 0 命中；
6. `MANIFEST.md` 里每个文件的 sha256 与实物一致（防打包中断/损坏）；
7. 代码里出现的第三方 import 都能在 `wheels/` 覆盖（静态扫描 `zjnote/**.py` 的顶层模块名）。

**检查点 D（真机）**：把 zip 拷到一台**没装 Python、没装 WSL**的 Windows，解压 →

```bat
run.bat                                                              :: 首次约 1-3 分钟准备环境，然后自动开浏览器
scripts\win-verify.bat                                               :: 全链路自检，生成 data\diag-offline-*.txt
runtime\python.exe -X utf8 scripts\probe-full.py                     :: 全功能探针·无 Key 段（LLM 段会 SKIP）
runtime\python.exe -X utf8 scripts\probe-full.py --with-llm          :: 加真 LLM 段（联网、花钱）
runtime\python.exe -X utf8 scripts\probe-full.py --with-llm --strict :: **发布门**：SKIP 也算失败
runtime\python.exe -X utf8 scripts\probe-full.py --check-report data\diag-offline-<ts>.json  :: 只校验报告 schema
```

`win-verify` 覆盖：运行时/代码/前端、12 个关键 import（含 cv2/onnxruntime/rapidocr）、
`zjnote version`、建索引、索引统计、种子 PDF、版面解析、内置 OCR。**全 PASS 才算离线包可用**。

`probe-full`（37 项 / 10 组，退出码 `0` 通过 / `1` 有 FAIL 或 strict 下有 SKIP / `2` 参数或 schema 错）：

- 组：`env`(3) / `deps`(12) / `core`(3) / `index`(2) / `rag`(1) / `read`(2) / `ocr`(2) / `http`(3) /
  `degrade`(4) / `llm`(5)；
- **发布门 = `--with-llm --strict` 必须 37/37 PASS、0 SKIP**：无 Key 段验"AI 不可用时明确报错而不是崩"，
  真 LLM 段验翻译/图内文字/ask/笔记/综述大纲五条真实链路（`--with-llm` 时会另起一个剥掉密钥的隔离服务，
  绝不写用户真库）；
- 报告 `data/diag-offline-<ts>.json`（schema `zjnote-offline-probe/1`）是发布证据，必须归档。

## 5. 版本升级时的最小动作

| 主仓改了什么 | 必须重跑 |
|---|---|
| `zjnote/` 任意模块 | `build_repos.py` → `verify_repos.py` → 发布对应子仓 |
| `web/` 或 `api/` | 无子仓变化，但**离线包必须重建**（代码随包） |
| `repos.yml`（新增/移除模块、依赖） | `build_repos.py --print-matrix`（刷新矩阵）→ `verify_repos.py` |
| `requirements.txt` 新增第三方 | 同步 `offline/requirements-offline.txt` → 重建离线包（否则离线包缺依赖） |
| 新增随包数据文件 | 在 `repos.yml` 的 `data:` 里登记（否则子仓装完缺数据） |

## 6. 回滚

- **子仓**：`git revert` 到上一个 tag 并重发该 tag；因为依赖是精确版本，回滚单个仓不会连带别人。
- **离线包**：重新 `--verify` 上一版 zip（sha256 清单与 `VERSION` 都在包内），直接换回旧 zip。
- **主仓**：`git checkout <frozen-tag>`；生成物不参与运行，回滚主仓后重跑 `build_repos.py` 即可复原子仓。

## 6.5 门禁怎么跑（真实跑门禁的踩坑记录）

```bash
cd <仓库根>
PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote serve --port 8788   # 门禁要打 HTTP
PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote qa tasks            # 结构门全量
PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote qa tails            # UI 死链
PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote qa para
```

两个坑（都实测踩过）：① **漏 `PYTHONPATH=.pylibs`** → 缺 `pdfplumber`，W65 直接假红（题注页 0）；
② **服务没在跑** → 一批 HTTP 检查报 `Connection refused`。另外门禁会读写真实库，**别与指纹/全量快照同时跑**
（9p 上 I/O 抢不过来，`qa tasks` 会拖到 20 分钟以上）。

## 6.6 八条硬门：清单 / 命令 / 判据 / 在四段里的位置

> 这八条门分别覆盖：静默失败（G-NOSILENT）、数据面尾巴（G-TAIL）、发布面（G-PUBLISH / G-CONSIST）、
> 可复现（G-REPRO）、真库隔离（G-ISOLATE）、行为等价（G-GOLDEN）、性能（G-PERF）、打包（G-PKG）。
> 接线：`zjnote qa accept`（`--only` 可单门复跑）+ `.github/workflows/ci.yml`。

### A. 清单与判据（跑什么、红在哪）

| # | 门 | 命令 | 判据（红 = 什么） | 需要真库 | 退出码 |
|---|---|---|---|---|---|
| 1 | **G-NOSILENT** 静默失败不许新增 | `python3 scripts/r48_silent_audit.py` | AST 扫出的静默 `except` 在**白名单外新增**即红；`MUST_FIX` 未修永远红（白名单洗不白）；`--strict` = 存量清零目标态 | 否 | 0/1/2 |
| 2 | **G-TAIL** 尾巴绝对计数 | `python3 scripts/r48_tails_audit.py --no-deep`（深扫去掉 `--no-deep`，`--full` 全量） | 五项尾巴（缺作者 / lv 旧页 / 图卡侧车 / 未译页 / 术语缺页）计数 > 0 即红；允许清单默认**空** | **是** | 0/1/2 |
| 3 | **G-PUBLISH** 发布面审计 | `python3 scripts/r48_release_audit.py --json --no-write` | 64 项里任一 `must_fix` FAIL 即红（版本一致 / 证据新鲜度 / 生成物可追溯 / 发布面杂物 / 文档旧事实 / GitHub 就绪 / 数据防火墙 / 契约一致） | 否 | 0/1/2 |
| 4 | **G-CONSIST** 版本/证据一致性 | 同上（`r48_release_audit.py` 的版本一致 + 证据新鲜度两组） | 版本号在 `__version__` / `pyproject` / 子仓 / 文档之间漂移即红 | 否 | 0/1/2 |
| 5 | **G-REPRO** 可复现 | `python3 scripts/r48_reproduce.py --quick`（无 `--quick` 再加 pytest） | 快照**双跑** digest 不一致、九类与 golden 不一致、127 页行为指纹漂移、环境稳定面变化 → 红；显式 `--skip-*` 记 `incomplete`（exit 2，**不可判定 ≠ 通过**） | **是** | 0/1/2 |
| 6 | **G-ISOLATE** 真库隔离 | `python3 scripts/r48_isolate_probe.py --snapshot/--diff`；**`qa accept` 的 pytest 门已内嵌**（门前后自动比对） | 门执行期间真库指纹（papers/ + data/ + sqlite + `zjnote.json`/`secrets.json` **字节**）有任何变化 → 红；白名单：`data/index.sqlite-wal/-shm`、`data/logs/**`、`data/audit/**`、`.pytest_cache/**`、`**/__pycache__/**` | **是**（缺则显式 skip） | 0/1 |
| 7 | **G-GOLDEN** 快照等价 | `pytest tests/test_round47_equivalence.py -q -o addopts=""` | 九类快照与 golden 基线不等 → 红（快照器/数据面回归） | **是**（需库与快照数据集） | pytest |
| 8 | **G-PERF** 性能不退化 | `python3 scripts/r48_perf_baseline.py --aa --compare-baseline .work/r48/perf/r48-baseline.json` | A/A 噪声带外 `REGRESS` → 红（exit 4）；无正式基线 → `qa accept` 显式 skip（不写通过证据） | **是** + **需服务在跑** | 0/3/4 |
| 附 | **G-PKG** 打包安装冒烟 | `python3 -m zjnote qa accept --subset release --only pkg` | wheel 内必须命中 `zjnote/data/taxonomy.yaml` + `share/zjnote/web/**`（≥20 个前端资产），`--target` 安装后隔离 PYTHONPATH 下 `web_dir()` 必须命中安装形态 | 否 | 0/1 |

### B. 一条命令怎么跑（`zjnote qa accept` 接线）

```bash
# 轻门（秒~半分钟级）：默认 demo/full 子集已含，也可单门复跑
python3 -m zjnote qa accept --only silent,publish,tails --force
python3 -m zjnote qa accept --only publish --force        # 发布前单跑发布面审计

# 重门（只在 release 子集；不进 full/demo，避免日常验收太慢）
python3 -m zjnote qa accept --subset release --only pkg --force      # 打包安装冒烟（~35 s）
python3 -m zjnote qa accept --subset release --only perf             # 性能门（需服务 + 正式基线）
python3 -m zjnote qa accept --subset release --only repro            # 可复现门（8 分钟级、不可与快照并发）
python3 -m zjnote qa accept --subset release                         # 发布前全量（full + repro/perf/pkg）

# 原始脚本入口（排查用；判据与上表一致）
python3 scripts/r48_silent_audit.py --json -
python3 scripts/r48_tails_audit.py --no-deep --json -
python3 scripts/r48_release_audit.py --json --no-write
python3 scripts/r48_isolate_probe.py --snapshot /tmp/b.json && python3 scripts/r48_isolate_probe.py --diff /tmp/b.json /tmp/a.json
python3 scripts/r48_reproduce.py --quick
python3 scripts/r48_perf_baseline.py --aa --compare-baseline .work/r48/perf/r48-baseline.json
```

产物：`data/qa/accept/<version>/<门名>.json`（含 `rc/seconds/isolation/checks`）+ `summary.json`
（逐门 `state=pass|fail|skip|missing`、`failures`、`skipped`）。

**门名变更**：原 `qa accept` 的 `tails` 门（`zjnote qa tails`）改名 **`qa_tails`**，
把 `tails` 让给脚本级硬门 G-TAIL——两者同名会互相覆盖 `tails.json`，且 `--only tails` 会有歧义。

### C. 放在发布四段的哪一步（必跑清单 + 命令）

| 发布段 | 必跑门 | 命令（照抄可跑） | 为什么在这一步 |
|---|---|---|---|
| **A 生成前**（`build_repos.py` 之前） | **G-NOSILENT**、**G-CONSIST**、**G-PUBLISH** | `python3 scripts/r48_silent_audit.py --json -`<br>`python3 -m zjnote qa accept --only silent,publish --force`<br>`python3 opensource/publish_dryrun.py`（版本/冻结/tag/remote 一处判定） | 新增静默失败 / 版本漂移 / 发布面杂物必须在"生成 9 个子仓之前"挡住，否则生成物自带缺陷 |
| **B 独立部署验收前**（`verify_repos.py` 之前） | **G-ISOLATE**（pytest 门内嵌）、**G-GOLDEN**、**G-PKG** | `python3 scripts/r48_isolate_probe.py --snapshot /tmp/b.json` → 跑 `pytest tests/test_round47_equivalence.py -q -o addopts=""` 与 `python3 -m zjnote qa accept --subset release --only pkg --force` → `python3 scripts/r48_isolate_probe.py --diff /tmp/b.json /tmp/a.json` | 先证明"验收动作本身不污染真库 + 行为等价 + 包能装能定位前端"，再让 verify_repos 在干净 venv 里跑 |
| **C 离线包校验** | **G-PKG**（wheel 资产同源）、**G-PUBLISH** 的缺失文件组 | `python3 -m zjnote qa accept --subset release --only pkg --force`<br>`python3 opensource/offline/build_offline.py --verify <zip>` | 校验点 C 管 zip 结构（白名单/卫生/版本/轮子/MANIFEST），G-PKG 管 `pip install` 形态（data-files / `web_dir()`），两者互补 |
| **D 真机** | **G-TAIL**、**G-PERF**、**G-REPRO**；离线包探针 `probe-full --strict` | `python3 scripts/r48_tails_audit.py --no-deep --json -`<br>先起服务 → `python3 scripts/r48_perf_baseline.py --aa --compare-baseline .work/r48/perf/r48-baseline.json`<br>`python3 scripts/r48_reproduce.py --quick`<br>Windows 包内：`runtime\python.exe -X utf8 scripts\probe-full.py --with-llm --strict` | 尾巴（数据面残留）、性能退化、隔日可复现、离线包全功能都只能在真库 + 真机量测；G-REPRO 需无并发写窗口 |

> 三档子集记法：`demo`（不含 gold）/ `full`（13 门，含 `silent`+`publish`+`tails`）/ `release`（full + `repro`+`perf`+`pkg`）。
> 发布最少要跑 `--subset release` 一次（`data/qa/accept/<version>/summary.json` 是证据），
> 真机段另跑 `probe-full --with-llm --strict`（37 项 0 SKIP）。

### D. skip 纪律（不许假绿）

- **skip 不是 pass**：`qa accept` 把跳过的门记为 `state=skip` + `skip_reason`，写进 `summary.skipped`，
  日志打印 `[accept] <门>: SKIP（理由）`；skip 不产生通过证据，也不判红（例如无 perf 基线）。
- **缺真库**（CI/公开仓）：G-ISOLATE/G-TAIL/G-REPRO 由 CI 的独立 skip 步骤用 `::warning::` **点名**，
  并给出本机补跑命令；`pytest` 门内嵌的 G-ISOLATE 在缺真库时同样打印 `G-ISOLATE SKIPPED — 缺真库…`。
- **不许用 `continue-on-error` 掩盖红门**：G-PUBLISH/G-CONSIST 只在 tag/dispatch 的 release job 跑
  （普通 push 上它们在途改动未收口会红，这是真信号），本地预检用 `--only publish`。
- CI 里 `.work/r48/{silent-baseline,silent-allowlist,tail-allowlist}.json` 属工作区产物、
  **不入库**，所以 G-NOSILENT/G-TAIL 的 CI 步骤以"输入是否存在"为条件并显式 skip 点名；
  若要求 CI 强制执行，需把这三份基线迁到入库路径（连同脚本默认值一起改）。

### E. 成本与并发约束

| 门 | 本机实测 | 约束 |
|---|---|---|
| G-NOSILENT | ~2–4 s | 纯 AST，无 I/O 风险 |
| G-PUBLISH | ~19 s（9p） | 只读；发布面在途改动越多越慢不了 |
| G-TAIL(便宜) | ~23 s（空闲）/ 2m43s（与快照并发时） | 需真库；**别与快照双跑同时跑** |
| G-PKG | ~33 s | 构建 wheel 有磁盘写（临时目录，结束即删） |
| G-ISOLATE | 指纹 ~≤60 s ×2 | 需真库；并发写库的其它代理会让它"合理变红"（单写者窗口跑） |
| G-PERF | 分钟级 | 需服务；A/A 只读探针 |
| G-REPRO | ~7–8 min | 需真库 + 无并发写 + 独占快照沙箱 `/tmp/zjnote-r47` |

## 7. 常见故障与处置

| 现象 | 根因 | 处置 |
|---|---|---|
| `build_repos.py --check` 报不一致 | 有人手改了 `repos/*`，或主仓改了没重新生成 | 手改一律丢弃：重跑生成器；在 CI 里把 `--check` 作为必需检查 |
| 依赖声明门报"虚报依赖" | `repos.yml` 的 `deps` 写了但代码已不用 | 删掉该依赖（避免用户多装一个包） |
| 上行引用门报错 | 新代码跨层 import | 优先改回分层；确实需要可选项时在 `allow_upward` 写明理由并保证 `try/except` 包裹 |
| 离线包 `win-verify` 里 import 失败 | `requirements-offline.txt` 漏了包 | 补进清单 → `--force-download` 重建；同时补进上表"改了什么"一栏 |
| 离线包启动后浏览器 404 | `web/` 没打进去（`WEB_DIR` 解析到包根） | 确认 zip 里有 `web/index.html`；校验点 C 会挡住 |
| 首次运行卡在 pip | 杀毒软件/OneDrive 同步锁文件 | 解压到本地盘非同步目录；杀软白名单 `runtime\python.exe` |
| `publish_dryrun.py` 报 `S-*-G2 source_dirty=true` | 子仓是在 dirty 树上生成的（生成元数据如实记录） | 先 `git add -A && git commit`，再重跑 `build_repos.py`；开发期 `--allow-dirty` 只看其余项 |
| `publish_dryrun.py` 报 `S-*-R`（子仓无 `.git`） | 子仓从未 init（本轮常态） | 按 dry-run「发布计划」逐仓 `git init -b main` → commit → tag → remote → push（只看打印，**不自动执行**） |
| `publish_dryrun.py` 报 `M-06`（冻结产物缺失） | 发布版本升了号但没冻结 | 在发布 commit 上 `python3 scripts/repo_tool.py freeze --tag v<版本>`，并把 `docs/freeze/<tag>-*` 提交入库 |
| `qa release` 报 `secrets` 命中 | 测试夹具里的 `sk-` + 20 位以上字母数字（如反例字符串）被当明文密钥 | 改夹具：拆字符串（`"sk-" "abc…"`）或换成不含该前缀的假值；**不要**为了绿而放宽 `RE_SECRET` |
| `publish_dryrun.py` 报 `G-3`（`--check` 不一致） | 并发任务改了主仓 / `repos/*` 被手改 | 收敛后重跑生成器；`--check` 在 CI 里是必需检查 |
| 文档里 `--version` / `--output` 报"unrecognized arguments" | 旧版参数名残留（`docs/2026-12-02-开源预部署…md` §3.3 曾误写） | 用 `--version-tag` / `--out`；以 `--help` 为准 |
