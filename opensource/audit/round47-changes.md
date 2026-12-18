# 第四十七轮 · 变更台账（B 类差异逐条举证）

A 类 = 正常路径必须逐字节相同（由 `tests/golden/round47` 九类快照 + 127 页指纹把关）。
B 类 = 允许变化，但必须在这里逐条写清"谁变了 / 变成什么 / 为什么这是修复"。

基线与门禁：
- 基线：`tests/golden/round47/`（`MANIFEST.json` 记录九类 digest；两次独立取数完全一致）
- 每批必过：G1 `pytest`（≥479）· G2 `round47_snapshot.py --check`（九类一致）·
  G3 `fingerprint.py`（127/127 与 `9a9d1f61…` 相同）· G4 `build_repos.py --check` ·
  G5 `bench_round47.py --check`（≤ +10%）

---

## 批 1（`r47-b1`）：纯缺陷，正常路径零影响

| ID | 改动 | 类 | 变化（实测） | 证据 |
|---|---|---|---|---|
| F-10 | `survey/compile.py` 补 `import time` | A | 无（locked 重试路径从 NameError 变为可用） | `test_compile_retry_actually_sleeps_and_recovers`、`test_compile_retry_gives_up_after_three_and_records_problem`；G2 九类一致 |
| F-15 | `survey/legacy.py`：`store.migrate()` 移入 `try` | A | 无（异常路径不再泄漏自建连接） | `test_register_closes_owned_conn_when_migrate_fails`、`test_register_does_not_close_caller_conn` |
| F-11 | `survey/outline_store.py`：快照名 = 秒+毫秒(+序号) | A | 仅**新**快照文件名变长；`save()` 返回结构不变；旧文件仍可读 | `test_outline_store_same_second_keeps_two_snapshots`、`test_outline_snapshot_names_are_time_ordered`、`test_outline_latest_is_the_last_saved` |
| F-03 | `llm/prompts.py`：模板集合排除 `PROMPT_VERSION` | A | 真实模板的集合/内容/哈希**逐字不变**（3 条黄金版本号钉死）；`get("PROMPT_VERSION")` 现在按"未知模板"抛 KeyError | `test_prompt_templates_exclude_version_constant`、`test_prompt_versions_unchanged[3]`、`test_unknown_prompt_still_raises_keyerror` |
| F-16 | `llm/client.py`：命中缓存时 `Result.raw` 只保留上游 payload（`Cache.get()` 的 `_cached`/`_key` 契约**保持不变**） | A | `Result.raw` 少了两个内部键（原本不该出现在"上游原始响应"里）；缓存层契约不变 | `test_cache_layer_contract_keeps_internal_marks`、`test_result_raw_is_clean_on_cache_hit`；`tests/test_notes_cache_survey.py`（既有 460 之一）仍全绿 —— 这条是"改法收窄"的直接证据 |
| F-06 | `llm/client.py`：timeout 按 float 解析，仅在 ≤0 时回落 | A | `timeout=180`（默认）→180；`None/0`→300；`0.5`→**0.5**（旧实现是 300） | `test_subsecond_timeout_is_honored`（真 TCP 黑洞，<15 s 失败）、`test_default_timeout_unchanged` |

### 批 1 期间被拦下的低级问题（都属于"差点埋雷"）

1. **F-16 第一版改错了层**：直接把 `_cached`/`_key` 从 `Cache.get()` 去掉 → `tests/test_notes_cache_survey.py::test_cache_roundtrip_and_purge` 立刻 KeyError。
   处置：恢复缓存层契约，改在 `client.chat` 构造 `Result.raw` 处剔除内部键。**既有断言一条未改**。
2. **快照器 `--check` 会覆盖基线**（`--out` 默认指 GOLDEN）→ 一次红会被"自愈"成绿。
   处置：`--check` 一律写 `/tmp/zjnote-r47/check-out`；并用 `git status tests/golden` 验证基线未被改写。
3. **快照对进程环境敏感**：`/api/v1/settings` 的 `env_key` 随 `FAKE_KEY` 存在与否变化 → pytest 内跑必红。
   处置：快照前清除密钥类环境变量（`*_API_KEY`/`*_KEY`），快照从此与 shell 无关。
4. **测试自身的三个坑**（不是产品问题）：手工造的缓存 key 与 `chat()` 实际 key 不一致；假的 `_request` 返回内部 `Result` 形状而非上游 `choices` 形状；熔断是进程级全局导致相邻用例互相影响 —— 均已按真实契约修正。

---

## 批 2（`r47-b2`）：一致性与事务（只在失败/纯元数据场景变化）

| ID | 改动 | 类 | 变化（实测） | 证据 |
|---|---|---|---|---|
| F-12 | `core/files.atomic_write_json` 增加 `indent`/`newline`（默认值 = 旧行为）；6 处真源写盘（`collect.meta.tags`、`classify` 自动/手动、`authors`、`rehome` 侧车/meta）改走原子写 | A | **内容逐字节不变**（`indent=2/1`、无末尾换行，与旧 `write_text(json.dumps(...))` 完全一致）；只多了 tmp+`os.replace` | `test_atomic_write_json_is_byte_identical_and_cleans_up`、`test_atomic_write_json_leaves_old_file_on_failure`；G2 九类一致 |
| F-14 | `survey/runs.delete_run`：删文件前校验 `resolve()` 落在 `notes_dir`/`data_dir` 内，越界**拒绝且不删 DB 行** | B | 仅越界场景：从"删库外文件"→"拒绝 + `refused:true`"；库内正常删除不变 | `test_delete_run_refuses_path_outside_library`、`test_delete_run_removes_inside_path` |
| F-04 | `relocate.move_paper` 回滚改为**全撤**：侧车目录 + meta 逐字节还原（改动前先留 `orig_meta` 字节）+ 目录 + **索引反向 `_db_move`**；任一步撤不掉则 `rolled_back:false` 并写明"需人工修复（DB 仍指向 X）" | B | 成功路径**落盘顺序与产物不变**（仅把后置校验前移到"改侧车内容"之前）；失败路径从"半套"→"全撤" | `test_move_paper_success_is_consistent`、`test_move_paper_postcheck_failure_restores_db`（断言 DB 回到旧 doc_id + meta 字节相同）；既有 `tests/test_round45_move_rollback.py` 4 条全绿 |
| F-07 | 后置校验判据改为：① 必须有 `meta.json`；② **只有迁移前声明了 pdf** 才要求能找到（用 `F.pdf_path` 按 meta 的 `pdf` 字段/glob 判定）；同时 `_db_move` 不再无条件把 `pdf_path` 写成 `<新目录>/paper.pdf`，改为按真实文件写、没有就留空 | B | 纯元数据+笔记的库现在能跨方向搬；声明了 pdf 却缺失仍判失败并全撤；PDF 文献的 `pdf_path` 只会在"实际文件名不叫 paper.pdf"时变得更准确 | `test_move_paper_allows_doc_without_pdf`、`test_move_paper_rejects_declared_missing_pdf` |

### 批 2 期间被拦下的低级问题

1. **F-07 第一版判据读错了时机**：用"迁移后 documents.pdf_path"判断是否声明 PDF —— 但 `_db_move` 会把每篇都写成 `<新目录>/paper.pdf`，于是"无 PDF"的文献永远被判成"声明了 pdf 但缺失"。测试 `test_move_paper_allows_doc_without_pdf` 直接抓住，改为**迁移前**记录声明，并顺带修掉 `_db_move` 里那个"凭空造 pdf_path"的根因。
2. **`_db_move` 里 `pid` 未定义**（我引入的 NameError）→ 既有 `test_move_paper_success` 与 `test_move_paper_rewrites_sidecar_doc_id` 立刻红。已修，并证明"既有 460 条是真护栏"。
5. **性能护栏本身被换掉了一项**：`retrieve`（24 条 query）在 9p 上遇到 CJK 兜底时是全表扫描，实测同一命令 28 s ↔ >5 min（页缓存冷暖决定），做不出稳定基线。
   处置：bench 改为 `import_app / classify / cite` 三项（都是 CPU 定长路径），检索**结果**正确性仍由 S4 快照把关；批 0/批 1 曾用 4 项版本且均通过（×1.00）。

---

## 批 3（`r47-b3`）：LLM 层（只在缺失密钥/失败路径变化）

| ID | 改动 | 类 | 变化（实测） | 证据 |
|---|---|---|---|---|
| F-02 | `llm/client.chat`：熔断命中时先 `budget.record(ok=0, tokens=0, error="breaker: …")` 再抛 | B | `llm_calls` **多一行**零 token 的失败记录（不影响 spend 聚合、不影响熔断计时） | `test_breaker_rejection_is_recorded`（第 2 次调用的错误以 `breaker:` 开头且上游调用次数仍为 1） |
| F-18 | `llm/client`：熔断键从 `"profile|model|task"` 改为 `(库根, profile, model, task)`；`breaker_check/record/clear` 签名不变 | B | 多库/副本库互不污染；单库行为不变；`breaker_clear()` 仍清空全部 | `test_breaker_is_scoped_per_library`；既有 `test_round45_e4.py` 12 条全绿 |
| F-09 | 新增 `LazyLLM`（首次真正调用才构造 `LLM`）；`survey.compare.generate_candidates`、`survey.batch`、`survey.merge.propose` 改用它 | B | 有密钥时行为逐字相同（属性/`with`/`close` 全透传）；**没有密钥**时 `use_llm=False` / 不需要大纲的路径从"入口抛 ProviderError"变为"正常返回骨架" | `test_lazy_llm_does_not_construct_until_used`、`test_compare_use_llm_false_works_without_key`；`ingest.import_`（整篇翻译）与 `ingest.notes_gen` 仍用真 `LLM`（它们**必然**要用模型，惰性只会把错误推迟，无收益） |
| F-17 | ① `providers.model_names` 支持 `models` 为 dict/list；② `chat` 在 `json_mode=True` 且上游 **400 且报文含 `response_format`** 时去掉 json 重试一次 | A/B | ①零行为变化（只多一个查询函数）；②仅在"上游不支持 response_format"这一失败路径多一次重试并成功；其它 400 不重试 | `test_model_names_supports_list_and_dict`、`test_json_mode_degrades_on_400_response_format`、`test_other_400_does_not_retry` |

> 备注（F-17c）：`max_tokens` 的兜底**已经**优先读 `route.max_tokens`（旧代码如此），
> 只有"路由没写且能力表未知"时才落 3000 —— 这与第四十六轮的判断一致，本轮不动它，避免无谓变更。

---

## 批 4（`r47-b4`）：分类兜底与短词误判（**默认路径零变化**）

| ID | 改动 | 类 | 变化（实测） | 证据 |
|---|---|---|---|---|
| F-01 | 重写 `ingest/taxonomy._mini_parse`（换行感知的 flow 列表 + 引号/注释/标量类型），辅助函数统一 `_yaml_*` 前缀 | A | 有 PyYAML 时该函数**根本不被调用**；无 yaml 时从 AttributeError/静默丢关键词 → 完整树 | `test_mini_parse_equals_yaml_on_real_taxonomy`（真实 112 KB 文件与 `yaml.safe_load` **0 差异**）、`test_mini_parse_edge_cases`、`test_load_without_yaml_gives_full_tree`、`test_classify_without_yaml_matches_with_yaml`（无 yaml 与有 yaml 的 topic/置信度**逐项相同**） |
| F-08 | ① `_hits_weighted` 增加可选 `explain` 通道与 `strict` 参数；②`classify(explain=True)` 追加 `explain/strict/warnings`（**默认不追加**）；③短 ASCII 词跨词命中进 `meta.tax.warnings` 与入库诊断（软缺陷）；④新增 `ZJNOTE_CLASSIFY_STRICT=1` 严格模式（默认关） | A（默认） | **默认分类结果逐篇不变**（S2 快照 1460 篇零差异）；只有显式 `explain=True` 才多三个键；严格模式是**用户显式选择** | `test_classify_default_unchanged_for_known_false_positive`（`Database indexing` 仍 `me.battery` 0.476）、`test_explain_flags_crossed_short_keyword`（指出 `sei`）、`test_explain_keys_absent_by_default`、`test_strict_mode_fixes_short_keyword_false_positive`（严格下 → `db.query`）、`test_ingest_diagnosis_surfaces_tax_warnings` |

### 严格模式实测对照（这就是第四十六轮测出的 139 篇影响面的来源）

| 标题 | 默认 | 严格 | 诊断 |
|---|---|---|---|
| `Database indexing` | `me.battery` 0.476（**误判**） | `db.query` | 警告 `sei` 跨词 |
| `packaging` | `proc.defect` 0.5 | `proc.defect` | 警告 `ack` 跨词（结论未变） |
| `PagedAttention for LLM Serving` | `ml.serving` 0.748 | `ml.serving` | 无警告（`llm` 是整词） |

### 批 4 期间被拦下的低级问题

1. **严格开关被写进热路径**：第一版在 `_hits_weighted` 里每词读一次 `os.environ` —— 每篇 ~1200 次，
   `classify` 60 篇从 0.36 s 掉到 0.72 s。改为 `classify` 每篇只读一次、往下传 `strict`。
2. **性能护栏被"页缓存状态"骗了一次**：批 4 的 G5 报 `import_app ×1.16 / classify ×1.25`。
   用 `git stash` 回到批 3 代码复测 → import 同样 ~2.0 s，证明是**环境**（连续 1.5 GB 快照复制
   把 `/mnt/e` 页缓存冲掉），不是回归。处置：bench 增加**预热一次**再计时，并在当前状态下重取基线。
   （这也解释了批 2 为何要砍掉 `retrieve` 项。）

---

## 批 5（`r47-b5`）：结构化 —— 更清晰、更独立（输出逐字一致）

| ID | 改动 | 类 | 变化（实测） | 证据 |
|---|---|---|---|---|
| F-19 | 14 个模块就地声明 `CACHES = [(模块, 属性, 说明), …]`；`core/meminfo` 改为**懒拼接**（`registry()` / 兼容函数 `REGISTRY()`），新增 `register_caches()` 供第三方登记 | A | `report()` 的 20 条登记项**顺序与内容逐条不变**；`import zjnote.core.meminfo` 不再顺带把 reading/rag/survey 拉进来 | `test_meminfo_registry_matches_old_table`、`test_meminfo_does_not_import_reading_at_import_time`；S7c 快照一致 |
| D1 | 抽出 `zjnote/ingest/arxivmeta.py`（`parse_arxiv_api` / `parse_arxiv_abs_html` / `_year_of`，函数体逐字搬移）；`import_` 改为转发导入，`bibverify` 直接用它 | A | 解析结果逐字相同；**打断 `bibverify ↔ import_` 双向依赖** → 新增第 9 个子仓 `labs-bibverify` | `test_arxivmeta_matches_import_facade`、`test_bibverify_no_longer_imports_import_module`；9 仓独立验收全过 |
| D1b | `ingest/authors.py` 删除指向 **从未存在过** 的模块 `authors_llm` 的死分支 | A | 该分支永远是 ImportError→pass，删掉行为逐字不变；换来"不再声明对 ingest 包的整体依赖" | 同上 |
| F-21 | `recommend/classics.search_openalex`：把 work→候选的映射抽成 `_map_work()`（**逐字保留**旧取字段顺序），放宽分支改为真的降门槛重查 | B | 正常路径逐字不变；0 命中且门槛>20 时从"NameError 被吞"变为"重查成功并标 `_min_cites_used`" | `test_f21_openalex_broaden_branch_actually_works`；`qa W71` 门禁通过（1 个真经典被选中） |
| F-22 | `recommend/fetch.ARXIV_API` 改 `https://` | B | 只换传输协议；解析逻辑不变 | `test_f22_arxiv_api_is_https` |
| F-23 | `classics`：`evidence.source` 按**实际来源**写（OpenAlex / OpenAlex(cache) / Crossref / Semantic Scholar / anchor_list） | B | 只有 `source` 字段的值变准（缓存/锚点不再冒充实时 OpenAlex） | `test_f23_evidence_source_reflects_real_source`；`qa W71` 的"降级必须 `anchor_list`"一条本来就这么要求 |
| F-27 | `config.load_settings` 对 8 组默认配置 `deepcopy` | A | 配置值完全相同；调用方原地改 `settings.raw` 不再污染模块级默认 | `test_f27_defaults_are_deep_copied` |

### 批 5 期间被拦下的低级问题

1. **F-21 第一版把映射重写"更漂亮"了**：我用 `display_name` 取标题、丢掉 `ARXIV_DOI_RE`/`locations` 的 arXiv 号提取 → `qa W71` 立刻红（"经典候选没被选中"）。原因是门禁的离线桩用 `title` 字段。处置：`_map_work` **逐字还原**旧取字段逻辑（这正是"既有测试是真护栏"的又一次证明）。
2. **新仓依赖门抓到一个隐形依赖**：`authors.py` 里那句 `from zjnote.ingest import authors_llm` 让 `labs-bibverify` 的实际依赖多出整个 `labs-ingest`。查证 `authors_llm` 从未存在过 → 删死分支（行为不变），依赖降到 `core`（+可选 `reading`）。
3. **约定俗成的"相似度 1.0"是错的**：`title_sim("PagedAttention…","Paged Attention…")` 实测 0.9915（`norm_title` 不拆词）。契约测试按实测改，而不是按直觉放宽。
