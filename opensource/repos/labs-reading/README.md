# labs-reading — PDF 版面解析（栏/块/表/图 + 图内文字 + 对照翻译）

单篇 PDF 的深度解析：栏检测与阅读序、段落切分与合并、表格重建、 图卡识别与图内文字（词层/像素/离线 OCR/VLM 四级）、对照翻译与术语表。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_reading`（24 个模块 / 约 29553 行）
- 依赖：labs-core、labs-llm
- 许可：AGPL-3.0-or-later（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e ../labs-llm   # 依赖仓（或 pip install labs-llm）
pip install -e .
# ② 已发布到索引时
pip install labs-reading
```

可选增强：`pip install "labs-reading[ocr]"`

## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_reading import layout as L

s = load_settings()
pb = L.page_blocks(s, "my.doc-id", 1)        # 库内文档
for b in pb["blocks"][:5]:
    print(b["role"], (b.get("text") or "")[:60])
```

## 公开接口

- `labs_reading.layout: page_blocks(settings, doc_id, page) → 块语义（角色/段落/题注/图卡）`
- `labs_reading.layout: split_paragraphs(blocks) / looks_like_non_prose_fragment(text)`
- `注：'PDF 取词 → 聚行判栏' 在 labs-rag（`_page_layout`），本仓吃已抽好的页行数据`
- `labs_reading.render: 页面/裁剪渲染为 PNG（pypdfium2）`
- `labs_reading.figures: 图卡抽取 + 图内文字`
- `labs_reading.figbind: 图卡与正文/题注绑定`
- `labs_reading.translate: 对照翻译（术语表 + 缓存）`
- `labs_reading.labels / cropfit / tables / tabular: 标签框、裁图适配、表格重建`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_reading --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
