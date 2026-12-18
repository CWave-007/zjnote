# labs-rag — 检索与问答（索引 / 召回 / 带引用回答 / 自检）

把库里的 PDF 变成可检索的块索引（FTS + 向量双路），召回 + 重排， 回答带可点引用，回答后自检引用是否落在原文。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_rag`（6 个模块 / 约 4456 行）
- 依赖：labs-core、labs-llm、labs-reading
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e ../labs-llm   # 依赖仓（或 pip install labs-llm）
pip install -e ../labs-reading   # 依赖仓（或 pip install labs-reading）
pip install -e .
# ② 已发布到索引时
pip install labs-rag
```


## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_rag import index, retrieve

s = load_settings()
index.build(s, workers=2)                   # 建/增量更新索引
hits = retrieve.search(s, "paged attention", k=5)
for h in hits:
    print(round(h["score"], 3), h["doc_id"], h["page"])
```

## 公开接口

- `labs_rag.index: build(settings, workers=) / index_document(settings, doc_id) / LAYOUT_VERSION`
- `labs_rag.retrieve: 检索（FTS + 向量 + 融合）`
- `labs_rag.answer: 带引用的回答`
- `labs_rag.verify: 引用落地自检`
- `labs_rag.history: 问答历史`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_rag --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
