# labs-survey — 文献调研流水线（切片 / 大纲 / 编译 / 合并 / 对比）

以库内语料做主题切片 → 大纲 → 分节编译 → 合并去重 → 多版本对比。 切片支持 churn 追踪（新论文入片、旧片失效），中间产物可复现。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_survey`（13 个模块 / 约 5541 行）
- 依赖：labs-core、labs-llm、labs-taxonomy
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e ../labs-llm   # 依赖仓（或 pip install labs-llm）
pip install -e ../labs-taxonomy   # 依赖仓（或 pip install labs-taxonomy）
pip install -e .
# ② 已发布到索引时
pip install labs-survey
```


## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_survey import slices, outline

s = load_settings()
sl = slices.build(s, topic="paged attention", max_docs=20)
print(len(sl["doc_ids"]), "篇入选")
ol = outline.make(s, sl)
print(ol["title"])
```

## 公开接口

- `labs_survey.slices: 主题切片（建片/入片/churn）`
- `labs_survey.outline / outline_store: 大纲生成与持久化`
- `labs_survey.compile: 分节编译（LLM）`
- `labs_survey.merge: 合并/去重/引用对齐`
- `labs_survey.compare: 多版本差异对比`
- `labs_survey.classify / collect: 门类归并、语料收集`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_survey --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
