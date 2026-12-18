# labs-taxonomy — 学科门类库（taxonomy / 可解释分类 / 文件重定位）

规范化学科门类树 + 可解释打分分类（arxiv 类目 + 关键词，标题加权，置信度不足即 unclassified） + 按门类把文件搬进目录（原子搬移 + 回滚记录）。门类是数据（yaml），可自行扩展。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_taxonomy`（2 个模块 / 约 1221 行）
- 依赖：labs-core
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e .
# ② 已发布到索引时
pip install labs-taxonomy
```

可选增强：`pip install "labs-taxonomy[pyyaml]"`

## 快速开始

```python
from labs_taxonomy import taxonomy as tx
tree = tx.load()
print(len(tree["disciplines"]), "个门类")
r = tx.classify(title="PagedAttention for LLM Serving", cats=["cs.LG"])
print(r["topic"], r["confidence"], r["reason"])
```

## 公开接口

- `labs_taxonomy.taxonomy: load() / topics() / path_of(slug) / classify(title=, abstract=, cats=)`
- `labs_taxonomy.relocate: move_paper(settings, old_doc_id, new_domain) 原子搬移（目录+meta+索引）`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_taxonomy --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
