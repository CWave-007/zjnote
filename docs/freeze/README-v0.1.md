# Library — 本地科研知识库

一处存放、多处视图的本地科研知识库。**文件为唯一真相源**；Obsidian 与 Zotero 只是同一批文件的视图；AI 通过 `scripts/` 与 `skills/` 直接读写。

> 规范见 `docs/2026-10-14-知识库架构规范.md`（v1.0 冻结）。构建状态见 `memory/MEMORY.md`。

## 目录速览

| 路径 | 内容 |
|---|---|
| `domains/<domain>/` | 领域地图/综述/术语表/待读清单 |
| `papers/<domain>/<paper-id>/` | 论文 PDF + `meta.json` + `note.md` (8 小节摘要) |
| `code/<repo-slug>/` | 定向入库的代码库 + 结构笔记 |
| `bib/domains/` | 按域聚合的 BibTeX（`export_bib.py` 生成） |
| `notes/` | 跨论文综合/自由笔记（`reports/` 放日报与运行报告） |
| `notes/USAGE.md` / `.html` | 使用手册 |
| `notes/GUI.md` / `.html` | Web 图形界面使用说明 |
| `index/dashboard.html` | 生成的离线仪表盘（索引本体在 WSL 原生盘） |
| `scripts/` | 工具脚本（`kb.py` 为 CLI 入口） |
| `skills/` | 项目内技能包（7 个 kb-* + local-kb） |
| `memory/` | 项目记忆索引 |

## 快速开始（Web GUI，推荐）

```bash
python3 scripts/kb.py serve          # 或加 --open 自动开浏览器
# → 浏览器访问 http://127.0.0.1:8787：论文浏览 / 全文检索(页级出处) / AI问答 / 引用一键复制 / PDF在线阅读
# 详见 notes/GUI.md（或 notes/GUI.html）
```

不想启动服务时，直接双击打开 `index/dashboard.html`（离线静态版，可搜索/筛选/复制引用）。

## 快速开始（CLI）

```bash
# 依赖（一次性）
sudo apt install -y poppler-utils ripgrep universal-ctags
python3 -m pip install --break-system-packages sqlite-vec markdown

# 常用
python3 scripts/kb.py stats                 # 概览
python3 scripts/kb.py index --rebuild       # 重建检索索引（含 PDF 全文）
python3 scripts/kb.py search "CPO 封装"      # 全文检索
python3 scripts/kb.py ask "硅光调制器进展"    # 带出处问答
python3 scripts/kb.py cite --style gbt7714 --keys chen2024optical

# 每日新文献入库（zip → 分域 → 落盘 → 索引）
python3 scripts/ingest_daily.py --zip "new/每日文献检索与精读汇总_*.zip"
python3 scripts/ingest_daily.py --pdf some_paper.pdf        # 单篇直投

# 论文摘要批量生成（LLM，断点续跑）
python3 scripts/generate_note.py --all --workers 10

# 引用批量导出
python3 scripts/export_bib.py               # → bib/domains/<domain>.bib
```

详细使用手册（HTML）：`notes/USAGE.html`；纯文本版：`notes/USAGE.md`。

## 人机界面（可选增强）

**Obsidian**：安装后选择 "Open folder as vault" → 选 `E:\Library`。你的所有 `.md` 笔记直接可见；建议启用社区插件 Dataview / Obsidian Git / Zotero Integration（可选）。

**Zotero 10 + Better BibTeX（可选）**：新建专属库置于 `E:\Library\zotero`；安装 Better BibTeX 插件，设 "auto-export" 到 `E:\Library\bib\master.bib`。**无 Zotero 时核心链路照常可用**（`fetch_meta` 直接生成引用）。

## 关键约定

- 新版本=新文件，禁覆盖定稿；文件命名 `{YYYY-MM-DD}-{标题}.{ext}`.
- 论文仅"按需"入库；**代码库只在显式给出 URL/路径时入库**，绝不随论文自动下载。
- 零编造：数字/引用可溯源，不确定标 `[待验证]`。