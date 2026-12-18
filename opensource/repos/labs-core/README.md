# labs-core — 核心存储与配置（SQLite 真源层 + 配置解析 + 引用格式化）

> zjnote 的地基：`papers/` 下的 PDF、`meta.json`、`note.md` 是唯一真源，SQLite 只是可重建索引；
> 路径/配置解析、引用渲染、原子写与只读隔离都在这一层收口，其余 `labs-*` 子仓建立在它之上。

- **版本**：`1.54.0`（与主仓 zjnote 同号）｜**包名**：`labs_core`（10 个模块 + 22 个 SQL 迁移）
- **运行时依赖**：无（仅标准库）；可选 `keyring>=24`｜**Python**：≥3.11｜**许可**：MIT

## 1. 定位：在 zjnote 里的位置

| 关系 | 说明 |
|---|---|
| 主仓来源 | `zjnote/core/`、`zjnote/config.py`、`zjnote/settings_store.py`（`core/meminfo.py` 不随本仓发布） |
| 分层位置 | L0 地基（配置与存储）；主仓架构见 `docs/user/architecture.html`、`docs/user/features.md` |
| 谁依赖它 | 其余 8 个 `labs-*` 子仓全部直接或间接依赖 |
| 独立安装能做什么 | 建/迁移库根与索引库；读写真源文件；解析配置与任务路由；渲染引用；只读聚合缓存；只读指纹采样 |
| 独立安装不做什么 | PDF 版面/翻译、检索、LLM 调用、导入流水线、HTTP/前端/质量门（其他子仓或主仓） |

核心契约是**文件即真源**：`papers/<domain>/<paper_id>/{paper.pdf,meta.json,note.md,ref.bib}` 是可备份数据，
`data/index.sqlite` 可删掉重建（依据：`store.py` docstring、`migrations/0001_init.sql` 头部）。

## 2. 开源参考与依据

### 2.1 SQLite 真源层、迁移与 FTS

- **参考/依赖**：标准库 `sqlite3`；检索用 SQLite **FTS5** 的外部内容表
  `chunks_fts(content='chunks', content_rowid='rowid', tokenize='trigram')`，由触发器增量同步
  （`migrations/0001_init.sql`、`0002_fts_triggers.sql`）。选 `trigram` 是为让中文子串与英文片段都能命中。
- **真源/派生模型**：`REBUILDABLE_TABLES = ("chunks_fts","chunks","page_layout","documents")`
  可整体重建；`drop_rebuildable()` 只清这四张表且不动 `schema_migrations`；不可重建的用户数据
  （笔记、综述版本）同时落文件（`store.py`）。
- **迁移**：`migrations/NNNN_*.sql` 按数字顺序执行，`schema_migrations` 去重，二次 `migrate()` 返回 `[]`。
  SQLite 没有 `ADD COLUMN IF NOT EXISTS`，故用 `REQUIRED_COLUMNS` + `_ensure_columns()` 每次启动幂等补列，
  作为"列存在"不变量的第二道保险（防 `drop_rebuildable()` 后迁移不重跑）。
- **连接**：WAL（每进程确认一次）、`synchronous=NORMAL`、`foreign_keys=ON`；`readonly=True` 走
  `file:<db>?mode=ro`；busy timeout 默认 30 s；目录被删时重建后重试一次（`store.connect`）。
- **FTS 一致性**：`chunks_fts` 是 external-content 表，`COUNT(chunks_fts)` 恒等于 `COUNT(chunks)`，
  索引被清空也看不出来；`integrity-check` 对失同步也不报错。因此 `fts_consistency()`/`fts_repair()`
  逐 rowid 比对 `chunks` 与 `chunks_fts_docsize` 判定 `missing`，修复用 FTS5 官方 `'rebuild'` 命令；
  幽灵行按算术口径报告、不参与 `ok`（依据：`store.py` 注释与主仓 `tests/test_round50_fts_integrity.py`）。
- **为什么**：库是本地单用户、可能位于 9p/NTFS 挂载；把"可删可重建"写进 schema 后，备份只需拷目录，
  索引坏了整库重建；迁移只向前，不提供 down migration。

### 2.2 配置解析（无外部配置标准，自研 JSON 配置）

本仓不依赖外部配置标准/框架，采用"数据即配置"的 JSON 模型：

- 库根：显式 `root` > `ZJNOTE_HOME` > 当前工作目录（独立安装兜底）；数据目录：`ZJNOTE_DATA_DIR` >
  `zjnote.json:data_dir` > `<库根>/data`；`load_settings(root=..., ignore_env=True)` 可忽略 `ZJNOTE_DATA_DIR`。
- 配置块 `providers/routes/budget/survey/translate/retrieval/recommend/ingest/server` 均为数据，深合并到
  内置默认；空字典不覆盖默认块；默认值深拷贝，防调用方污染进程级 `DEFAULT_*`（`config.py:_merge`）。
- 密钥不进配置：provider 只存 `api_key_ref`，支持 `env:`、`file:`、`keyring:`、`secret:<profile>`
  （库根 `secrets.json`）与明文；`secrets.json` 中的来源在内存层优先并记录 `_key_warnings`；
  `redact()`/`mask_key()` 用于日志与界面掩码（`resolve_secret`）。
- 旧配置迁移：只升级"值等于旧默认值"的 `max_tokens`/预算上限，用户显式值保留；`Settings.route()`
  未定义任务回落到 `ask`；思考档 `medium/mid/normal` 归一为 `high`（`THINK_ALIAS`/`normalize_thinking`）。
- `provider_tombstones` 防删除的内置来源被默认值复活；`demo` 过滤只展示官方来源并保留用户新增来源。
- `settings_store`：`zjnote.json`（非密钥配置）、`secrets.json`（密钥）、`.env`（环境兜底）三文件分工；
  按 mtime 热加载（`current()`/`LiveSettings`），保存后无需重启；写入用 pid 唯一临时文件 + `os.replace`，
  `secrets.json` 尽力 `chmod 0600`；读配置时与默认深合并，避免"未知模型校验"失去目录依据。

### 2.3 引用格式化（GB/T 7714-2015、IEEE、ACL、BibTeX、plain、auto）

- **依据**：默认分支按 **GB/T 7714-2015** 条目形态与文献类型标识：
  `作者. 题名[类型]. 出处, 年, 卷(期): 页. DOI.`；`[J]/[C]/[D]/[M]/[R]/[Z]` 与中文预印本的 `[EB/OL]`
  （英文预印本用 `[Preprint]`）见 `cite.py:_GBT_DOC_TYPE_MARK`、`render_one`。IEEE 按 `A. Author, B. Author, "Title," in Proc. X,
  vol. 1, no. 2, pp. 1–10, 2024, doi: …`；ACL 按 Anthology 风格；BibTeX 输出 `@article/@inproceedings/
  @misc/@phdthesis/@mastersthesis/@book/@techreport`；`plain` 为纯文本；`auto` 按条目语言分流：
  中文走 GB/T 7714、英文走 IEEE（`_is_cjk_record`）。
- **实际支持范围以代码为准**：`STYLES = ("auto","gbt7714","ieee","acl","bibtex","plain")`；
  这些是工程模板，不宣称逐条符合标准。**不支持 APA**——契约测试里名为 `apa` 的黄金串实际走默认
  GB/T 7714 分支，不应据此宣称支持 APA。
- **为什么**：引用必须可核对，所以 `cite` **只读** `meta.json`，不写文件、不联网；缺作者输出
  `[作者缺失]`、缺出处输出 `[出处缺失]`；`doc_type` 按 `meta → 只读查 documents（mode=ro, 2s）→ paper`
  取值，缺失不误伤存量；非论文类型只写真实字段，不用 `arXiv preprint` 兜底串（`cite.py` B2-05 注释）。
- **数据清洗**：作者分"人名/机构"两桶，粘连串、摘要正文、版式行、占位符丢弃；无真名时才保留首个机构名
  （`_clean_authors`）；`bibkey` 经非 `[0-9A-Za-z_:.-]` 字符替换后若 >40 字符或含连续 `__`，
  回落到 arXiv 号/paper id（`_safe_bibkey`）；`meta.json` 缓存有界 256 条（`_CACHE_MAX`）。

### 2.4 memo、原子写、只读指纹与可选桥（自研，无外部库）

- `memo`：进程内 TTL 缓存，只缓存只读聚合；`get_swr` 支持 stale-while-revalidate 与并发去重；
  上限 256、按前缀失效、线程安全（`memo.py` docstring）。
- `files.atomic_write()`：`pid + 线程 id` 唯一临时文件 + `os.replace`；`atomic_write_json()` 支持显式
  `indent/newline`，保证旧真源逐字节保持原样。`_safe_component()` 拒绝 `.`/`..`、斜杠、绝对路径、
  盘符冒号与 NUL；`paper_dir()` 再做根目录包含校验；`pdf_path()` 只接受 basename；用户字段
  `status/rating/tags/added` 不被本模块覆盖。
- `libfp`：`snapshot()` 对 `papers/`、`data/`、SQLite 关键表与配置文件（`zjnote.json`/`secrets.json`
  的 size+sha256 字节哨兵）拍快照；只用 read/stat/lstat 与 `PRAGMA query_only=ON`；跳过项记录在
  `SKIPPED`（`skipped_paths()`），不静默丢弃。主仓把"真库前后指纹一致"列为 G-ISOLATE 门
  （`docs/facts.json`），由 `tests/test_round48_write_equivalence.py` 与 `test_round48_data_safety.py` 锁住。
- `job_context`：产品模块的任务上下文桥，API 注册实现；CLI/库模式未注册时全为 no-op。
- `seed_collections`：仅当库根存在 `seed-collections.json`（schema `zjnote-seed-collections/1`）且
  `collections` 为空时幂等导入；只导入真实存在的论文；`ZJNOTE_SEED_COLLECTIONS=0` 可关闭；真实库零影响。

## 3. 机制与正确性保障

1. **文件是真源、SQLite 可重建**：可重建表可整体 drop；用户笔记与综述版本必须同时落文件。
2. **迁移幂等**：`schema_migrations` 去重 + `_ensure_columns()` 启动幂等补列，老库升级不丢列。
3. **FTS 与 `chunks` 一致**：`missing == 0` 才 `ok`；失同步可检测、可 rebuild、有日志。
4. **路径不逃逸**：`doc_id`/`domain`/`paper_id`/PDF 文件名全部过白名单校验与根目录包含检查；
   非法输入抛 `ValueError`。
5. **密钥不落配置、不进日志**：配置只存引用，用时解析，输出经 `redact()`/`mask_key()`。
6. **失败显式**：`zjnote.json` 解析失败抛 `RuntimeError`；`secrets.json` 损坏与默认合并失败打 stderr；
   `session()` 异常回滚；`migrate()` 返回已应用迁移名；`libfp` 跳过项可查。

**测试证据**：本仓 `tests/test_contract.py` 有 15 个测试函数（参数化共 17 个用例），覆盖独立性
（`zjnote` 不可导入）、配置根、迁移幂等、设置读写、`stats`、原子写、`doc_id`、note 小节、标注 md
往返、三种黄金引用、`split_name`、memo TTL/失效、设置往返；Python 3.14 环境实测 `pytest tests -q`
为 17 passed。主仓对应回归测试：`test_config_store.py`、`test_round43_config_isolation.py`、
`test_v154_config_root.py`、`test_round50_fts_integrity.py`、`test_round48_atomic.py`、
`test_round52_cite_types.py`、`test_round45_cite_clean.py`。

## 4. 快速开始

```bash
pip install -e .              # 源码模式；或 pip install labs-core
pip install "labs-core[keyring]"
python -m labs_core --selftest   # 不联网、不写你的知识库
python -m pytest tests -q
```

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"   # 库根：含 papers/ notes/ data/

from labs_core.config import load_settings
from labs_core import store, files, cite

s = load_settings()            # 未设 ZJNOTE_HOME 时库根 = 当前工作目录
c = store.connect(s)
store.migrate(s, c)            # 幂等
print(store.stats(c))

# 真源是 meta.json；cite 只读它
p = s.papers_dir / "ml.serving" / "demo-paper"
files.atomic_write_json(p / "meta.json", {
    "id": "demo-paper", "title": "Efficient Serving with Paged Attention",
    "authors": ["Wei Zhang", "Ana Silva"], "year": "2024",
    "venue": "Proceedings of the 2024 ACM Symposium on Systems",
    "doi": "10.1145/1234567.7654321", "arxiv": "2401.00001",
    "pub_type": "inproceedings"}, indent=1, newline=False)
print(cite.render_one(s, "ml.serving/demo-paper", "gbt7714"))
print(cite.render_one(s, "ml.serving/demo-paper", "bibtex"))
```

`settings_store.read_config()/write_config()` 提供设置页同款读写；`settings_store.live()` 返回热加载代理。
`ZJNOTE_DATA_DIR` 可把索引/缓存移到别处；`load_settings(..., ignore_env=True)` 可临时屏蔽它。

## 5. 依赖与兼容

- **硬依赖**：无；仅 Python ≥3.11 标准库（含 `sqlite3`）。**可选**：`keyring>=24`。
- **与主仓的差异**：主仓库根 = `zjnote/` 的父目录；独立安装后包在 `site-packages` 内，生成补丁把默认
  库根改为当前工作目录（`config.py`，见 `.generated.json`）。**建议显式设 `ZJNOTE_HOME`**，
  否则 `secrets.json` 也会落在当前目录。
- **同号策略**：版本来自主仓 `zjnote/__init__.py`（`repos.yml:version_source`），全部子仓同为 `1.54.0`，
  子仓依赖用 `==1.54.0` 钉住；`src/` 与 `pyproject.toml` 由 `opensource/build_repos.py` 从主仓生成，
  `.generated.json` 记录源 commit 与逐文件 sha256，CI 用 `--check` 挡漂移。修 bug 应改主仓后重新生成。

## 6. 边界与非目标

- **不负责**：PDF 版面/翻译/图卡、检索问答、LLM 客户端、入库流水线、综述/推荐、HTTP/前端/质量门。
- **不提供**：迁移回滚、多用户/权限、配置 UI、密钥管理、CSL 完整处理器、APA 样式、跨版本 schema 兼容承诺。
- **已知限制**：`cite` 是常用形态的工程模板，不保证标准逐条合规；`meta.pub_type` 不在
  `inproceedings/article/preprint` 预期范围时走默认 `article` 分支；`cite` 缺 `meta.json` 不回查网络；
  `libfp` 为抽样指纹（每 domain 前 3 篇、前 50 份 meta 内容哈希等），白名单路径不参与比对；
  `memo` 仅单进程有效；`job_context` 未绑定时不产生检查点；`meminfo.py` 不在本仓。
- **安全边界**：`resolve_secret` 支持明文引用（仅本地临时用）；`chmod 0600` 在部分文件系统不生效；
  本仓不加密本地数据。

## 7. 许可与引用

- **本仓许可**：MIT（`LICENSE`，Copyright (c) 2026 zjnote contributors；依赖清单见 `NOTICE`）。
- **组合分发**：本仓不含 PyMuPDF；若与 zjnote 阅读器（`labs-reading`）或离线包组合分发，组合物按
  **AGPL-3.0-or-later** 履行义务，详见主仓 `LICENSE`、`LICENSE-AGPL-3.0-or-later.txt`、`NOTICE`、
  `SOURCE-OFFER.md`；本文件不构成法律意见。
- **仓库**：主仓 <https://github.com/CWave-007/zjnote>；本仓
  <https://github.com/CWave-007/zjnote-labs-core>。引用见主仓 `CITATION.cff`。
