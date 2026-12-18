# 子仓契约索引

每个子仓的**能力 → 入口 → 开关 → 错误语义 → 独立边界**都在这里对齐。
机器可读那一份是 `opensource/repos.yml`（生成器读它，仓里的 `README.md` 由它生成），
本文件只补充"人读才知道的边界"。改动接口时**两处一起改**。

契约测试（`<仓名>.test.py`）会随生成器逐字复制进每个仓的 `tests/test_contract.py`，
用合成 PDF/合成库根跑，**不联网、不读用户 `papers/`**。判据见 `opensource/README.md` §3。

| 子仓 | 一句话能力 | 契约测试 |
|---|---|---|
| `labs-core` | SQLite 真源层 + 配置解析 + 引用格式化 + 文件原子写 | `core.test.py`（17 项） |
| `labs-llm` | 多源 OpenAI 兼容接入：路由/缓存/预算/熔断/prompt | `llm.test.py`（17 项） |
| `labs-taxonomy` | 学科门类树 + 可解释分类 + 按门类原子搬移 | `taxonomy.test.py`（11 项） |
| `labs-reading` | 版面块语义 + 渲染 + 像素/图内文字 + 对照翻译 | `reading.test.py`（12 项） |
| `labs-rag` | 取词判栏 + 块索引 + 检索 + 引用落地自检 + 问答历史 | `rag.test.py`（9 项） |
| `labs-survey` | 切片/大纲/编译/合并/对比 + 分类归并 + 语料收集 | `survey.test.py`（10 项） |
| `labs-ingest` | 入库流水线（Zotero/笔记/分桶/修复） | `ingest.test.py`（9 项） |
| `labs-bibverify` | 元数据可信度：标题/作者/DOI 对齐 + arXiv 记录解析 | `bibverify.test.py`（9 项） |
| `labs-recommend` | 兴趣画像 + 经典清单 + 候选抓取 + 排序解释 | `recommend.test.py` |

## 全局开关（跨仓）

| 变量 | 作用 | 默认 |
|---|---|---|
| `ZJNOTE_HOME` | **库根**（含 `papers/ notes/ data/`）。所有仓共享同一判定 | 主仓：`zjnote/` 的父目录；子仓独立安装：`Path.cwd()` |
| `ZJNOTE_DATA_DIR` | 数据目录（索引/缓存/日志），默认 `<库根>/data` | 空 |

> ⚠ 独立安装 `labs-core` 后**建议显式设 `ZJNOTE_HOME`**：否则库根=当前目录，
> 设置页写入的 `secrets.json` 也跟着 cwd（见 `audit/findings.md` F-05）。

## labs-core

- **入口**：`config.load_settings(root=None)`、`store.connect(settings)` / `store.migrate(settings, conn)` /
  `store.set_setting` / `store.get_setting` / `store.stats`、`files.atomic_write(atomic_write_json)` /
  `files.doc_id` / `files.split_doc_id` / `files.note_sections`、`cite.render_one(settings, doc_id, style=)` /
  `cite.render(settings, doc_ids)`、`settings_store.read_config/write_config`。
- **真源约定**：`papers/<domain>/<paper_id>/meta.json` + `note.md` 是数据真源，SQLite 可整体重建。
  `cite` 读的是 `meta.json`（不是 DB 行）——测试里必须两处都写（`fixtures.insert_doc` 已处理）。
- **随包数据**：`migrations/*.sql`（17 个）。库根自建；`ensure_dirs()` 是显式动作。
- **错误语义**：配置文件坏 → `RuntimeError`（不静默）；迁移幂等，二次调用返回空列表。
- **边界**：`core/meminfo.py`（整机缓存登记表）**不随本仓**发布——它登记跨仓缓存，只被 api 层使用。

## labs-llm

- **入口**：`LLM(settings)` → `chat(task, messages, **kw)` / `chat_json` / `vision` / `vision_json` / `route(task)`；
  `providers.register/list/resolve/check`；`cache`（按 prompt+model 键）；`budget.check/record`；`prompts.get/version_of`。
- **契约**：`chat()` 返回带 `.text/.cached/.model/.tokens_out/.usage` 的结果对象；缓存命中时 `.cached=True` 且**不打上游**；
  预算闸门在缓存**之后**（命中不耗预算）；HTTP 500 重试 3 次后抛 `LLMError(status=500)`；超时抛 `LLMError(status=0)` 并触发熔断。
- **错误码**：`BudgetExceeded(reason=)`（预算）、`LLMError(status, ...)`（上游/网络）、`JSONParseError`（`chat_json` 解析失败）。
- **边界（v1.45.0 起）**：熔断键已按**库根**隔离、熔断命中也会落一行 `llm_calls`（但**不计入**
  `today_calls`，成本页语义不变）；`timeout` 支持亚秒；模板集合已排除 `PROMPT_VERSION`（现在按"未知模板"报错）。
  仍存在：`models` 写成 list 时能力表未知（只影响 `json_mode` 降级判断，已有 400 重试兜底）。
  只用标准库（urllib），不绑定厂商 SDK。

## labs-taxonomy

- **入口**：`taxonomy.load()` / `topics()` / `path_of(slug)` / `classify(title=, abstract=, cats=, tldr=, has_notes=)` →
  `{topic, confidence, candidates, reason}`；`relocate.move_paper(settings, old_doc_id, new_domain)`。
- **契约**：置信度 < 阈值（默认 0.55）或没有任何精读信息 ⇒ `unclassified`（"绝不硬分"）；
  门类树是数据（`data/taxonomy.yaml`，随包发布，`TAXO_PATH` 指向包内）。
- **依赖**：`PyYAML` 为**可选**（v1.45.1 起）：没有 yaml 时走内置 `_mini_parse`，与 `yaml.safe_load`
  在真实 112 KB 门类树上**逐字段相等**（契约测试直接断言这一点）。
- **边界（v1.45.0 起）**：`move_paper` 失败时**全撤**（目录 + meta 逐字节 + 侧车 + 索引反向迁移）；
  只有元数据+笔记的文献也能跨方向搬；短词跨词误命中改为**可诊断**（`classify(explain=True)` 给 warnings），
  严格匹配需显式开 `ZJNOTE_CLASSIFY_STRICT=1`（默认关，保证既有分类不变）。

## labs-reading

- **输入**：`page_layout` 行（`lines_json` + `cols_json`，由 `labs-rag` 的 `_page_layout` 生成）+ 库内 PDF。
- **入口**：`layout.page_blocks(settings, doc_id, page)` → `{blocks:[{block_id, role, rect, text, junk…}], columns, …}`；
  `layout.split_paragraphs(blocks)`（就地切，返回切点数）；`render.page_png/page_size/crop_png`；
  `labels.ink_boxes(png)` / `labels.ocr_boxes(png)` / `labels.ocr_available()`；`translate.translate_text(settings, llm, text, ...)`。
- **契约**：角色集合含 `title/affiliation/heading/body/abstract/caption/figure/table/junk`；
  `block_id` 稳定（译文 sidecar 按它映射）；翻译走 `translate` 路由并把词表注入 prompt；预算超限时返回
  `{text:"", error:"预算限制：…"}` 而**不抛**；空文本短路（零调用）。
- **随包数据**：`figure_vocab.bin`（约 950 KB）、`glossary_dict.json`。
- **可选 extras**：`ocr`（rapidocr + onnxruntime）、`fitz`（AGPL，不装即不涉及）。
- **边界**：`page_blocks` 的冷路径会读 PDF 像素做图卡提议，因此**必须有 PDF**；
  页面"自愈重排"依赖 `labs-rag`（未装时回落 `lv=1` 并跳过）；`reading/batch.py`（批处理驱动）不随本仓发布。

## labs-rag

- **入口**：`index.build(settings, rebuild=, workers=)` / `index.index_document(settings, doc_id, with_pdf=)` /
  `index.LAYOUT_VERSION`；`retrieve.search(settings, query, limit=)`；`answer`（需要 llm）；
  `verify.check_claim(claim, evidences)` → `Verdict(verdict=strong|weak, overlap, reasons, numbers_missing)`；
  `history.append/threads/thread/delete_thread`。
- **契约**：`_page_layout(page)` → `(lines, cols)`，双栏判据是**四道硬证据**（词级栏缝在 [0.42,0.55]、两栏各 ≥8 行散文、行宽 ≥0.26 页宽、总词数 ≥60），
  全过才 `kind="two"`；阅读序必须"左栏整栏在前"。
- **内置副本**：`_compat/resource.py` = 主仓 `zjnote/qa/resource.py` 逐字节复制（门禁不开源）。
- **边界**：检索是纯 FTS（bm25 + 中文子串兜底），**不需要向量服务/模型**；`answer` 需要 LLM；
  `rag/cli.py` 不随仓发布（CLI 驱动留主仓）。

## labs-survey

- **入口**：`slices.load_papers/build_slices/fingerprint/spec_hash/refresh/current_slice/topic_slices`；
  `outline.build_outline` + `outline.validate_outline*`；`outline_store.save/get`；`compile.*`（`use_llm=False` 出程序骨架）；
  `merge.propose` + `merge._assemble_markdown`；`compare.*`；`classify.*`（门类归并）；`collect.*`。
- **契约**：切片默认只产 `tax`/`col` 两类；`fingerprint` 与 `spec_hash` 是**确定性**摘要（键序无关）；
  引用编号按正文首次出现序；`sanitize_llm` 只删整句不改写；程序骨架引言在无模型时也必须完整（"模型不可用不编造"）。
- **边界（v1.45.0 起）**：`compare/batch/merge` 改用 `LazyLLM`（无密钥时"不需要模型"的路径照常返回骨架）；
  `compile` 的 locked 重试可用（补齐 `import time`）；`outline_store.save` 同秒多次保存不再互相覆盖；
  `legacy._register` 异常路径不再泄漏连接；快照里的 `source`（llm/user）是契约字段。

## labs-ingest

- **入口**：`import_.import_pdf(settings, pdf, domain=, note=)` / `import_arxiv` / `parse_arxiv_api(xml)` /
  `parse_arxiv_abs_html(html)` / `ingest_warnings(meta)` / `ingest_diagnosis(meta)`；
  `zotero.parse_csl_json/parse_bibtex/import_records`；`titlefix.looks_garbled/sane_meta_title/best_title`；
  `authors.extract_authors(settings, pdf)`；`notes.service.create/update/delete/list_notes/sync_md`。
- **契约**：入库结论是**可读诊断**（`ok/partial/hard/soft/warnings/error` 六段），绝不静默成功；
  元数据抽取器对坏输入返回 `{}` 而不抛；标题清洗宁可留空也不猜（`sane_meta_title` 返回 `""`）；
  用户笔记双写（DB + `annotations.md`，带 `<!-- zjnote:notes:* -->` 标记）。
- **边界**：Crossref/arXiv 抓取需要网络（契约测试只测离线解析层）；`zip_in.run` 依赖 v0.1 冻结脚本（不随包）；
  `repair.py` 读 `ZJNOTE_PROJECT_ROOT`。

## labs-recommend

- **入口**：`profile.upsert/list_entries/effective/infer_from_activity`；`classics.*`；`fetch.*`（需网络）；
  `rank.run_daily(settings, limit=, use_web=)` / `history` / `get_run` / `due_info` / `backfill_from_files`。
- **契约**：`run_daily(use_web=False)` 只在库内候选上排序（不联网）；排序结果带**可解释分解**（关键词/门类/新鲜度各占多少）。
- **边界（v1.45.1 起）**：去重窗口读**调用方传入的 settings**（不再用进程全局，报告与实际同源）；
  `evidence.source` 按真实来源写（`OpenAlex` / `OpenAlex(cache)` / `Crossref` / `Semantic Scholar` / `anchor_list`）；
  UA 与 `mailto` 走 `core.identity`（默认值不变，可用 `recommend.contact_email` / `recommend.user_agent` 覆盖）；
  arXiv `published` 按 **UTC** 解析、年份过滤用 UTC（评分不再随机器时区漂移）；
  默认配置深拷贝（改 `settings.raw` 不再污染模块级默认）。`fetch`/`classics` 仍需网络。

## 全局错误语义约定（跨仓一致）

| 场景 | 约定 |
|---|---|
| 配置/数据坏了 | **显式抛**（`RuntimeError`/`ValueError`），不静默降级 |
| 外部服务失败 | 抛带状态的结构化错误（`LLMError(status=)`, `BudgetExceeded`），消息含可定位信息 |
| 可选能力缺失 | **不抛**：`try/except ImportError` + 有意义的退化（如 `ocr_available()=False`） |
| 空输入 | 短路返回（不消耗 token/不写盘），并在返回值里标明 |
| 写盘 | 真源一律原子写（`files.atomic_write*`，v1.45.0 起 6 处已统一；缓存类写不强制 fsync） |
