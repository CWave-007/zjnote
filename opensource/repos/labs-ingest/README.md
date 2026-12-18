# labs-ingest — 入库流水线（元数据核验 / 笔记生成 / 四桶 / 修复）

从乱名 PDF/ZIP/Zotero 导出到"可检索的库内文档"：文件名解析、元数据核验 （Crossref/arXiv）、作者与标题清洗、笔记生成、分桶落盘、去重与修复。含用户笔记同步。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_ingest`（25 个模块 / 约 10092 行）
- 依赖：labs-core、labs-llm、labs-reading、labs-rag、labs-taxonomy、labs-survey、labs-bibverify
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e ../labs-llm   # 依赖仓（或 pip install labs-llm）
pip install -e ../labs-reading   # 依赖仓（或 pip install labs-reading）
pip install -e ../labs-rag   # 依赖仓（或 pip install labs-rag）
pip install -e ../labs-taxonomy   # 依赖仓（或 pip install labs-taxonomy）
pip install -e ../labs-survey   # 依赖仓（或 pip install labs-survey）
pip install -e ../labs-bibverify   # 依赖仓（或 pip install labs-bibverify）
pip install -e .
# ② 已发布到索引时
pip install labs-ingest
```

可选增强：`pip install "labs-ingest[pyyaml]"`

## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_ingest import import_ as ingest

s = load_settings()
r = ingest.import_pdf(s, "/tmp/some-paper.pdf", domain="ml.serving")
print(r.get("doc_id"), r.get("title", {}).get("value") if isinstance(r.get("title"), dict) else r.get("title"))
```

## 公开接口

- `labs_ingest.import_: import_pdf(settings, pdf, domain=, note=) / import_arxiv(settings, arxiv_id) / ingest_warnings(meta)`
- `labs_ingest.bibverify: DOI/arXiv/Crossref 元数据核验`
- `labs_ingest.authors / titlefix: 作者与标题清洗`
- `labs_ingest.notes_gen: 阅读笔记生成`
- `labs_ingest.repair / rehome / remove: 库内修复与搬家`
- `labs_ingest.notes: 用户笔记 service（excerpt/note 双向同步）`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_ingest --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
