# labs-bibverify — 元数据核验与清洗（DOI/arXiv/Crossref + 标题/作者可信度）

> 入库前的"元数据可信度"层：标题清洗与碎裂判定、作者姓名对齐与匹配强度、DOI 语法与 arXiv 号归一、
> arXiv/Crossref 记录解析，以及"能核验就以权威源为准、核验不了就显式标 needs_review"的判定。
> 核心原则：**宁可留空或标待复核，也不把本地猜测当已证结论。**

- **版本**：`1.54.0`（与主仓 zjnote 同号）｜**包名**：`labs_bibverify`（4 个模块）
- **依赖**：`labs-core==1.54.0`、`pdfplumber>=0.11`、`requests>=2.31`；可选 `labs-reading`（PDF 词级兜底）
- **Python**：≥3.11｜**许可**：MIT

## 1. 定位：在 zjnote 里的位置

| 关系 | 说明 |
|---|---|
| 主仓来源 | `zjnote/ingest/{bibverify,titlefix,authors,arxivmeta}.py` |
| 分层位置 | 入库流水线的"元数据可信度"子层；`labs-ingest` 在写库前调用 `verify_record()` |
| 谁依赖它 | `labs-ingest`（声明依赖）；主仓 API/CLI 的元数据回填与管理脚本 |
| 独立安装能做什么 | 离线解析 arXiv Atom/abs 记录；清洗标题与作者；判定 DOI 语法；比对标题/作者；在线交叉核验并给出 `verified/needs_review/unverified` 结论；把结论应用到 `meta` |
| 独立安装不做什么 | PDF 版面/翻译、入库落盘、Zotero 导入、Crossref 元数据补全（`labs-ingest.crossref`）、引用渲染（`labs-core.cite`） |

本仓从 `import_` 中解耦出来（`arxivmeta.py` 独立），因此不 import `labs_ingest`；
`tests/test_contract.py` 用 AST 断言锁住这一点。

## 2. 开源参考与依据

### 2.1 外部数据源（全部免密钥，路径与字段以代码为准）

| 来源 | 代码中的用法 | 说明 |
|---|---|---|
| **Crossref REST API** | `/works/{doi}`（DOI 直查）；`/works?query.bibliographic=<标题>&rows=N`（题名检索） | 取 `title`、`author`（given/family）、`container-title`、`issued`、`DOI`、`type`、`is-referenced-by-count` 等；容器记录（期刊/丛书/卷期等 `_NON_ARTICLE`）不算文献（`is_articleish`） |
| **arXiv API** | `export.arxiv.org/api/query` 的 `id_list=` 与 `search_query=ti:"…"`（`max_results`、`sortBy=relevance`） | Atom XML；取第一条 entry 的 title/summary/author/published；`arxiv_by_ids()` 支持批量 id_list（每批 50、批间 3.2 s） |
| **DataCite API** | `api.datacite.org/dois/<doi>` | `10.48550/*`（arXiv DOI）只在 DataCite 可查；字段映射见 `datacite_by_doi` |

> `arxivmeta.parse_arxiv_abs_html()` 另提供 abs 页 `citation_*` meta 标签的纯解析（作者 `Last, First`
> 归一为 `First Last`），但 `verify_record()` 本身只查 arXiv API；abs 页三档降级是 `labs-ingest`
> 导入元数据时的用法，不是本仓核验链路的一部分。

**为什么这样设计**：这是"元数据可信度"层，必须先有外部权威记录才能覆盖本地值；三个来源均免密钥，
按"ID 锚点优先、题名检索兜底、DataCite 接 arXiv DOI"的顺序尝试，**不是第一个成功查询就定论**：
DOI 可能命中容器记录或张冠李戴的另一篇，只有判成 `verified` 的尝试才胜出（`verify_record` 注释）。

### 2.2 匹配、判定与阈值（自研，非引用外部算法/标准）

- **题名相似度**：`norm_title()` 做连字/破折号归一、只留字母数字、小写压缩；`title_sim()` 用
  `difflib.SequenceMatcher` 比率；一方是另一方子串时，仅当短串占比 ≥0.6 才给高相似（防"词条名是论文标题
  子串"被放行）。Crossref 题名检索接受阈值 `ACCEPT_TITLE = 0.92`；DOI 直查的题名回验下限
  `AUTHOR_STRICT = 0.90`。
- **作者比对**：`person_key()` 取 `(姓, 名首字母串)`，兼容 `Sun, Hai-Long` 与 `Hai-Long Sun`；
  `authors_match()` 返回人数、首/末位是否吻合、重合比例与顺序。作者表为空的外部记录不被信任。
- **判定**（纯函数 `decide`，离线可测）：输出 `status ∈ {verified, needs_review, unverified}` 与
  `action ∈ {overwrite, keep, clear_doi}`；并附 `evidence`（题名相似度、作者比对、远程/本地 DOI、来源、时间）。
  - ID 锚点（DOI / arXiv id）被视为强证据：题名不可用（空/碎裂/刊头/`arXiv:` 戳行）时按 ID 记录覆盖；
    题名可用且相似度落在 0.55–0.90 之间才判 `needs_review`，其余 ID 命中按权威记录覆盖。
  - 题名检索：相似度 ≥0.92，且本地有作者时要求作者有交集（首/末位吻合或重合 >0）；题名几乎完全一致
    （≥0.98）时可放宽作者差异；否则 `needs_review`。
  - 本地 DOI 若语法无效、解析不到记录或只解析到容器记录 → `clear_doi`（假 DOI 比没有更危险）；
    网络不可用 → `unverified`，不阻塞导入。
- **应用**（`apply_decision`）：`overwrite` 只写题名/作者/年/venue，DOI 仅在权威源给出时替换；本地旧值
  整份留在 `meta.bib_before`；任何情况下语法不合法的 DOI 一律清掉；`meta.bib` 记录状态/来源/匹配方式/
  相似度/原因/证据/尝试列表，`verify_record()` 的返回值另含 `diffs`（本地/远程/变化标记）。
- **DOI 语法**：按代码正则 `10.<4–9 位数字>/<后缀>` 判定，并排除 `XX.XX/XXX.XX`、`10.xxxx/`、含 `xxx`
  或以 `/` 结尾的占位符（`doi_syntax_ok`）；`doi_from_text()` 从文本抽第一个合法 DOI。本仓不宣称按
  DOI 手册逐条实现，语法判据以 `bibverify.py` 为准。

### 2.3 限速、重试与缓存（自研；依据代码注释中的端点行为）

- Crossref/DataCite 用令牌桶约 0.8 req/s（`_BUCKET`），arXiv 单设约 0.3 req/s（约 3.3 s/次，`_ARXIV_BUCKET`）；
  代码注释称 arXiv 公开 API 存在"每 3 秒 1 次"的非官方限速。命中 429 后分别进入 45 s/30 s 冷却，
  让调用方延后而不是把重试叠成单篇数十秒。
- `requests.Session` + `urllib3.Retry` 做连接池与 429/5xx 退避（未装 `requests` 时退回 `urllib`）。
- 结果缓存到 `<data_dir>/bibverify/<sha1>.json`：`CACHE_VER="v2"`，命中缓存 TTL 90 天、未命中 TTL 1 天；
  缓存键含来源与 DOI/标题。网络失败时 `verify_record` 启动 60 s 进程内熔断，避免离线机器对每篇都
  逐来源超时。
- **为什么**：全库回填是批量操作，必须可预期地慢而不是随机卡死；缓存与冷却都只是性能策略，
  不改变"核验不了就标待复核"的语义。

### 2.4 标题与作者清洗（规则启发式，无外部标准）

- `titlefix`：`is_placeholder()` 识别模板占位串（如 `Conference title, upper and lower case…`、
  `Insert title here`）；`is_masthead()` 排除刊头/期刊名/卷期行；`looks_garbled()` 识别首字母串
  （单字母大写占比 ≥35% 或全大写且中位词长 ≤2）；`extract_title()` 先剔刊头再按字号取行；
  `filename_title()` 从文件名剥离会话码/arXiv 号/日期前缀后兜底；`best_title()` 在 `keep/meta/text`
  间保守选择。依据是真实 PDF 版式的形态证据（代码注释记录了 small caps、Nature 无空格文本层等案例）。
- `authors`：三级来源 `pdf-meta`（`/Author`）→ `xmp`（`dc:creator`）→ `pdf-text`（首页作者带规则），
  返回 `authors/source/tried/confidence`；首页文本优先用字符坐标重建行（必要时 `labs-reading.pdfsrc`
  词级兜底，未装则退 `pdfplumber` 文本层）；`backfill()` 默认 dry-run，只写回 ≥2 位且非 low 置信度的
  结果，逐篇记录来源。规则细节见 `authors.py` docstring 与 `titlefix.py`。

## 3. 机制与正确性保障

**关键不变量**

1. **不编造**：外部记录缺字段就不写；`apply_decision` 保留 `bib_before`；网络/解析异常一律降级为
   `needs_review`/`unverified`，不抛异常、不阻塞导入。
2. **可追责**：每个结论带 `evidence`（来源、命中方式、相似度、时间、是否命中缓存）与 `tried`；
   `REVIEW_REASONS` 给出人读原因码；本地旧值在 `diffs` 中留档。
3. **ID 与题名双闸门**：容器记录/作者缺失的外部记录不能直接覆盖；题名检索必须过 0.92 相似度与作者交集；
   `decide`、`authors_match`、`title_sim` 都是纯函数，可离线复算。
4. **只读/幂等**：`crossref_by_doi`/`arxiv_by_id` 等只做查询与缓存；`apply_decision` 就地改传入的 `meta`
   并返回改动字段，不擅自写盘；`backfill(dry_run=True)` 不写库不写文件。
5. **失败显式**：`verify_record` 的否定结论按信息量排序（`clear_doi > title_mismatch > 其他`）；
   错误原因（`syntax/no-record/not-article/network/offline/cooldown/low-similarity/…`）写入 `evidence.err`。

**测试证据**：本仓 `tests/test_contract.py` 9 个测试函数，覆盖独立性（不得 import `zjnote`/`labs_ingest`）、
arXiv Atom/abs 黄金解析与坏输入返回 `{}`、标题碎裂与元数据标题过滤、DOI 语法/提取/arXiv DOI 判定、
`norm_title`/`title_sim` 黄金值、`authors_match`/`person_key` 归一；Python 3.14 环境实测
`python -m pytest tests -q` 为 9 passed。主仓对应测试：`test_round45_bib.py`（刊头/作者带/判定分支/
占位 DOI 清除）、`test_round45_cite_clean.py`（作者清洗误杀修正）、`test_round34_authors.py`
（作者清洗/渲染/入库）、`test_round51_meta_fallback.py`（标题清洗与回填）、
`test_round52_meta_placeholder.py`（模板占位串）、`test_round52_import_meta_fallback.py`（真实模板 PDF 导入）。

## 4. 快速开始

```bash
pip install -e ../labs-core   # 或 pip install labs-core
pip install -e .
python -m labs_bibverify --selftest   # 离线冒烟：arXiv 解析 + DOI 语法 + 标题碎裂
python -m pytest tests -q            # 9 passed；不联网
```

```python
from labs_bibverify import bibverify as BV, arxivmeta, titlefix

print(BV.doi_syntax_ok("10.1145/1234567.7654321"))           # True
print(BV.title_sim("Paged Attention for LLM Serving",
                   "PagedAttention: Efficient Memory Management"))  # 0~1
print(BV.authors_match(["Wei Zhang", "Ana Silva"], ["Wei Zhang", "A. Silva"]))
print(titlefix.looks_garbled("E S O L L M"), titlefix.sane_meta_title("Microsoft Word - x.doc"))

xml = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
       '<summary>S</summary><author><name>N</name></author>'
       '<published>2024-05-17T00:00:00Z</published></entry></feed>')
print(arxivmeta.parse_arxiv_api(xml))          # {'title': 'T', ...}

# 纯离线判定
dec = BV.decide({"title": "Paged Attention", "authors": ["Wei Zhang"], "doi": "10.1145/1.2"},
                None, matched_by="title", err="no-record")
print(dec["status"], dec["action"], dec["reason"])   # needs_review clear_doi doi_unresolved
```

在线核验需要网络与库根（`ZJNOTE_HOME`）：

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_bibverify import bibverify as BV

s = load_settings()
dec = BV.verify_record(s, title="Paged Attention for LLM Serving",
                       authors=["Wei Zhang"], arxiv="2401.00001", online=True)
print(dec["status"], dec["action"], dec["source"], dec["evidence"].get("err"))

meta = {"title": "Paged Attention for LLM Serving", "authors": ["Wei Zhang"], "doi": ""}
BV.apply_decision(meta, dec)      # 就地更新；被覆盖的旧值进入 meta["bib_before"]
```

## 5. 依赖与兼容

- **硬依赖**：`labs-core==1.54.0`、`pdfplumber>=0.11`、`requests>=2.31`；Python ≥3.11。
- **可选依赖**：`labs-reading`（仅 `authors._first_page_text()` 的 PDF 词级兜底，`try/except` 包裹；
  未装时退回 `pdfplumber` 文本层）。`.generated.json` 的 `actual_deps` 因此多记录 `reading`。
- **同号策略**：`labs-bibverify` 与主仓同号 `1.54.0`；源模块由 `opensource/build_repos.py` 派生，修 bug
  应改主仓后重新生成（见 `.generated.json`）。`zjnote` 主仓的入库流程与独立安装使用同一份解析/判定代码。
- **平台**：纯 Python；联网核验取决于网络与外部 API 可用性；离线解析层可在无网环境完整运行。

## 6. 边界与非目标

- **不负责**：PDF 版面/作者块抽取之外的排版解析、PDF 下载与入库落盘、Zotero 导入、Crossref 元数据补全、
  引用渲染、全文检索；不做 OpenAlex/Semantic Scholar/Google Scholar 查询。
- **不做/不含**：`authors_llm` 模块（历史上不存在，相关分支已删除；`extract_authors(allow_llm=True)`
  只会在 `tried` 中标记 `llm`，**不会**调用模型）；不做 OCR/视觉作者抽取；不做 DOI 内容解析器注册；
  不保证 DOI 语法对大小写/编码的全部边缘情形。
- **已知限制**：契约测试**只测离线解析层**，Crossref/arXiv/DataCite 实抓未纳入本仓测试；
  标题/作者/阈值判定是启发式（`difflib` + 规则 + 阈值），存在误判可能，因此不确定时一律标待复核；
  `is_articleish` 的容器类型清单是有限枚举；`ACCEPT_TITLE`/`AUTHOR_STRICT`/`decide` 分支与阈值是经验值；
  缓存与进程内熔断会带来"最新结果最多滞后 TTL"的窗口；`backfill` 的 low 置信度默认不写回；
  `pdf-text` 作者抽取依赖 PDF 文本层，扫描件无法抽作者。
- **合规提示**：本仓只做元数据核验，不替代人工终审；导入论文前请核对 `meta.bib` 与 `bib_before`。

## 7. 许可与引用

- **本仓许可**：MIT（`LICENSE`，Copyright (c) 2026 zjnote contributors）；运行时第三方依赖各自许可见
  `NOTICE`（`pdfplumber`、`requests` 等，不内联其代码）。
- **组合分发**：本仓不含 PyMuPDF；若与 zjnote 阅读器（`labs-reading`）或离线包组合分发，组合物按
  **AGPL-3.0-or-later** 履行义务，详见主仓 `LICENSE`、`LICENSE-AGPL-3.0-or-later.txt`、`NOTICE`、
  `SOURCE-OFFER.md`；本文件不构成法律意见。
- **仓库**：主仓 <https://github.com/CWave-007/zjnote>；本仓
  <https://github.com/CWave-007/zjnote-labs-bibverify>。引用见主仓 `CITATION.cff`。
