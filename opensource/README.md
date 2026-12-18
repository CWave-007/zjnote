# opensource/ — 开源部署（脉络、判据与产物）

这个目录只装"**怎么把 zjnote 开源出去**"，不装业务代码。业务代码的唯一真源仍是主仓 `zjnote/`。

- 想直接发布 → 看 §4「发布流程」
- 想知道凭什么说"能独立部署" → 看 §3「三道门」
- 想知道某个子仓能干什么 → 看 `contracts/<名字>.md`
- 想看每个子仓的独立核算结论与残余风险 → 看 `audit/`

---

## 1. 一张图：从主仓到一个 zip + 九个可复用子仓

```
                       主仓 zjnote（唯一真源，版本见 zjnote/__init__.py）
                       ├── zjnote/        （应用 + 库）
                       ├── web/           （前端，无构建步骤）
                       └── opensource/    （本目录）
                                │
        ┌───────────────────────┴────────────────────────────┐
        │ ① 派生：opensource/build_repos.py                  │ ② 组装：opensource/offline/build_offline.py
        │    读 repos.yml → 复制模块 → 改写成 labs_* 绝对导入 │    嵌入式 Python + 离线轮子 + 种子库 + 启动器
        ▼                                                     ▼
   opensource/repos/labs-*/（9 个）                       zjnote-v<版本>-offline.zip
   （9 个可 pip install 的独立仓）                        （Windows 解压即用，无 Python / 无 WSL）
```

**依赖 DAG**（左边只依赖右边；箭头 = "依赖"）：

```
labs-bibverify ──► labs-reading ──► labs-llm ──► labs-core
     ▲                  ▲
labs-ingest ──► labs-survey ──► labs-taxonomy ──► labs-core
     │               │                 │              ▲
     │               └──► labs-rag ────┼──► labs-reading ──► labs-llm ─┘
     └──────────────────────────────────┘
labs-recommend ──► labs-rag / labs-taxonomy / labs-llm / labs-core
```

机器可读版本：`audit/dependency-matrix.md`（由生成器输出，**不是手写**）。

## 2. 目录

| 路径 | 作用 | 谁维护 |
|---|---|---|
| `repos.yml` | **清单（单一真源）**：每个子仓收哪些模块、声明哪些依赖、允许哪些上行引用、有哪些随包数据与补丁 | 手写 |
| `build_repos.py` | 生成器 + 校验器（`--check` 在 CI 里挡漂移）；含依赖声明门/上行引用门/遗留引用门 | 手写 |
| `repos/labs-*/`（9 个） | **生成物**（勿手改）：`src/labs_*/`、`pyproject.toml`、`README`、`LICENSE`/`NOTICE`、`tests/`、`.generated.json` | 生成 |
| `contracts/<名字>.md` | 每个子仓的**契约**：能力、输入输出、开关、错误码、独立使用边界、已知退化 | 手写 |
| `contracts/<名字>.test.py` | 每个子仓的**契约测试**（生成时逐字复制进仓 `tests/test_contract.py`） | 手写 |
| `contracts/_fixtures.py` | 契约测试共用 fixture：合成 PDF、临时库根、已抽好的页面行数据 | 手写 |
| `verify_repos.py` | **独立部署验收**：干净 venv + 离线安装 + 自检 + 契约测试 + 独立性门 | 手写 |
| `offline/build_offline.py` | 离线包组装器（`--verify` 只读校验） | 手写 |
| `offline/requirements-offline.txt` | 离线运行时依赖（含 OCR + PyMuPDF；L1-B 组合分发 AGPL-3.0-or-later） | 手写 |
| `audit/` | 独立核算报告：依赖矩阵、每仓一页结论、`verify-last.json` 机读结果、既有缺陷登记 | 生成 + 手写 |

## 3. 三道门：凭什么说"能独立部署"

**门 1 · 生成期静态门**（`build_repos.py`，每次生成都跑，任一不过即 fail）

1. *依赖声明门*：仓内实际 import 到的其它 `labs-*` 仓，必须与 `deps:` **完全一致**（多写=虚报，少写=漏包）。
2. *上行引用门*：引用了未声明依赖的仓，必须在 `allow_upward:` 里写明理由（目前只有 2 处，都是 `try/except` 包住的可选增强）。
3. *遗留引用门*：不得出现任何 `zjnote` 开头的 import 目标、`__import__("zjnote.x")` 字符串或动态导入残留（AST 判定，不看文档示例）。

**门 2 · 独立环境验收**（`verify_repos.py`，拓扑序装进干净 venv）

1. `pip install --no-index --no-deps --no-build-isolation .` 成功（证明离线可装、元数据完整）；
2. 干净解释器里 `import labs_x` 成功且 **`zjnote` 不可见**（证明不靠主仓活着）；
3. `python -m labs_x --selftest` 返回 0；
4. `pytest tests -q` 全绿（用合成 PDF fixture，绝不读你的 `papers/`）。

**门 3 · 主仓零改动证明**

- 生成器**只读**主仓（代码里没有任何写 `zjnote/` 的路径）；
- 主仓 `pytest`（460 项）与四道门禁、行为指纹（128 页的块/统计/译文哈希）在本轮验收里必须与基线**逐字相同**（见 `audit/acceptance.md`）。

## 4. 发布流程

```bash
# ① 改主仓（唯一真源）→ ② 重新生成子仓 → ③ 校验没漂移 → ④ 各自 git init 推 GitHub
python3 opensource/build_repos.py                 # 生成 opensource/repos/labs-*
python3 opensource/build_repos.py --check         # 漂移检查（CI 必跑）
python3 opensource/verify_repos.py               # 9 个仓的独立部署验收（干净 venv）
python3 opensource/build_repos.py --print-matrix  # 刷新 audit/dependency-matrix.md

# ⑤ 离线包（需要网络下载 Windows 轮子；产物输出到你指定的目录）
python3 opensource/offline/build_offline.py --version-tag v<版本> --out <输出目录>
python3 opensource/offline/build_offline.py --verify <输出目录>/zjnote-v<版本>-offline.zip
```

发布单个子仓：

```bash
cd opensource/repos/labs-reading
python3 -m build            # 或直接 git init 推仓库，让用户 pip install git+https://...
```

## 5. 决策记录（为什么是现在这个样子）

1. **主仓不改 import，子仓是派生快照**（而不是"把代码搬出去 + 主仓留 shim"）。
   理由：用户本轮硬约束是"除启动外不许动已有代码"。物理搬迁要改数千行 import，风险与收益不成比例；
   派生快照把风险关在生成物里，主仓行为零变化，且**单一真源**（改主仓 → 重跑生成器）天然防漂移。
   代价：代码在子仓里有一份副本，靠 `.generated.json`（源 commit + 逐文件 sha256）与 `--check` 兜住。
2. **10 个子仓落成 9 个**（`core / llm / taxonomy / reading / rag / survey / ingest / recommend / bibverify`）。
   理由：划分依据是实测**强连通块**而不是"看起来该拆"——
   `reading` 的 9 个模块（layout/figures/figbind/figfind/figtruth/tables/cropfit/translate/docterms）互相 import，
   计划里的 `pdf-layout` 与 `figures` 无法在不改代码的前提下分成两个可安装包；
   `bibverify` 与 `import_` 互相依赖（arxviv 解析），也无法单独成仓。
   证据见 `audit/dependency-matrix.md` 与 §6 的"拆不动"清单。
3. **`app`（api + web + qa）不做第 10 个生成仓**：它**就是主仓本身**。给 app 生成一份"只依赖 labs_*"的副本，
   等于把 app 的全部 import 重写一遍（数千处），风险最大、收益最小。主仓开源即 app 开源。
4. **门禁（`qa/*`）不开源**（用户决定）。因此 `labs-rag` 里对 `zjnote.qa.resource` 的引用改为**内置副本**
   `labs_rag/_compat/resource.py`（逐字节复制、仅换位置，sha256 记在 `.generated.json`）。
5. **新增第 9 个仓 `labs-bibverify`**：把 `parse_arxiv_api/parse_arxiv_abs_html`
   抽到 `zjnote/ingest/arxivmeta.py`，打断 `bibverify ↔ import_` 双向依赖 —— 元数据核验层
   从此能单独安装（`.BIBVERIFY` 的契约测试里有一条 AST 断言：它不许再 import `labs_ingest`）。
6. **许可证**：默认 MIT（`repos.yml: meta.license`），一处可改。`NOTICE` 列第三方依赖；
   v1.54.0（沿用 L1-B）：`PyMuPDF(fitz)` 是 AGPL-3.0-or-later，**随阅读器/离线包分发**；`labs-reading` 与组合分发按 AGPL，其他独立模块可保持 MIT。

## 6. 拆不动的边界（实测，不是猜测）

| 想拆的 | 为什么拆不动 | 结论 |
|---|---|---|
| `pdf-layout` ↔ `figures` | `layout.py` 与 `figures.py`/`figbind.py`/`figtruth.py` 互相顶层 import（`layout` 要用图卡绑定，`figures` 要用版面块），构成强连通块 | 合成 `labs-reading` |
| `translate` 独立 | `translate.py` ↔ `docterms.py` 互相 import；`translate` 又依赖 `layout` | 并入 `labs-reading` |
| `bibverify` 独立 | `bibverify.py` ↔ `import_.py` 互相 import（arXiv 元数据解析） | 并入 `labs-ingest` |
| `survey` ↔ `ingest.classify/collect` | `classify → survey.slices`、`slices → classify/taxonomy`、`collect → survey.*`，构成强连通块 | 合成 `labs-survey` |
| 主仓 `zjnote.*` 全部改 `labs_*` | 数千处 import + 循环依赖需注入式改造；与本轮"零改动"约束冲突 | 本轮不做（作为下一轮独立重构） |

## 7. 已知风险与退化（独立使用时）

- **`labs-reading` 单独用**：页面"自愈重排"与 `LAYOUT_VERSION` 联动需要 `labs-rag`；没装时回落 `lv=1`、跳过自愈（`try/except` 已在主仓代码里），版面抽取本身不受影响。
- **`labs-taxonomy`**：`PyYAML` 是**可选依赖**（`optional-dependencies`）——没有 yaml 时走内置解析，与 `yaml.safe_load` 在真实分类树上逐字段相等，并有一条"两种解析结果逐字相同"的契约测试（见 `audit/findings.md` 的 F-01 处置）。
- **`labs-core`**：独立安装后库根默认回落到**当前工作目录**（`ZJNOTE_HOME` 可覆盖）；不设 `ZJNOTE_HOME` 时 `secrets.json` 解析也跟着 cwd（F-05）。
- **OCR**：`labs-reading` 的 `ocr` extra 才带 `rapidocr-onnxruntime`；不装时图内文字退回词层/像素估算（离线包内置了 OCR）。
- **`fitz`**：AGPL-3.0-or-later；`labs-reading` 作为核心依赖随仓/随包分发（L1-B）；`pdfsrc` 仍是集中接触点；源提供/许可见 `LICENSE-AGPL-3.0-or-later.txt` / `SOURCE-OFFER.md`。

## 8. 产物清单

| 产物 | 位置 | 说明 |
|---|---|---|
| 9 个独立子仓 | `opensource/repos/labs-*` | 可 `pip install`，含测试/文档/许可证 |
| 依赖矩阵 | `opensource/audit/dependency-matrix.md` | 生成物 |
| 独立性验收结果 | `opensource/audit/verify-last.json` | 机读（含每仓耗时与 pytest 输出） |
| 每仓核算页 | `opensource/audit/<repo>.md` | 结论 + 证据 + 残余风险 |
| 既有缺陷登记 | `opensource/audit/findings.md` | 拆分过程中发现的**主仓既有缺陷**（本轮不改） |
| Windows 离线包 | `zjnote-v<版本>-offline.zip`（输出到构建时指定的目录） | 解压即用；`MANIFEST.md` 逐文件 sha256 |
