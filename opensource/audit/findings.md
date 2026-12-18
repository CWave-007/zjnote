# 拆分过程中发现的既有缺陷（本轮**只登记，不修改**）

第四十六轮的口径是"除启动链路外不动已有代码"，所以下面这些主仓缺陷在本轮**只做定位与复现**，
不在本轮修（改它们属于业务行为变更，应当单独一轮做，并各自配测试）。
它们被独立核算暴露出来的方式：每个子仓的契约测试都要求"喂真实输入 → 断言可判定输出"，
走一遍就必然会撞上这些"平时被系统环境掩盖"的问题。

- 复现环境：主仓 `zjnote` v1.44.28 + 生成后的 `labs-*` 快照（两者行号相同，除生成器的导入改写）。
- 状态列：`已复现` = 拆分时实测过；`静态确认` = 读代码即可判定（无需运行）。
- 若要修，建议顺序按"数据一致性 > 静默失败 > 体验"。

## 高（会造成数据不一致或静默错误）

| 编号 | 位置 | 现象 | 影响 | 状态 / 本轮处置 |
|---|---|---|---|---|
| **F-01** | `zjnote/ingest/taxonomy.py:36-75`（崩在 `:55`） | 没有 `PyYAML` 时走 `_mini_parse()` 兜底，其正则匹配 `^slug:`，而数据行是 `- slug:` → `val("slug")` 返回 `None`，随后 `.strip()` 抛 `AttributeError` | 干净环境（无 yaml）里 `load()` 直接崩；即便不崩，兜底也丢光 keywords/arxiv_cats，`classify()` 会静默恒返 `unclassified` | 已复现（子代理置 `sys.modules['yaml']=None`）。**处置：把 `PyYAML` 在 `repos.yml` 里改成硬依赖**，并在 `labs-taxonomy` 契约里加"每个方向必须带 keywords"的断言挡住静默退化 |
| **F-04** | `zjnote/ingest/relocate.py:97-104, 136-142, 166-176` | `move_paper()` 先 rename 目录、再更新索引；索引已 commit 后若"迁移后 `pdf_path` 不存在"校验失败，`_rollback()` **只把目录 rename 回去**，不回滚 DB/meta | DB 仍指向新 `doc_id`/新 `pdf_path`，文献打不开；正是 docstring 声称已修的那类事故 | 已复现（`{'ok': False, 'error': '迁移后 pdf_path 不存在（已回滚）', 'rolled_back': True}`，但库里已改）。本轮不改 |
| **F-07** | `zjnote/ingest/classify.py:203` → `labs_taxonomy/relocate.py:173` | 迁移后强制要求 `paper.pdf` 存在 | **只有元数据+笔记、没有 PDF 的库**手动跨方向改分类必然失败并触发上面的半套回滚 | 已复现。对"纯文献库"用户是硬伤；本轮不改 |
| **F-10** | `zjnote/survey/compile.py:212`（全文件只 `import re`） | `time.sleep(2.0 * (_try + 1))` 但**没有 `import time`** | "database is locked" 重试路径直接 `NameError`，重试逻辑等于失效 | 静态确认（`:10-14` 只有 re/dataclass/config/llm）。本轮不改 |
| **F-12** | `zjnote/ingest/classify.py:175, 287`、`zjnote/collect.py:200` | 直接 `meta_path.write_text(...)` 写真源 `meta.json` | 并发/掉电会留半截 JSON；而 `labs_core.files` 已有 `atomic_write_json` | 静态确认。本轮不改 |
| **F-14** | `zjnote/survey/runs.py:725-731` | `delete_run()` 对 DB 里记录的 `row["path"]` 直接 `unlink()`，不校验是否在库根内 | 迁库/复制 DB 后可能删到库外文件 | 静态确认。本轮不改 |

## 中（静默降级 / 可观测性缺口 / 隐藏外部依赖）

| 编号 | 位置 | 现象 | 影响 | 状态 / 本轮处置 |
|---|---|---|---|---|
| **F-02** | `zjnote/llm/client.py:285-286` | `breaker_check()` 在 `chat()` 的 `try/except` **之外** | 被熔断拒绝的那次调用**不写 `llm_calls`**（实测：超时 1 行 + 熔断 0 行），用户查库看不到"被跳过"，与同文件"失败必须落库"的初衷冲突 | 已复现。契约测试按实况断言并注明原因 |
| **F-09** | `zjnote/survey/compare.py:277-281`、`merge.py:52-54`、`batch.py:36-38` | `use_llm=False` / `create_llm=True` 的"纯逻辑"路径仍会**无条件构造 `LLM(settings)`** | 无密钥/无网络环境下，号称不需要模型的路径也会失败；独立开源时这是最容易被误判成"包坏了"的点 | 已复现。契约测试改为注入假 llm 绕过 |
| **F-03** | `zjnote/llm/prompts.py:353` | 模板注册用 `k.isupper()` 抓模块级全大写名，`PROMPT_VERSION`（也是全大写 str）被当成模板 | `prompts.get("PROMPT_VERSION")` 返回版本号字符串而不报错；拼错模板名时可能拿到不相干内容 | 已复现。**故意不写进契约**（避免把错误行为固化成契约） |
| **F-05** | `labs_core/config.py`（本轮补丁：库根回落 `Path.cwd()`）+ `zjnote/config.py:445` | `api_key_ref="secret:<profile>"` 读 `<库根>/secrets.json`；独立安装未设 `ZJNOTE_HOME` 时库根=cwd | 设置页写的 key 解析不到 → `ProviderError: 缺少密钥`；而回落路径先读 `<PROFILE>_API_KEY` 环境变量，容易掩盖问题 | 设计取舍（主仓行为不变）。已在 `contracts/README.md` 与包内 README 明确要求设 `ZJNOTE_HOME` |
| **F-06** | `zjnote/llm/client.py:272` | `int(timeout or 0) or route.timeout_s or 300` | 传 `timeout=0.5` 会被截成 0 → 落成 **300 秒**：想快速失败的场景反而等 5 分钟 | 已复现。本轮不改 |
| **F-08** | `zjnote/ingest/taxonomy.py:130, 174-183` | `_norm()` 删掉全部空白后做裸子串匹配 | `classify("Database indexing")` → `me.battery`（关键词 `sei` 落在 `"databasei ndexing"`），`classify("packaging")` → `proc.defect` | 已复现。契约只锁"明显命中/空泛弃权"，不锁这类误判 |
| **F-13** | `zjnote/survey/triggers.py:25-34` + `legacy.py:87` | `_days_since()` 解析失败回落 `1e9`，而 run 的 `created_at` 被写成 `sha@date`（非时间戳） | 建议文案实测"距上次版本已 **1000000000** 天（阈值 90）" | 已复现。本轮不改 |
| **F-15** | `zjnote/survey/legacy.py:56-58` | `conn = conn or store.connect(...)` 之后 `store.migrate()` 在 `try` 之外 | 迁移抛错时自开的连接泄漏 | 静态确认。本轮不改 |
| **F-17** | `zjnote/llm/providers.py:54-57` + `client.py:410` | 配置里 `models` 写成 list 时能力表返回 `{}` | `json_mode` 永不降级、`max_tokens` 恒走 3000 兜底 → 上游不支持 `response_format` 时返回 400 而不是静默降级 | 已复现（第 44 轮回归事故同源）。本轮不改 |

## 低（体验/命名/边界）

| 编号 | 位置 | 现象 | 状态 |
|---|---|---|---|
| **F-11** | `zjnote/survey/outline_store.py:49-51` | 快照文件名只到秒（`%Y%m%dT%H%M%S`）→ 同一秒两次 save 覆盖前一份，与"历史可追溯"冲突 | 已复现 |
| **F-16** | `zjnote/llm/cache.py:70-71` | 缓存命中时把 `_cached`/`_key` 注入 payload，`Result.raw` 混入内部键 | 静态确认（契约测试断言 `usage` 而非 raw 全等） |
| **F-18** | `zjnote/llm/client.py:34` | `_BREAKER` 是**进程级全局**，不按 settings/库根隔离 | 已复现（测试间必须手动 `breaker_clear()`） |
| **F-19** | `zjnote/core/meminfo.py:26-50` | `REGISTRY` 里硬编码跨仓模块路径；子仓单独安装时这些条目永不命中 | 由生成器排除（不随子仓发布） |

## 本轮**因此改掉**的东西（与上面区分开）

只改"发布面"，不改业务行为：

1. `repos.yml`：`PyYAML` 由可选改**必需**（F-01 的直接处置）。
2. `repos.yml`：`labs-taxonomy` 的随包数据与 `TAXO_PATH` 补丁（独立安装必需）。
3. `repos.yml`：`labs-core` 的库根回落补丁（独立安装必需，代价是 F-05）。
4. `repos.yml`：`labs-reading` 排除 `batch.py`、`labs-core` 排除 `meminfo.py`（属产品壳/整机诊断）。
5. `contracts/_fixtures.py`：新增合成 PDF 的 `sizes/gaps`、`DEMO_PAGE`、`seed_pdf`、`seed_page_layout`。
6. `build_offline.py`：离线包补 `pip` 引导轮子（否则 `No module named pip`）。

## 给下一轮的建议顺序

1. **F-04 + F-07 + F-12**（同一个事务面：迁移/回滚/原子写）——一次改完并补"失败即全撤销"测试。
2. **F-01 + F-08**（分类质量）——兜底解析重写 + 关键词边界匹配（`\b` 或分词），并加"误判回归集"。
3. **F-09 + F-17**（隐藏依赖与降级）——`llm` 参数改为必传/可注入；`models` list 形态补齐能力表。
4. **F-10 + F-14 + F-15**（几行就能修的安全/健壮性问题）。
5. **F-02 + F-11 + F-13 + F-16 + F-18**（可观测性与命名陷阱）。

---

## 第四十七轮处置结果（v1.45.0）

| 编号 | 状态 | 版本/证据 |
|---|---|---|
| F-01 无 yaml 兜底解析崩 | **已修** | v1.45.0：`_mini_parse` 重写，与 `yaml.safe_load` 在真实 112 KB 树上**逐字段相等**；无 yaml 时 `classify` 结果与有 yaml 逐项相同（`test_classify_without_yaml_matches_with_yaml`） |
| F-02 熔断命中不留痕 | **已修** | v1.45.0：命中先落一行 `llm_calls`（tokens=0、error 以 `breaker:` 开头）；`today_calls` 不计入熔断行（`budget._row_since` 用 `NOT LIKE 'breaker:%'`），成本页语义不变 |
| F-03 `PROMPT_VERSION` 被当模板 | **已修** | v1.45.0：模板集合排除该常量；3 条模板版本号黄金值不变 |
| F-04 搬移失败只回滚目录 | **已修** | v1.45.0：目录 + meta 逐字节 + 侧车目录 + **索引反向迁移**；撤不掉时 `rolled_back:false` 并写明需人工修复 |
| F-05 独立安装 cwd 依赖 | **保持（文档化）** | 主仓行为未改；`opensource/contracts/README.md` 与 `labs-core` README 明确要求设 `ZJNOTE_HOME` |
| F-06 亚秒超时被吞成 300s | **已修** | v1.45.0：`timeout` 按 float 解析，`0.5` 真生效（真 TCP 黑洞实测 <15 s 失败） |
| F-07 无 PDF 不能跨方向搬 | **已修** | v1.45.0：判据改为"有 meta.json 即可 + 仅当**迁移前**声明了 pdf 才要求存在"；`_db_move` 不再凭空写 `pdf_path` |
| F-08 短词跨词误命中 | **已修（默认零变化）** | v1.45.0：`explain=True` 给命中明细/警告，`ZJNOTE_CLASSIFY_STRICT=1` 才启用严格匹配；S2 快照 1460 篇**逐篇不变** |
| F-09 隐藏构造 LLM | **已修** | v1.45.0：`LazyLLM` 惰性构造；`compare/batch/merge` 无密钥时 `use_llm=False` 可跑 |
| F-10 `compile.py` 缺 `import time` | **已修** | v1.45.0：补 import；locked 重试路径实测退避 2s/4s 后成功 |
| F-11 快照同秒覆盖 | **已修** | v1.45.0：秒+毫秒(+序号)，字典序=时间序，同秒两次 save 得两份 |
| F-12 真源 meta 非原子写 | **已修** | v1.45.0：6 处改走 `files.atomic_write_json(indent=…, newline=…)`，**字节与旧实现相同** |
| F-13 `created_at="sha@date"` → 1e9 天 | **已修** | v1.45.0：新行写真实时间戳（旧值另存 `legacy_stamp`）；解析失败返回 `None` 并提示"无法判定" |
| F-14 `delete_run` 越界 unlink | **已修** | v1.45.0：删前校验在 `notes_dir`/`data_dir` 内，越界拒绝且不删 DB 行 |
| F-15 legacy 连接泄漏 | **已修** | v1.45.0：`migrate` 移入 `try`，异常路径关闭自建连接 |
| F-16 `Result.raw` 混入内部键 | **已修** | v1.45.0：`Cache.get` 契约不变（`_cached/_key` 仍在），只在 `client.chat` 构造 `Result.raw` 时剔除 |
| F-17 `models` list 能力表为空 | **已修** | v1.45.0：`providers.model_names` 支持 dict/list；`json_mode` 遇 400+`response_format` 降级重试一次 |
| F-18 熔断全局不隔离 | **已修** | v1.45.0：键改为 `(库根, profile, model, task)`；`breaker_clear()` 语义不变 |
| F-19 登记表硬编码跨仓路径 | **已修** | v1.45.0：14 个模块就地声明 `CACHES`，`meminfo.registry()` 懒拼接；20 条顺序与内容**逐条不变** |
| F-20 去重窗口读全局 settings | **已修** | **v1.45.1**：`_seen_recent(conn, days, settings=)`，`run_daily` 传自己的 settings —— 报告里的 `suppress_days` 与实际过滤窗口同源 |
| F-21 `classics` 放宽分支死代码 | **已修** | v1.45.0：`_map_work` 抽函数、放宽分支真的降门槛重查；`qa W71` 通过 |
| F-22 arXiv 明文 http | **已修** | v1.45.0：改 https |
| F-23 `evidence.source` 写死 OpenAlex | **已修** | v1.45.0：按实际来源（含 `OpenAlex(cache)`/`anchor_list`） |
| F-24 UA/mailto 写死 | **已修** | **v1.45.1**：新增 `core/identity.py`（`user_agent()/contact_email()`），三个模块统一走它；默认值与历史一致，可用 `recommend.contact_email` / `recommend.user_agent` 覆盖；版本号自动跟随 |
| F-25 时区依赖 | **已修** | **v1.45.1**：arXiv `published` 按 UTC 解析、年份过滤用 UTC 年；评分不再随机器时区漂移（S6 快照在四位小数精度下**零变化**） |
| F-27 `raw["recommend"]` 别名污染 | **已修** | v1.45.0：8 组默认配置 `deepcopy` |

---

## v1.45.1 收口（把第四十七轮的尾巴清干净）

| 尾巴 | 处置 |
|---|---|
| F-20 / F-24 / F-25 未修 | **已修**（见上表），并各配契约/回归测试 |
| `PyYAML` 曾因 F-01 被临时改成硬依赖 | F-01 修好后回到**可选**；`labs-taxonomy` 契约测试新增"无 yaml 与有 yaml 分类逐字相同" |
| 文档里"8 个子仓"、"bibverify 拆不动"、契约边界仍写着旧缺陷 | 全部更新为 v1.45.1 的实况（`opensource/README.md`、`RELEASE-PIPELINE.md`、`contracts/README.md`、`audit/acceptance.md`） |
| `qa tasks`/`qa tails` 未跑完 | 改在**空闲时**对真实库根重跑（沙箱跑会因缺侧车让 W35 变成 0/0 假红） |
| 旧产物堆积（v1.44.28 离线包与解压目录、`_vcr`、沙箱、已合并分支） | 清理，只留 v1.45.1 的 zip 与必要的取证文件 |
