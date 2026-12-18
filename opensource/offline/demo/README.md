# demo/ — 离线包内置 demo 数据集（v1.52.0）

给最终用户看的说明也在这里；给维护者的生成方式见文末。

## 这是什么

`opensource/offline/demo/` 是 zjnote Windows 离线包的**内置 demo 数据**：
3 篇代表性论文的 PDF 原文 + 元数据/笔记/引用 + **127 页全量逐页中文译文** +
**三篇文档术语表（38/37/39 条）** + **图内文字译文（真实图卡页）** + **页面/图卡渲染缓存**。
离线包首次启动即可阅读、检索、对照翻译、看术语表、看图内文字，不需要用户先导入任何文件，
也不需要先配置模型 API Key（阅读已有译文/术语/图内文字均离线可用）。

| 论文 | 方向（domain） | arXiv | PDF 页数 | 译文页数 |
|---|---|---|---|---|
| Attention Is All You Need | `ml.attention` | 1706.03762v7 | 15 | 15 |
| Qwen Technical Report | `ml.agent` | 2309.16609v1 | 59 | 59 |
| DeepSeek-V3 Technical Report | `machine_learning` | 2412.19437v2 | 53 | 53 |

> Attention 论文第 14–15 页是注意力可视化页；已补齐逐页译文，
> 阅读器里这两页回退显示英文原文。

## 目录结构

```
demo/
  papers/<domain>/<paper_id>/       # paper.pdf + meta.json + note.md + ref.bib
  data/translations/<domain>__<paper_id>/pN.json   # 逐页译文 sidecar（127 个）
  data/glossary/<domain>__<paper_id>.json          # 文档术语表（38/37/39 条）
  data/figures/<domain>__<paper_id>/               # 图内文字：pN.zh.json + 图卡裁图/rect
  data/render/<domain>__<paper_id>/                # 页面/图卡渲染缓存（首开加速）
  seed-collections.json              # 种子分类：3 篇 demo → col--demo（v1.53.9）
  translation-manifest.json          # 逐页 sha256 / complete / 生成时间
  sidecar-manifest.json              # 术语表/图内文字/渲染逐文件 sha256 + 页清单
  PAPERS-NOTICE.md                   # 来源、作者、arXiv 版本、许可归属、译文声明
  README.md                          # 本文件
```

### 种子分类（v1.53.9）：为什么 demo 必须有 `col--demo`

3 篇 demo 论文低于 taxonomy 切片阈值（一级切片 ≥6 篇）且库内没有 `collections`，
所以 v1.53.7 包内 `survey_slices=0`，**综述页在 zip 里实际空场**（用户侧"全功能全链条"缺口）。

通用机制（不做特例）：
- `seed-collections.json` 是**通用 manifest**（`schema: zjnote-seed-collections/1`），
  列出若干分类与成员 `doc_ids`；构建器把它作为 `library/seed-collections.json` 打进包，
  `--verify` 逐 doc_id 校验成员都在 demo 论文清单里（缺/错 → 构建/校验失败）。
- 读侧 `zjnote/ingest/seed_collections.py` 在 **DB `collections` 为空** 且 **库根存在
  `seed-collections.json`** 时导入一次（`index build` / server 启动 / `zjnote survey slices`
  三个入口都调用同一个函数）；幂等、只收库内真实存在的论文、一个都匹配不到则不建空分类。
- 真实库没有这个文件 → 零开销、零影响；想停用可设 `ZJNOTE_SEED_COLLECTIONS=0` 或删除文件。
- 效果：首次启动/`index build` 后 `survey_slices` 出现 `col--demo`（3 篇，`演示综述 · 3 篇`），
  `GET /api/v1/survey/outline?slug=col--demo` 可用，配好 Key 即可走
  「生成大纲 → 编辑保存 → 按大纲成文 → 版本/对比 → 候选 → 增量提案/应用 → 回滚/删除」全链路。
- 全链路门禁：`scripts/offline_full_chain.py --root <解压包> --with-llm --strict`（L0–L6；
  L2/L3 的 LLM 项未执行或失败在 `--strict` 下计 FAIL，不得 SKIP 冒充通过）。

## 数据是怎么来的

- `papers/` 与 `data/translations/` 从**用户本地库**原样复制（`build_offline.py` 默认把这套数据
  装进离线包的 `library/`）；**不重新调用模型、不重新翻译、不从 SQLite 抓正文**。
- `meta.json` 只在 demo 副本上修正确认过的元数据：Qwen 标题/年份/bibkey、DeepSeek 年份/bibkey、
  Attention 年份；真库文件不改。`ref.bib`/`note.md` 的对应字段同步修正，保证 demo 内部一致。
- 译文由**本机模型**在用户真库里逐页生成（`complete=true`）；`translation-manifest.json` 的
  `generated_at` 取自译文文件 mtime，逐页 sha256 取自文件字节。
- 图内文字由 zjnote 的图内文字链路（`reading/figures` + 当前配置的 `figure_ocr` 路由）生成，
  `sidecar-manifest.json` 记录逐文件 sha；`stage` 必须为 `translated` 才进入 demo（无文字图卡明确列入
  `figure_pages.no_text`，不伪造译文）。术语表由 zjnote 文档级术语表机制生成，原样复制。
- 数据校验：`pytest tests/test_v151_demo.py -q -o addopts=""`；复跑同步：
  `python3 opensource/offline/demo/sync_demo.py`（维护者用，需真库数据在场；
  该脚本只是数据维护工具，不随离线包——构建只复制 papers/ 与 data/translations/ 等）。

## 许可

论文版权归原作者/出版方所有，许可与来源见 [PAPERS-NOTICE.md](PAPERS-NOTICE.md)。
再分发前请核对论文来源页面的许可条款。
