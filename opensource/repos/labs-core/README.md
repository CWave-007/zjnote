# labs-core — 核心存储与配置（SQLite 真源层 + 配置解析）

本地知识库的存储层与配置层：SQLite schema/migrations、文件真源读写、 引用格式化、memo、配置解析（provider/route/budget）。零第三方运行时依赖。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_core`（10 个模块 / 约 3016 行）
- 依赖：无（仅标准库）
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e .
# ② 已发布到索引时
pip install labs-core
```

可选增强：`pip install "labs-core[keyring]"`

## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"   # 库根：含 papers/ notes/ data/
from labs_core.config import load_settings
from labs_core import store

s = load_settings(); s.ensure_dirs()
c = store.connect(s)
store.migrate(s, c)
print([r[0] for r in c.execute("select name from sqlite_master where type='table'")])
```

## 公开接口

- `labs_core.config: load_settings / Settings（库根、数据目录、provider、预算）`
- `labs_core.store: connect / migrate(settings, conn) / set_setting / get_setting / stats / session`
- `labs_core.files: 真源文件读写（papers/ notes/ 下的 md + 元数据）`
- `labs_core.cite: GB/T 7714 引用串格式化`
- `labs_core.settings_store: 设置项落盘（zjnote.json 的安全写入）`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_core --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
