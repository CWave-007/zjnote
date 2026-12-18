# labs-recommend — 每日推荐（兴趣画像 / 经典文献 / 排序）

从库内阅读行为建兴趣画像，结合领域经典清单与检索召回排序， 产出"今天读什么"（可解释：命中关键词/门类/新鲜度各占多少）。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_recommend`（4 个模块 / 约 1755 行）
- 依赖：labs-core、labs-llm、labs-rag、labs-taxonomy
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e ../labs-llm   # 依赖仓（或 pip install labs-llm）
pip install -e ../labs-rag   # 依赖仓（或 pip install labs-rag）
pip install -e ../labs-taxonomy   # 依赖仓（或 pip install labs-taxonomy）
pip install -e .
# ② 已发布到索引时
pip install labs-recommend
```


## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_recommend import profile, rank

s = load_settings()
prof = profile.effective(s)                       # 现画像（关键词/门类/作者）
run = rank.run_daily(s, limit=5, use_web=False)    # 只在库内候选上排序，不联网
print(prof.keys(), len(run.get("items") or []))
```

## 公开接口

- `labs_recommend.profile: upsert / list_entries / effective / infer_from_activity（兴趣画像）`
- `labs_recommend.classics: 领域经典清单`
- `labs_recommend.fetch: 候选抓取（arXiv/库内）`
- `labs_recommend.rank: run_daily(settings, limit=) / history / get_run / due_info`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_recommend --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
