# 变更日志（CHANGELOG）

格式：`## vX.Y.Z — YYYY-MM-DD`；只记**用户可感知**的变化与重要修复。

## v1.54.0 — 2026-12-18（综述主路径丝滑 + 内容可靠性 + 用户侧全功能验收 + 发布预备；发布候选，待 A/B 逐轴与用户签字）

> 基线 v1.53.11（冻结）；用户批准 D1–D8；最终验收结论见 `docs/` v1.54.0 验收报告（**未通过前不发布**）。

- **综述主路径（R1）**：默认切片改为"上次使用 → 我的分类（篇数最多）→ 任一分类"，不再默认 828 篇 tax；切片 >60 篇提供"抽样 60 / 全部 N 篇（慢/贵）"范围选择，大纲 scope 与材料/提示词/允许集合/成文范围/UI 全部一致；服务端 `sanitize_outline`（未知 key/重复/leads/越界/空组/>8 组）+ 自动重生成 ≤2 + 确定性兜底，无效稿只归档不覆盖有效稿；前后端单一校验真源、编译前预检（无效大纲 400，不再入队后 9–12s 失败）、错误完整可读并可"打开大纲修复"；intro/子主题/outlook 并行（4 线程；子主题 off、intro/outlook 保留 high 110s + off 回退），60 篇 8 组成文 133.5s（旧串行 >6min）；进度阶段/范围/自动骨架/过期徽标（"范围 60/828 篇""自动骨架 · 未使用大纲""基于 7 篇 · 当前 46 篇（已过期 557%）"）；`_SENT` 修复（引用 key 中的 `.` 不再被当句号，v028 类"未编 100%"消除）；`candidate_model` list/dict/str 回归；启动器新增轻量 `/api/v1/ready`（冷启 `--boot` 4s、复用 1s；旧 90s 未就绪→回退前台）。测试：`test_v154_survey_{outline,metrics,candidate}.py`。
- **内容可靠性（R2）**：A2 幽灵文字层污染检测（全库 89/18,295 页触发）+ fitz 单页干净重抽 + 高风险页碎片区域原图卡兜底；`ml.training/2611.11238#p3` 73→22 blocks、5 个不可读可见块→0、正文/题注/公式卡恢复（视觉 P0=0）；A3 表 8 题注拆分 + 整表原样 raw 兜底（全库 1 页命中；Table 8 列关系完整，视觉 P1 消除）；DS p10 题注 `𝑡𝑡` 占位清洗 + 完整题注恢复 + `caption_anchor:junk→caption`（143 块；视觉 P1 消除）；侧车状态语义拆分（translated/partial/no_regions/failed）+ 只读对账（目标 2,108：侧车 2,077/valid 2,076/partial 7/no_regions 32/empty 5/unexplained 0）；`_BLOCKS_CACHE_VERSION` 394→395；干净页 20/20 抽样逐字段不变；新增 29 内容测试 + 既有 layout/table/figure/write-equiv 48 passed/8 skipped。
- **用户侧全功能验收（07:15–08:15，真浏览器 + 真 LLM，3 篇 demo）**：逐视图全按键走查（文献池/阅读器/问答/综述/笔记/推荐/设置/后台任务/导入），发现并修复 10 项真实交互缺陷：AI 能力闸瞬时探活超时误 409（ask/notes/recommend/translate）；问答示例写死无关领域→按当前库动态生成；追问未带 `thread_id` 导致另起新会话 + `askAsync` 30s 误超时；阅读器 Esc 在弹窗打开时误返回文献池；综述「重新载入」回退旧稿；标题确认串带尾随空格时无法删除；Zotero 选文件后按钮仍禁用；批量翻译暂停/撤销要等整篇跑完（逐页 checkpoint）；已暂停任务撤销仍停在 paused；暂停后任务详情不刷新「继续」。全部修复并复测通过；新增 `demo-tour.md`/实测耗时；详见 `docs/internal/v1.54.0/2026-12-18-v1.54.0-用户侧全功能验收-实测与修复.md`。
- **最终验证（08:15–08:50）**：Linux 最终包（final7）全链路 **42/42 PASS / 0 FAIL / 0 SKIP**（真 LLM+浏览器）；Windows 真机（win6，`win-verify -WithLlm`）**39 PASS / 0 FAIL / 3 SKIP**（仅无 Playwright 的浏览器项）；全量 pytest **EXIT=0**（final4 的 17 个失败为 `/tmp` tmpfs 被多次 pytest 临时目录占满导致 ENOSPC 假失败，清理后 clean rerun 通过）；Windows 独立 probe 以默认 `deepseek-official` 路由 37/39（2 项 survey 官方路由超时），以 nanhuinfer 配置的全链路 16 项 LLM 全通过。
- **Demo 展示力（只读视觉审计 8 图 → 修复 → 复验）**：P0 设置页密钥片段回显、推荐空态 90% 空白；P1 综述无版本暴露 `col--demo` 红框/成文首屏"未锚 37.5%"负面表述/问答暴露 `nanhuinfer` 代号；全部修复并复验（5 图 P0/P1 清零，"可作首发门面"）；新增 demo 导览与问答/推荐截图；包内补 `docs/assets/` 与 GitHub 元文件（README 离线图/链接不再断）。P2 残余（`[2][2]` 偶发、阅读器图号叠印/裁切、任务条失败与暂停并存）已登记。
- **开源子仓依赖闭合（发布预备）**：`seed_collections` 从 `ingest` 迁至 `core`（保留 `ingest.seed_collections` 兼容垫片）——原实现使 `labs-rag`/`labs-survey` 反向依赖 `labs-ingest`（`rag/survey → ingest → rag/survey` 循环、未声明上行引用）；迁移后 `opensource/build_repos.py` 9/9 仓契约全绿、`verify_repos.py` 9/9 仓独立安装测试通过。
- **全库 A/B 收口（clean3）**：首扫 18,295 页；两次污染清理（160 sidecar、4 个基线后译文侧车）重扫 6 篇/199 页；2306.14048 10 个图内文字侧车清理误删后从真库原样恢复并重扫（1 篇/49 页；649 vs 基线 754，−105 数据版本漂移，非代码；hover 恢复）；v1.52→v1.54 **7 回退轴**、v1.53.11→v1.54 **11 回退轴**逐项裁决；**27 页视觉 0 P0/P1**；P2 8 类已归因（A 类为污染页清理副作用，含 `payload` 误伤参考 URL 的可修判据 bug；B 类为干净页后处理误判）并登记 v1.54.1 修复计划；待用户签字。详见 `docs/internal/v1.54.0/2026-12-18-v1.54.0-A-B逐轴裁决与视觉抽样.md`。
- **用户验收（2026-12-18 10:30）**：用户确认 v1.54.0 没问题、可以发布；接受 A/B clean3 7+11 回退轴结构裁决与 27 页视觉（0 P0/P1）；P2 8 类与 2306 −105 数据漂移列 v1.54.1。GitHub 发布：`CWave-007/zjnote`（先私有准备，再切公开）。
- **发布准备（D4/D5，全链路通过后执行；Linux 全链路 42/42 PASS 后启动）**：文档 IA（`docs/user/` 6 份新稳定用户文档 + 功能/分类/架构/手册 + `docs/README.md`；旧 `RELEASE-*` 归档 `docs/archive/releases/`；当前内部文档 `docs/internal/v1.54.0/`；`.work/r52/tools`、`notes/` 收敛到 `scripts/internal/`、`docs/internal/notes/`）；README 主页化（demo 截图/GIF/OG、能力/证据/限制/许可/贡献/引用）；`CITATION.cff`、`CODE_OF_CONDUCT.md`、`SUPPORT.md`；许可 unknown 清零（flatbuffers/onnxruntime/rapidocr 上游 LICENSE 原文归档 + PDF.js 6.4.299 LICENSE/package.json；`THIRD-PARTY-NOTICES` 无 unknown/WARN）；`scripts/docs_link_check.py` 接入 CI（60 链接 0 缺失）；`docs/releases/v1.54.0.md` 发布说明。**全库 A/B（v1.52→v1.54）与 Windows 真机复验仍在进行；严格验收/用户批准前不发布**。

## v1.53.11 — 2026-12-16（TOC 分组误标修复 + 综述大纲重复归位 + 译文错误日志归位）

> 状态：v1.53.x 收尾补丁；最终验收见 `docs/2026-12-16-v1.53.11-TOC与综述修复-候选.md`（完成后更新为交付记录）。

- **TOC `_toc_group` 误标（全库 49 页 / 73 卡）**：根因是 `merge_toc_groups` 把正文/数学 `...`、图内 `…………`、任意「空白+数字」行尾当目录证据，且普通页把编号正文/纯数字行/短英文词当目录项。修复：只认「点线引导+行尾页码」强证据（`(?:\.{3,}|…{2,}|·{3,})\s*\d{1,4}$`）；目录页=Contents/目录 标题或 ≥5 条强证据；普通页 ≥2 条强证据且每组至少 1 条；含表/公式页不做普通页合并。106 页定向 A/B：49 误标页 → 0 页/0 卡；TOC 57 页/21 组/可见文本完全不变；代价：49 页可见文本 −14,002、hidden junk +86（拆出的纯数字行暂无表卡承接）。
- **综述大纲跨组重复论文自动归位**：Windows 安静复跑实测模型把同一篇论文放进两个子主题 → `dup_key` 硬校验判死；修复为保留首次出现、后续组删除、空组丢弃、leads 收敛、记 `_deduped`；用户手改仍由校验器报错。
- **译文错误日志写 `settings.data_dir/logs`**（旧实现写安装目录 `zjnote/../data/logs`；Windows 全链路因此污染包根 `data/logs/translate_errors.log`，L5 892→893）；3 处调用传 settings。
- 单测：`tests/test_v15311_toc_groups.py`（6）、`tests/test_v15311_outline_dedupe.py`（4）。
- **全量机制重跑（验收库，v1.53.11）**：`index build --rebuild` 1,524 篇 / 18,295 页 / 86,526 chunks（`index verify --deep` ok；health 1,521 ok/3 unusable）；全量翻译侧车 **3,594/3,594 页（174 docs，failed=0）**；全量图内文字侧车 **2,108/2,108 页（failed=0）**；全库 classify --force（1,523 auto+1 manual；88.58%/99.54%；与实库 0 差异）；综述 E2E（大纲 9s→成文 276.7s→候选+diff 6,721→增量 propose 198.5s/apply 1.5s→回滚/删除）；导入冒烟 5 篇+坏 PDF 拒绝。OOM/重试与 31 页无侧车已登记（报告 §4/§9）。
- **全库 A/B（v1.52.0→v1.53.11-acc，18,295 页；缺失 0；error 11）**：**改善 33 轴 / 回退 7 轴；回退页 779、内容提示 3,946**；TOC 误标 **49→0**；对齐 33,863→27,339（v1.53.10 26,458）、未对齐 138→12、孤立译文 1,070→819、`[无法翻译]`→0、图内 texts 104,570→162,807；回退轴：可见文本 67.70M→62.46M、正文 65.20M→58.30M、可见+公式 65.34M、图卡无侧车 5,196→5,448、empty target 0→5、对齐/比例（.938）仍低于基线；图内侧车页 2,108→2,077。数据快照与基线不同（全量侧车/分类重落位）。
- **A/B 校对视觉（只读子代理）**：**P0=1** — `ml.training/2611.11238#p3`（formula_image_partial）右栏数字墙/乱序词块、公式 (1)–(6)/Figure 3 未落原图卡（formula cards=0），不可回源；同类 `formula_image_partial` 1,209 页待排查；A3 `ml.agent/2611.17320#p17` 表格退化为数字串（P1）；A1 `2204.02311#p39` 页图卡承载为结构性（P2）。另有 DS p10 图注 OCR 占位 `tt`（P1）、图内侧车 31 页丢失、图卡无侧车结构面等。
- **最终验收结论：未通过严格口径**（P0=1 + 7 回退轴 + 779 回退页/3,946 内容提示 + P1 未清 + 无用户批准）；**不建议直接正式发布**，建议 v1.53.12 修 A2 类公式页/表格退化/图注与侧车 31 页后再验收。包/tag 为最终收尾/验收版。
- 包：`zjnote-v1.53.11-offline.zip`（1,080 文件；含 10 份用户/验收文档；sha 见 release `package.sha256`）；tag `v1.53.11`。门禁：Linux 42/42、Windows 39/0/3 PASS、pytest EXIT=0、verify 30/30、audit 0 违规。

## v1.53.10 — 2026-12-16（最终收尾：全链路修复 + 定向侧车重生成 + 全库重扫 + 最终门禁）

> 状态：v1.53.x 收尾版本；最终验收结论见 `docs/2026-12-16-v1.53.10-最终收尾-验收记录.md`。

- **综述 UI 真 bug（v1.53.9 浏览器 E2E 抓到）**：`loadProposals` 只保留 pending ⇒ 点「接受」后重拉时 accepted 被滤掉，`fresh.some(accepted)` 恒假 →「应用已接受的提案」按钮永远禁用；修复为保留 accepted（显示「已接受 · 待应用」），apply 可用；应用后刷新。
- **离线全链路门禁**：`--compile-timeout` 默认 420→600s（保留 high 首轮 180s + off 回退/慢网）；L3 坏 Key 探活失败缓存 10s → 切空正文前等 11s（避免把上一条 401 当空正文）；L5 改在干净解压副本上跑（deps 引导不污染审计对象）。
- **定向侧车重生成脚本**：`full_regen_translations.py`/`full_regen_figures.py` 支持 `--pages-file`/断点续跑/`ZJNOTE_NO_BREAKER=1`；全库 751 回退页中的 103 翻译页定向重生成（图页 162 页单页 1–3min，仅 4 页后中止，登记残余）；全库重扫见下。
- **全库重扫（v1.53.10 冻结代码 vs v1.52.0 基线）**：结果回填到验收记录；全量图内文字侧车（2,108 页，且 5,453 图卡页无侧车）未全跑，列为已登记残余；TOC 49 页、内容提示、P1、P-01 同。
- **全链路首轮（v1.53.9 包）**：38 PASS/4 FAIL；L0/L1/L2/L4-nokey 全过，失败=浏览器两条（超时/UI bug）+ L3 空正文缓存 + L5 包污染（均已修/改干净副本）；v1.53.10 复跑结果回填。
- **离线包全链路 L0–L6：42 PASS / 0 FAIL / 0 SKIP**（`full-chain2`，real-config high）：L4 浏览器综述 UI「生成大纲(27.8s)→编辑保存→按大纲成文(457.5s)→候选→对比」与「提案→接受→应用(1.5s)」全过；L3 坏 Key/空正文/500/断连/切回真 Key 恢复全过；L5 包未污染；L6 JSON+MD 证据。修 3 个真缺陷（接受提案后 apply 永不启用；无版本综述页 404 控制台噪声；fault-injection 探活缓存等待）；`--compile-timeout` 默认 600s。
- **全库分类按最终标准全量重落位**（用户 2026-12-16 要求）：`zjnote ingest classify --force`；1,524 篇/更新 1,523（manual 1 跳过）；808 篇变化：topic 162（失去方向 60、0 新增）、field 94、discipline 80、status 138、仅置信度 606；classified 975→903、pending 107→167、multi 436→448；覆盖率 88.58%/field 99.54%；备份 `backup/pre-reclass/20261216-152537`；`doc_tax.json`/`survey_slices.json`/`survey_outlines.json` 留档；切片 63（+24）/57 stale（既有大纲过期，需按新切片重生成）。全库重扫（A/B）使用隔离副本，不受该重落位影响。
- **Windows 真机**：`win-verify.ps1 -WithLlm` 首轮暴露 deps/密钥传递/包污染；改用独立副本 + 干净包 + `--key-file` 直接跑 `offline_full_chain.py`；结果回填验收记录。
- **全库 A/B（v1.52.0→v1.53.10；18,295 页；missing 0/page_errors 6）**：改善 30 轴/回退 10 轴；改善页 7,104/回退 745/内容提示 3,939；公式 69,600→1,244、误标 62,546→34、数字墙 2,610→38、表内二次卡 48,026→691、残表/缺表卡页 3,250→711、图内泄漏 20,267→1,384；回退：可见文本 67.71M→62.48M、可见+公式原图卡 65.36M、对齐 33,863→26,458、未对齐 138→1,953、对齐比 .965→.908、TOC 误标 49 页、图卡无侧车 +252；P-01 reader 中位 267→1,329ms 未清；**最终验收：未通过严格口径**（详见最终验收报告）。
- **Round 2 复核（19:20–19:55）**：P-01 关闭（伪回退：安静 3 轮 reader 中位 283/207/192ms vs 基线 267ms；同库旧代码 611ms；19:16 的 1,329ms 为扫描收尾负载污染）；分类重落位第二次 `--force` **0 变化**（幂等）；Windows 最终包安静复跑 **35 PASS/4 FAIL/3 SKIP**（figure-ocr 外部超时；大纲跨组重复、包根 `data/logs/translate_errors.log` 为真问题）；**v1.53.11 候选**（未合并/未打包）修 TOC 误标 49→0 页/73→0 卡（106 页定向 A/B；TOC 57 页/21 组/文本零回归；49 页可见文本 −14,002）、大纲重复归位、译文日志归位；full A/B 待批准。
- **门禁**：v1.53.10 全量 pytest **EXIT=0**（`pytest-full3.log`）；v153_verify **30/30**；r48 scripts audit 无违规；全链路 42/42；包 verify；Windows 36/3/3（2 外部慢网 + 1 已修 L5）。

## v1.53.9 — 2026-12-16（离线包全链路复核：种子分类 `col--demo` + L0–L6 发布门禁 + 真 LLM 探针）

> 状态：v1.53.x 关注点 ③（offline.zip 全量复核）实现；**种子/脚本改动需重建 v1.53.9 包后才进最终 zip**
> （当前已构建的 v1.53.7 包不含 `seed-collections.json` 与新脚本）。验收记录见
> `docs/2026-12-16-v1.53.9-离线包全链路验收-实施记录.md`。

- **离线包综述不再空场（机制，不做特例）**：`opensource/offline/demo/seed-collections.json`
  （schema `zjnote-seed-collections/1`）随包为 `library/seed-collections.json`；读侧新增
  `zjnote/ingest/seed_collections.py`，在 **DB `collections` 为空 + 库根有 seed 文件** 时导入一次
  （`index build` / server 启动 / `zjnote survey slices` 同一入口；幂等、只收库内真实存在的论文；
  真实库无该文件零影响；`ZJNOTE_SEED_COLLECTIONS=0` 可停用）。效果：3 篇 demo 组成
  `col--demo`（`演示综述 · 3 篇`），打开包即可在综述页看到切片并走大纲/成文/版本全链路；
  `build_offline.py` 复制并逐 doc_id 校验，`--verify` 纳入硬门。
- **新增全链路发布门禁 `scripts/offline_full_chain.py`**（随包 `scripts/offline_full_chain.py`）：
  `--root <解压包> --with-llm --strict`；L0 包完整性（MANIFEST/法务/无密钥/demo 种子/种子分类/
  发布脚本）/ L1 无 Key 全视图（health、papers、search、**127 页 layout 全量**、渲染、图内 hover
  数据、表格·公式卡、notes、ask 无 Key 优雅 409、`col--demo` 切片与 outline 可用、settings、
  模板 PDF 导入、坏 PDF 拒绝、重启持久化）/ L2 有 Key 全链路（translate、figure OCR、ask、notes、
  综述：生成大纲→保存编辑→成文→版本→diff→候选→提案/应用→回滚/删除）/ L3 故障注入（坏 Key、
  空正文、上游 500+熔断快速失败、连接中断；不落假版本、错误可读、切回真 Key 可恢复）/
  L4 浏览器 E2E（`r53_browser`：无 Key 阅读器表格/公式/图内 hover/译文 + 有 Key 综述 UI）/
  L5 包目录前后指纹一致（库与索引在临时副本跑）/ L6 JSON+Markdown 证据。
  **`--strict` 下 L2/L3 的 LLM 项未执行或失败一律 FAIL（不得 SKIP 冒充通过）**；浏览器在无
  Playwright/助手时显式 SKIP 并点名（`--require-browser` 下 FAIL）。
- **`probe-full.py` 扩展**：`llm.survey-outline` 由「合成 dry 切片」升级为真实 `col--demo` 切片 +
  API 落盘校验；新增 `llm.survey-chain`（临时库起服务 → 真实大纲 → PUT 编辑保存 → 按大纲成文 →
  版本/正文/引用越界校验）；`meta.import-template-pdf` 在种子无模板 PDF 时现场合成等价模板
  （不再 SKIP）；`--with-llm` 下 LLM 段严格。
- **`win-verify.ps1` 新增 `-WithLlm`**（及 `win-full-chain.bat`）：可选调用
  `probe-full.py --with-llm --strict` + `offline_full_chain.py --with-llm --strict --json-out ...`；
  **默认无 Key 自检不变**。
- **全链路实测抓到并修复的真实 UI 缺陷**：综述/问答的任务提交端点（`POST /survey/outline`、
  `/survey/compile`、`/survey/propose`、`/survey/apply`、`/ask`）在服务端入口有 `_cap_gate`
  探活（南湖等慢来源实测 30–40s），而前端 `api.js` 默认超时 30s → 真实 UI 点「生成大纲」「增量提案」
  会误报「请求超时（30 s 未响应）」（浏览器 E2E 实测）。已把上述任务提交端点超时提到 **120s**
  （真正的编译/翻译仍由 `waitJob` 轮询）；错误信息仍实时显示。
- **Linux 实测（v1.53.7 包骨架 + 本工作树新代码/脚本/demo 种子，`--no-key` 轮）**：
  `offline_full_chain.py --no-key` → **24 PASS / 0 FAIL / 15 SKIP（L2/L3 显式 SKIP，非 strict）→ PASS**；
  L0 7/7、L1 13/13（127 页 layout 全量、模板 PDF 导入+坏 PDF 拒绝、重启持久化、`col--demo` 可见）、
  L4 浏览器无 Key PASS、L5 包指纹一致。有 Key 轮：translate/figure-ocr/ask/notes 4 项实测 PASS
  （~21–26s/项，nanhuinfer/DeepSeek-V4.1-Flash）；独立 API 实测大纲 18.1s + 按大纲成文 57.3s
  生成 `col--demo#v001`（score 85.48、引用 39、越界 0）。**完整有 Key 轮（浏览器 UI 全链路 +
  增量提案/应用/回滚/删除 + L3 故障注入）因同机全库侧车重生成占用上游导致超时，待安静窗口复跑**；
  Windows 真机、最终 v1.53.9 包重建/版本号统一待执行。详见实施记录。
- **测试**：`tests/test_v1539_offline_full_chain.py`（31 项：种子分类幂等/条件/停用、demo 库
  `col--demo` 切片、构建器与读侧同判据、`--verify` 种子校验、门禁报告 schema 与 strict 语义、
  PDF/指纹 helper、probe 扩展）；`test_v151_demo.py` / `test_round48_offline_build.py` 回归通过。
- **文档**：`docs/2026-12-16-v1.53.9-离线包全链路验收-实施记录.md`、
  `opensource/offline/README.md`、`opensource/offline/demo/README.md`。

## v1.53.8 — 2026-12-16（分类方法学与标准对齐：GB/T 13745-2009 + 教育部 2022 + arXiv + ACM CCS 2012；不改分类结果）

> 状态：v1.53.x 新增关注 ②（分类方法与出处）交付；最终验收仍待 v1.53.9–v1.53.10。

- **标准映射与出处**：`zjnote/data/taxonomy.yaml` 升 `version: 3`，新增顶层 `standards`（GB/T 13745-2009、教育部《研究生教育学科专业目录（2022年）》、arXiv Category Taxonomy、ACM CCS 2012、参考 ISCED-F 2013/Frascati 2015）与 `mapping_policy`（近似映射、非官方认定）；16 门类/77 一级新增 `mapping`（source/mapping_kind/strength/note）与 `standard_codes`（GB/T/教育部/arXiv/ACM；topic 继承 field；`unclassified`/`general` 不映射；`computing` 标 `mixed`，v1.54 拆树；`civil_env`/`interdisciplinary` 按实标注）。**slug 一个不改、既有分类结果不变**。
- **只读 helper**：`zjnote/ingest/taxonomy.py` 新增 `standards()/standard()/mapping_policy()/standard_codes(slug)/mapping_report()`；`_mini_parse` 兼容新结构（无 PyYAML 兜底与 `yaml.safe_load` 逐字段等价）；**`classify` 公式/权重/阈值/判定未改**（200 条基线逐字一致）。
- **自检**：`scripts/taxonomy_audit.py` 保留原结构判据，新增标准校验（门类 15/15、一级 76/76、topic 继承 176/176、ACM 60 覆盖/17 不适用、代码合法性/名称一致、weak/cross/mixed 必填备注、slug 集合不变）；`scripts/standards_catalog.py` 冻结官方代码/路径目录；`--strict` 通过。
- **评估（如实）**：`scripts/taxonomy_eval.py` 只读 DB 做外部标签基准尝试：库内无 arXiv 主类目列，仅从 title/meta_json 提取到 14/1524 行（有效 12），**降级为 coverage 评估**（全库 topic 覆盖 92.6%、classified+multi 92.6%、pending 7.0%、unclassified 0.4%；arXiv 子集 91.7% vs 非 arXiv 93.3%）；另出 27 条人工可复核 smoke（非 gold）。**人工 gold set（≥300、≥100 双标）另立计划，本版未伪称完成**。
- **文档/UI**：新增 `docs/2026-12-16-v1.53.8-分类方法学与标准对齐.md`（方法/公式/权重/阈值/回退、标准出处表、16+77 映射、限制、gold 计划、文献）与 `docs/2026-12-16-v1.53.8-分类外部标签与覆盖评估.{md,json}`；README 增「分类方法与标准」；使用说明增「分类依据与标准出处」；papers 列表/详情把"置信度"改称「**规则匹配度（非概率，未校准）**」。
- **兼容/未做**：`doc_tax` 表结构不变、无 DB 迁移、不重跑分类、不写库；不拆树；不接 arXiv cats 到主路径（`cats/tldr` 主路径未生效写进方法学限制）；不做标准码 UI 展示（留 v1.54）；`docs/facts.json` 不含分类事实，未改。草稿 `docs/2026-12-16-v1.53.8-分类标准映射方案-draft.md` 保留为方案过程稿（含 177 topic 附录）。
- **测试**：`tests/test_v1538_taxonomy_standards.py` 17 passed；`test_round16.py`、`test_round45_taxonomy.py`、`test_round47_fixes.py` 全绿；`python3 scripts/taxonomy_audit.py --strict` 通过；评估用只读快照，未动真实库。

## v1.53.7 — 2026-12-16（综述可靠性：熔断/超时/大纲集合指纹/候选/瞬态；回归 v1.53.7）

> 状态：v1.53.x 新增关注 ①（综述）修复版本；最终验收仍待 v1.53.8–v1.53.10（分类/离线包/全库）。

- **熔断按 thinking 隔离**：`breaker` 键加入 thinking；high 超时只封 high，`_chat_retry` 的 off 回退不再被 600s 冷却挡住（旧行为：high 一次超时 → 全篇「模型没有任何可用输出」）。
- **保留路由 high，修超时**：survey 编译 high 首轮 `timeout/deadline=180s`（旧 180+重试=239s 才失败）；off 回退 180/240s；实测 7 篇 high intro 181s 超时 → 自动 off 成功（461s 完成）；200 篇（重新生成大纲后）56s；5/5 成文成功。
- **探活不写熔断 + 瞬时不硬拦**：8s 探活超时不再把 `survey_compile(off)` 封 600s；DNS/探活瞬时不 409 硬拦综述任务（放行给任务层）；探活重试 1 次。
- **大纲「旧论文集」误判修复**：新增论文集**集合指纹**（排序 ckey）；`fingerprint` 含 note 长度/added/标题的旧口径不再用于判 stale；`created_at`/`set_fingerprint` 写入大纲实体；outline job 保存后 `register`；stale 自愈可用；缺切片/孤儿大纲 → `missing_slice`；同篇数成员变化给出「成员不同，不是新增论文」原因。
- **候选 bug**：`candidate_model` 兼容 provider.models 为 list（用户/南湖）— 修 `'list' object has no attribute 'get'`；2 候选 96.3s 成功并选用。
- **UI 一致**：「生成新版本」在大纲有效且未过期时走 `compileWithOutline()`（真实浏览器 `__compileProbe.calls=1`，58.4s 生成 `col--moe#v013`）；过期提示在真实 UI 显示。
- **测试**：`tests/test_v1537_survey_reliability.py` 12 passed；`test_round26` + `test_round47_fixes` 合跑 85 passed；真机 E2E 证据 `.work/v153/survey-e2e-*.log`；验收记录 `docs/2026-12-16-v1.53.7-综述可靠性-验收记录.md`。
- **未决**：保留 high 的 180s 首轮等待；high 回退 warning 仍进 problems；增量应用见验收记录；分类/离线包/全库在 v1.53.8–10。

## v1.53.6 — 2026-12-16（公式带/尾黏 P1 收口；最终交付候选）

- **p30 导语尾黏 `(o|q)A_i,clip`**：`_absorb_blocks_into_rects` 增加“正文以公式行结尾”的后缀切分（line_ids 后缀 → figure_text 隐藏）；正文止于 “objective:”，尾黏/□ 清除。
- **p8 (9)/(15) 边缘/卡顶残片**：公式带 y0=group.y0−.004、y1=min(group.y1+.030, 下方 body/heading.y0−.003)、x .085–.94；r0 .2792–.3753、r2 .643–.8862。
- **att p4 下沿**：公式带底边不越过下段正文（.5925–.6274）。
- **p12 “spanning 8 nodes”**：v1.53.5 侧车已含“跨越 8 个节点”（复核，无代码缺陷）。
- **A/B（demo 127 页，v1.52.0 vs v1.53.6）**：改善 23 轴/回退 4 轴、回退页 0；公式 638→1、误标 631→0、数字墙 24→0、图内泄漏 48→0、残表页 20→0、TOC 误标 0、`[无法翻译]` 0；图卡 15→25、公式原图卡 37；对齐比 .794→.924；可见+公式原图卡 340,320→335,442（−1.4%）；对齐绝对 959→929（分母 1207→1003）。
- **视觉**：v1.53.5 shots4 无 P0（p1/p4/p14/p15/q44 PASS）；v1.53.6 复验 **p30/p8/att p4 PASS**（vis1536；无 P0）；p7 hover OCR 重复题注 P1；残余 P1：p7 题注 OCR 重复、q40 混卡、att8 表头/ByteNet、p10 代码句、q44 中文首项同显、p49 自动题注、表 P1、公式原图卡无 hover、`P-01`。
- **全库 A/B（完成 07:19；v1.52.0→v1.53.5-core，18,295 页/1,521 篇；有效 18,269；error 20→24）**：公式 69,562→1,198、误标 62,509→34、数字墙 2,608→35、纯数字卡 52,405→470、数据行 10,741→2,576、表内二次卡 47,994→676、残表页 3,247→698、图内泄漏 20,250→1,380、图卡 10,091→10,474、公式原图卡 7,454（2.87M 字）；改善 23 轴、回退 10 轴；改善页 7,105、回退/混合页 751、内容提示 4,015。**回退轴**：可见文本 67.69M→62.31M（−8.0%）、可见+公式原图卡 65.19M（−3.7%）、有图卡无侧车 5,197→5,451、对齐 33,808→26,175、未对齐 prose 138→2,259、对齐比 .964→.904、TOC 误标 0→73 卡/49 页；根因=全库旧侧车未重跑+图内标签 hover/表 raw/公式原图卡；v1.53.4 全量作废；**最终验收未通过（未零回退 + P1/P-01 残余，待用户裁决/下一批次）**。
- **P-01（安静实测 07:20）**：API 持平/略好；reader 页打开 att13 228→1,800ms、ds16 308→2,166ms（中位 308→1,266ms），图卡首击 att3 32.4→40.1ms、q59 32→20.7ms；**未清**。
- **门禁**：单测 8/8 PASS；`v153_verify` **27/27 PASS**；**Windows 真机 33 PASS/0 FAIL/6 SKIP**（先 bootstrap deps，同 run.bat 首次运行；日志 `win-verify.log`）；`qa release` rc=0/fatal=0；**全量 pytest（not real_library）EXIT=0（0 failed）**。

## v1.53.5 — 2026-12-16（P1 收尾 + A/B 口径修正）

> 状态：最终交付候选；最终全库 v1.53.5 全量 03:35:25 启动（ETA 06:00–07:00）；最终验收以全量 A/B 报告为准。

- **公式原图卡与图卡口径分离**：A/B `formula_region` 不计入图卡/侧车/图内泄漏；新增 `formula_image_cards`、`formula_image_src_chars`、`visible_text_chars_incl_formula_images`；原图卡不携带 `tbl`（DS p15 残表页回归清零）。
- **阅读顺序/几何**：公式原图卡按 y 回插（p30 导语在公式前）；图卡 crop 裁出题注（p7）、顶边让位正文（p1）；公式带扩到整栏（p8 (9)/(15)）；q44 编号列表按 `1./2.` 拆块逐项翻译；q36 附录标题不再误并 `_toc_group`（普通页仅点线引导≥2 为目录证据）。
- **A/B（demo 127 页，v1.52.0 vs v1.53.5）**：改善 23 轴/回退 4 轴，**回退页 0**；公式卡 638→1、误标 631→0、数字墙 24→0、图内泄漏 48→0、残表页 20→0、表内二次卡 524→1、TOC 误标 0、`[无法翻译]` 0；图卡 15→25、公式原图卡 37；对齐比例 .794→.924；可见文本 340,320→323,194（公式文本→原图卡 11,846 字；可见+原图卡 335,040，−1.6%）；对齐绝对 959→927（prose 分母 1207→1003）。
- **视觉**：v1.53.4b/1.53.4c 无 P0（p4 PASS；p49/p53 PASS）；qwen 内容保留复核无内容丢失型 P0；**v1.53.5 shots4 无 P0**：p1/p4/p14/p15/q44 PASS；P1：p30 导语尾黏/□、p7 题注 OCR 重复、p8 (9)/(15) 边缘/顶残片、q40 混卡、att8 表头/ByteNet、att p4 下沿/√1、q44 中文首项同显。
- **全库**：v1.52.0 全量 18,295 页/20 error 有效；v1.53.4 全量作废（扫描期改码，`superseded`）；v1.53.5 全量 03:35:25 启动（冻结快照+新口径）；全库侧车未重跑（旧侧车同快照）。
- **残留 P1**：p8 (9)/(15) 边缘、p30 尾黏/□、q40 混卡、att8 表头列组/ByteNet 成本、p12 漏译、p49 自动题注、p10 代码句、q44 中文同显、q18/p19/att9/q9/ds25/31/p34 表/题注、公式原图卡无 hover 文本、`P-01` 图卡首击性能。

## v1.53.4 — 2026-12-16（图区/公式原图卡/对照/占位收口）

> 状态：**v1.53.x 迭代 checkpoint（v1.53.2 之上；全库 A/B 与 P1 收尾进行中；未最终验收）**。

### 图区与图内文字（P0-06/07/08/11/12）
- 图卡 bbox 并入真值区/色标/子图/邻近标签/题注；图内标签与误判 affiliation 的图例吸收为 `figure_text` 并隐藏（hover 承载）；body 与图标签混块按行拆（p1/p7/p8/p12/p49–53/att p4/p14/p15）；`split_embedded_headings` 拆 `3.2`/`A.2.2`。
- 视觉：p49/p53 域名/层标题/色标/(a)(e) 全在卡内 PASS；p12 图例只 hover、`3.2` 标题/正文对齐 PASS；p1 标签 hover PASS；q13 NUL/LOADING 清零 PASS；q15 题注只首行 PASS。

### 公式区域整块 → 原图卡（P0-05/10）
- `group_formula_fragments` 聚合 (26)-(28)+where、p7/p8 (2)-(15)、att p4 Attention；**文本公式→原图卡**（`role=figure` + `fig.img`；原图阅读，避免数学字体 □/分式错序）；`fig_leaks` 与正文重叠行按行拆/隐藏；被并进 affiliation 的多级标题拆出。
- 公式卡 638→1、误标公式 631→0、数字墙 24→0；p30/p7/p8/att p4 原图卡不再占位；`[无法翻译]` 0。

### 对照/翻译/上标/P1 机制
- `merge._combine` 右片 `_spans` 重基准；`realign._similar` 短源（<8 字符）不作包含；`write_sidecar` carry 源文门；`_strip_skipped_targets` 图卡/公式卡 `skipped` 标记（页 complete）；`[无法翻译]` 写/读/UI 禁入。
- `fitz_page_lines` span 级上下标 → `^{}`/`_{}`（att8 `10^{19}`/`10^{20}`；raw 不再 `·1019`）。
- 编号列表守卫：单级 `4./5.` 不再切标题/公式（q44 3→3、4/5→4/5）；`drop_control_garbage`（q13 NUL）；`trim_table_caption_headers`（q15）；TOC 普通页目录证据门；深链 `page=1` 显式不被 pref 覆盖；`match.js` 空源图卡不按序号贴邻段。
- 测试：`tests/test_v1533_figure_formula.py`、`tests/test_v1534_translation.py`。

### A/B（demo 127 页；v1.52.0 vs v1.53.4；同侧车）
- 改善 21 轴/回退 7 轴；公式 638→1、误标 631→0、数字墙 24→0、表内二次卡 524→1、图内泄漏 48→7、未对齐 prose 126→6、`[无法翻译]` 0、对齐比例 0.796→0.965。
- 回退/变化：可见文本 340,320→326,751（公式文本转入原图卡/raw 降级；图内文字在 hover）；有图卡无侧车页 0→20（公式原图卡无 hover 侧车）；TOC 误标 0→1；对齐且有译文 961→929（prose 分母 1207→963）。详见 `.work/v153/releases/v1.53.4/ab-demo-summary.md`。
- 视觉 v1.53.4b：**无 P0**；P1：q40 A.2.2 顺序/混卡、att8 表头列组、p1 bbox、p12 漏译、p49 自动题注、公式卡邻段重复（已修）；**vis1534c 无 P0**：p4 PASS；p30/p7/p8 原图卡可读；残余 P1：p30 导语顺序/残片、p7/p14/p15 题注重复、p8 缺 (9)/(15)、q44 GPT-4 1.、q40 混卡。

### 残留
- P1 收尾（q40 Knowledge/问题/Responses 混卡、att8 表头列组/ByteNet 成本、p1 bbox、p12 漏译、p49 题注、公式原图卡 hover 侧车）、全库 v1.53.4 全量 A/B（02:19 启动，18,295 页）、全库侧车、全量 pytest/Windows/性能静默/最终包与报告 → v1.53.5。

## v1.53.2 — 2026-12-15（表格阶段 2：raw 全行可见 + fitz 文本真值兜底）

> 状态：**v1.53.x 逐版修复第 2 站（v1.53.1 之上；最终验收待 v1.53.6；P0/P1 台账跟踪）**。

### 表格 raw 可见性（P0-13）
- `web/css/app.css`：`pre.raw-table` / `pre.raw-code` 解除 `.rail .par pre` 320px / `.rail .card pre` 340px 限高（`max-height:none`），整表 raw 全行随页面展开；不再卡内隐截断（qwen p8/p38/p40、ds p25/p31、att p9 的底部 QWEN/Code/Math/Chinese/(E)/big 可见）。

### 表格文本真值（P0-14/15）
- `pdfsrc.fitz_page_lines`：单页 fitz `get_text("dict")` 行（仅表格页 raw 兜底；不 bump LAYOUT_VERSION、不改常规行/版面）。
- `layout`：含表页取 `_extra_lines` 传 `tablepipe`；`ZJNOTE_TABLE_PDF_FALLBACK=0` 可回退；`_BLOCKS_CACHE_VERSION` 329。
- `tablepipe`：raw/降级使用**表带内全部行**；**按列对齐**（`Model | Params | MMLU 5-shot | …`）；多行表头同列合并（`DeepSeek-V2 Base`、`DeepSeek V2-0506`、`Qwen2.5 72B-Inst.`）；**组标签独立行**（不再猜测回填，避免 q8/q14/q38 错挂）；fitz 合并表头长行按 bbox 分 token 到列；符号表回退按行；表题注锚点不再随表带 drop（q15 表9）；响应/问答表按 y 聚行；补回 q14 GPT-4、att6 O(r·n·d)/Convolutional、att8 ByteNet/组表头/科学计数法、att9 表头/(A)–(E)、ds25 列头、ds31 前缀、q8 Model/Params/MMLU、p40 问答行。
- 公式负例/表内 cell 隔离/TOC 表页 guard 保持 v1.53.1。

### 验收
- 逻辑/单测/视觉/AB 见 `.work/v153/v1.53.2/` 与 v1.53.1 基线；表格 P0 是否清零以最终视觉复验为准（未宣称）；DS p30/图区/翻译/性能 P-01 仍按路线 v1.53.3–4。

## v1.53.1 — 2026-12-15（表格阶段 1：整表重建 + 表内 cell 隔离 + 结构失败 raw 降级）

> 状态：**v1.53.x 逐版修复第 1 站（v1.53.0 临时基线之上；最终验收待 v1.53.6；P0/P1 台账跟踪）**。
> 对比：v1.52.0（基線）→ v1.53.0 → v1.53.1；证据 `.work/v153/releases/v1.53.1/`。

### 表格 / 公式（P0-01~04 阶段 1）
- 新增 `zjnote/reading/tablepipe.py`：页级行几何（每格一行 x/y）→ 行/列聚类 → 整表重建；表内 cell 隔离（body/formula/junk/affiliation/contact 不再二次成卡）；结构校验（表头覆盖列数/空列/数值密度/长 cell/列压缩/行宽）失败→**整表 raw 降级**（不输出错表/残表）；响应/问答表整表 raw；已有 table 只作有效锚点（防作者伪表吞正文）；题注在表上/下均可，`Table N` 即使被误标 affiliation 也可锚定。
- 公式负例：表内 cell 隔离 + `_has_op` 必要条件；模型名/指标/数值/参数量/表头不再标“公式（不译）”；demo 公式卡 638→4（均真数学）、误标 631→0。
- 目录：`merge_toc_groups` 在含表页不再合并连续短块（数字墙直接制造者）；TOC 分组误标 33 卡/8 页→0。
- demo 机器 A/B（127 页，v1.52.0→v1.53.1）：数字墙页 24→0、误标公式 631→0、表内 cell 二次卡 524→2、纯数字卡 584→0、可见文本字符 340320→334511（9 图页转 hover 后回升；v1.53.0 330037）。
- 视觉（定向 27 表页 + 最终 raw 页复核）：数字墙/单值公式卡/错表消失；Qwen p18/p37/p39、DS p13/p25/p31/p33/p34 表8、Att p10 等成真表或完整 raw；残余 P1：合并表头/rowspan/组首行标签/raw 完整性（Qwen p8/p14/p15/p38/p18/p19/p39、Att p6/p8/p9/p10、DS p34 表9）→ v1.53.2。

### 兼容 / 缓存 / 回滚
- `_BLOCKS_CACHE_VERSION` 321→325（tablepipe 迭代；最终 325）；`ZJNOTE_TABLEPIPE=0` 可回退旧路径（进 `_switch_sig`）；不 bump `LAYOUT_VERSION`；不依赖 `page_tables` 缓存；旧表保留可回滚。
- 其他：`v153_verify` 30/30；定向 pytest 见 `.work/v153/v1.53.1/`；性能 A/B 见 v1.53.0 基线（P-01 图卡首击列入 v1.53.3 复测/优化）。

## v1.53.0 — 2026-12-15（阅读器与交互全量升级 + L1-B 许可/打包）

> **状态：v1.53.0 临时收口基线（P0 已登记，最终验收待 v1.53.x 清零；不对外宣称最终完成）。** 本版作为 v1.53.x 逐版修复的 A/B 与回滚起点；验收/路线：`docs/2026-12-15-v1.53.0-验收报告.md`、`docs/2026-12-15-v1.53.0-版本路线与A-B验收方案.md`。

### 许可与打包（L1-B）
- 阅读器随包分发 **PyMuPDF（AGPL-3.0-or-later）**；`labs-reading`、`pip install zjnote`、离线 zip/组合分发按 **AGPL-3.0-or-later**；不再宣称 MIT-only；其他独立 `labs-*` 保持 MIT。新增 `LICENSE-AGPL-3.0-or-later.txt` / `SOURCE-OFFER.md`，NOTICE/README/CONTRIBUTING/SECURITY/发布门与审计同步。
- PyMuPDF 1.28.0 win_amd64 wheel 进离线包（39 个轮子）；包内 `licenses/`、`THIRD-PARTY-NOTICES.md` 自动生成（不联网、不猜许可）；包体积/首次启动增量按 L1-B 显式接受。

### 阅读器 / 图内文字（部分达标；表格/公式/对照/裁切 P0 未闭环）
- 图卡机制修复：行内/嵌入题注切分与后置绑定、多面板并区、续页子图（DeepSeek p49–53 Figure 9(a)–(e)）、图卡内短文本层隐藏（Attention "Input-Input Layer5"）、热力图小图元簇真值兜底；**25/25 demo 图页有图卡**。
- 图内文字：**原图不动 + 悬停出中文**（D70）；无 Key 首次点开直接复用已译侧车（修复 v1.52 预览先跑 OCR 变 0 中文）；空侧车不再落盘（移除 Qwen p12/p36 空文件）；纯数字/轴刻度不进翻译；**词级注意力图按行成句**（Attention p13–15；移除 `<EOS>/<pad>` 控制符），悬停显示整行中文。
- 表格/公式/目录：目录成组（DeepSeek/Qwen p2 仅 2 卡）；数值/数据行不再误标公式（部分）；但不新增默认折叠/中文覆膜。**验收发现未闭环 P0**：Qwen p18/p19/p37–p40、DeepSeek p13/p25/p30–p34、Attention p6–p10 仍数字墙/残表/公式误标；`[无法翻译]` 占位外露；DeepSeek p12 中英错位；p49–p53 图卡裁切色标/(e) 与图内标签散落。
- 25 图页以 zjnote 自身 `figures.analyze_page` + 配置的 `figure_ocr` 路由重生成：**1,437 条图内文字（462 条中文译文 + 975 条 D70 保留，0 未译）**；demo 219→221 渲染缓存。

### 交互
- 任务弹层状态机根治：详情→返回列表、报告→返回、ack/cancel 后返回、外部点击/Esc/重开都不再残留详情；`scripts/v153_interaction_gate.py` 真浏览器门禁。
- 无 Key 时阅读器不再弹红色翻译错误条；表格表头 hydrate 前预检能力，避免无谓 409；状态文案中性化。

### 数据与文档
- 修复 demo 元数据/笔记/引用（Qwen 标题/年份/bibkey、DeepSeek 年份/bibkey）；Qwen p4 侧车清理为 complete；`sync_demo` 强制源数据 canonical。
- README/介绍 HTML/使用说明/离线安装/功能模块索引/facts.json 同源；用户包 docs 仅保留用户文档（验收/矩阵/架构/主脉络/规范/发布说明/CONTRIBUTING/SECURITY 不随包）。

## v1.52.0 — 2026-12-15（产品级可用性：阅读器能力全开 + 来源机制 + AI 能力预检）

> 验收报告：[docs/2026-12-15-v1.52.0-验收报告.md](docs/2026-12-15-v1.52.0-验收报告.md)

### 阅读器 / demo
- 三篇 demo 论文随包补齐：**文档术语表（38/37/39 条）**、**图内文字译文（14 页真实图卡；1 页无文字图卡明确标记）**、**页面/图卡渲染缓存（111 个）**；`sidecar-manifest.json` 逐文件 sha。
- 种子配置显式开 `translate.doc_terms / doc_terms_wait / figure_enabled`；无 Key 也可阅读已有译文/术语/图内文字。
- 图内文字翻译支持大图区拆批 + 超时自适应二分；短 OCR 碎片不阻塞整页 `translated`；`figure_text` 角色图卡不再丢失「图内文字」入口。
- 构建器/包 `--verify` 校验术语/图内文字/渲染/逐文件 sha；缺任一 sidecar 构建失败（不补造）。

### 模型来源
- 移除过期内置 `nanhuinfer`；用户新建同名 `nanhuinfer` 从空白开始、可测试/可删除。
- 内置 `deepseek-official` 可删除并写 `provider_tombstones` 防复活；保留最后启用来源/路由引用/demo 唯一来源安全门。
- 测试连接用当前表单的 URL/Key；错误分级（无 Key/401/404/超时/拒绝/连接重置/自环 URL）并给可操作 hint；更新/测试成功后清熔断。
- 修复重名新增覆盖已有来源、更新模型丢弃未保存 Base/Key、错误 hint 丢失；Provider 视图增加 `builtin` 标记。

### AI 能力预检
- 新增 `zjnote/llm/capability.py` 单一能力真源 + `GET /api/v1/llm/status`；导入/批量翻译/笔记/问答/综述/推荐/术语/图内文字翻译等 AI 入口在**建 job 前**预检并 409 提示；纯元数据导入、Zotero、检索、阅读、术语查看、本地 OCR 保持可用。
- 无 Key/坏 Key/断网不空跑；任务体二次校验；批量翻译/笔记/问答/推荐/提案/增强失败不再伪装成功；元数据导入不再排队空增强任务。
- 导入弹窗按**当前选项**提示所需能力，支持「仅导入元数据」；批量弹窗无 Key 提示、估算代次/force 变更防竞态。

### 其他
- 修复 390 窄屏导入弹窗横向溢出/半字截断、全局能力横幅首屏不显示/关闭后复活、来源测试后健康徽标不刷新等交互问题。
- 全量交付信息（README、demo README、子模块 README、模块索引、包内文档）对齐 v1.52.0。

## v1.51.1 — 2026-12-14（Zotero 导入可用性修复）

> 验收报告：[docs/2026-12-14-v1.51.1-验收报告.md](docs/2026-12-14-v1.51.1-验收报告.md)

本补丁修复发布前检查发现的 Zotero 导入阻断问题；不改变其他功能。

### 修复
- **导入后立即可见**：Zotero 导入写 meta-only 索引（`documents` 行 + 元数据块，不伪造 PDF 页/版面/正文），
  `/api/v1/papers` 与 `/api/v1/search` 立刻可见；旧实现只写 `meta.json`，UI 显示“已导入”但列表/搜索为空。
- **列表刷新**：导入/回滚后绕过 4s 导航缓存（`load(true)`），不再停留导入前的空列表。
- **回滚清库**：`/import/zotero/rollback` 同步删除 documents/chunks/doc_tax/collection_docs 与目录；保留已有 PDF 条目。
- **目标门类生效**：UI 传递目标门类；`auto` 走本地 taxonomy 分类，不确定落 `unclassified`；不再忽略选择。
- **BibTeX 兼容**：支持 Better BibTeX 嵌套花括号（`{GPT-4}`）；arXiv 从 `eprint`/URL 统一归一，减少重复导入。
- **缺年份**：Zotero 无年份写 `null`，不再写 0。

### 验证
- 新增 `tests/test_v151_zotero.py` 6 用例（CSL/BibTeX → meta → meta-only 索引 → 列表/检索 → 去重 → 回滚 → dry-run）；
- 浏览器端到端：导入后列表出现 1 张卡、`撤销` 后卡片清零、无 JS 错误；
- 全量测试、交互门禁、离线包/Windows 真机结果见验收报告。

## v1.51.0 — 2026-12-14（发布前精修：干净 demo、年份可信、交互零低级错）

> 验收报告：[docs/2026-12-14-v1.51.0-验收报告.md](docs/2026-12-14-v1.51.0-验收报告.md)

本版在 v1.50.0 基础上做发布前精修，不新增业务功能。

### Demo 发布包
- 离线包内置 3 篇代表论文（Attention 1706.03762 / Qwen 2309.16609 / DeepSeek-V3 2412.19437）PDF + 127 页全量中文译文；来源/许可/逐页 sha 见 `library/PAPERS-NOTICE.md`。
- Demo 模型来源只保留 `deepseek-official`，不出现南湖 MaaS；无任何 API Key/密钥引用；用户可自行新增来源。
- 新增全包密钥扫描门 `opensource/secret_scan.py`，覆盖源码、zip、tar、解压目录；开源/发布面零真实 key。
- 提示：论文再分发许可与 PDF.js/wheel 许可 unknown 项按 `PAPERS-NOTICE`/`THIRD-PARTY-NOTICES` 人工确认。

### 设置页
- 模型来源表单新增「删除来源」：确认、loading、失败原因、成功后刷新；后端拒绝删除被路由引用/最后一个可用来源，成功同时清除密钥。

### 年份与数据
- 年份单一真源：Crossref/DOI、PDF 首页/版权页/会议页眉（`published.extract`）、venue、BibTeX、arXiv、现有 meta 多源校验；禁止“当前年”兜底。
- 修复测试库 43 篇年份/年份键冲突（Qwen 2026→2023；含 15 篇 0/非法年与 87 个 bibkey 年不一致）；新增 `audit_years.py` 与 `fix_meta_years.py`（dry-run/备份/apply）。
- 全库 A/B（v1.50.0 vs v1.51.0）：enrich +3.9%、layout -4.3%、render -9.3%、retrieve -4.3%、batch_plan -8.2%、local import -3.4%（p50；均在噪声带内；LLM 实调用未测）。

### 交互
- 批量翻译/笔记/删除/分类等提交动作统一收尾：成功后立即关 modal、清选择、刷新选择条/列表/任务条；失败保留原因；按钮忙态/防双击；修复两处旧 ReferenceError。
- 新增 `scripts/r53_gate_interactions.py`：44 场景真浏览器交互门禁（7 视图 + 任务条 + 8 类 modal），44/44 通过。

## v1.50.0 — 2026-12-14（发布前收口：任务可恢复、失败可解释、安装可复现）

> 规划/复核：[docs/2026-12-13-v1.50.0-复核分析与执行规划.md](docs/2026-12-13-v1.50.0-复核分析与执行规划.md)

本版按 Kimi-K3.1-pro 全代码复核收口，只做可靠性/安全/验收修复，不新增业务功能、不放宽业务判据。

### 后台任务
- 导入/增强全失败补顶层 `error`（部分成功仍保留结果），不再显示“完成”。
- 检查点 v2：按 item_key 记录已完成项、seq 防旧快照覆盖、512 项上限；暂停/重试/跨进程恢复不重复做已完成项。
- retry/resume 白名单 factory（推荐/综述/导入/增强）；无持久化配方的 legacy 任务明确提示“从原页面重新发起”，不伪造恢复。
- resume/retry 终态、Future callback、watchdog 与首提共用同一套判据；双击重试只建一个活动 attempt。

### LLM 预算
- 每次上游 attempt 独立预算 `require`/`record`；`Result.usage` 汇总全部 attempt；截断重试失败也记账。
- 最终 `finish=length` 抛错且不写缓存；`chat_json` 单层恢复；预算耗尽不会被恢复重试吞掉。
- 用户显式 max_tokens 作为硬上限，不被动态地板/思考下限突破。

### 安装/数据/安全
- 补齐核心依赖 numpy/Pillow；OCR/联网保持可选；pyproject、requirements、离线包三方一致。
- 离线包携带根 LICENSE/NOTICE/THIRD-PARTY-NOTICES 与逐 wheel 许可清单。
- survey run/outline 绝对路径跨根重定位；不新增 backup CLI、不改 DB 路径、不删用户文件。
- 路径逃逸防护；非回环绑定默认拒绝，需显式 `--allow-remote` 并打印无鉴权警告。
- 公开 CI 用 real_library marker 显式排除真库重算；新增 golden/MANIFEST 完整性门与跳过台账。

### 验收
- 公开子集 1403 passed / 23 skipped / 0 failed；真库全量 1416 passed / 24 skipped（S7 基线已受控重取后 equivalence 3 passed）。
- R53 invariants 90/90、responsive 28 行 0 失败、contract 0 diff；UI 仅 V30 既有数据红。
- 性能热态中位 idle p95 70 ms、initial 517 ms；macOS 未验证/暂不支持。


## v1.49.1 — 2026-12-13（可用性修复：任务可控、失败诚实、预算不截断）

> 验收报告：[docs/2026-12-13-v1.49.1-可用性迭代-验收报告.md](docs/2026-12-13-v1.49.1-可用性迭代-验收报告.md)

本版针对真实试用暴露的可用性问题，只做可靠性/反馈修复，不改变业务 API 语义与既有数据。

### 后台任务可控
- 新增 `POST /api/v1/jobs/{id}/pause|resume|retry|ack`；`jobs` 表只增字段（迁移 0020）。
- 任务在**安全边界**协作式暂停（推荐每条、综述每节、导入每篇/页、增强每篇），暂停后释放 worker；继续从检查点恢复；失败/超时/中断可重试。
- 任务详情显示阶段、进度、已用时、最后进展与“疑似卡住（已 X 分钟无进展）”；任务条分“进行中 / 失败待处理 / 历史”。

### 失败语义与健康
- job 返回 `error`/`ok=false` 时统一落 `error` 终态，不再出现 `done + error`。
- 顶栏健康徽标只统计**用户任务**（排除 gate-/qa-/w7- 等内部任务）、只计未确认失败、24h 内；可查看明细并“忽略失败”（落库 ack）。
- 失败文案把 TimeoutError/breaker/HTTP 0/空输出/max_tokens 截断翻译成可执行建议。

### 推荐与综述
- 推荐任务五阶段进度（画像/抓取/评分/TLDR i/N/经典）+ 总预算（默认 540s）；超预算返回已抓取/已生成的部分结果，不再 5 分钟无输出。
- arXiv 抓取超时 45s×3 → 20s×2；断网/慢网显式降级。
- 综述编译失败不再静默落“骨架版”；JSON 截断/解析失败自动扩预算（thinking off）重试，失败带 finish_reason/max_tokens/tokens_out/parse_error 诊断。

### token 预算
- 默认 max_tokens 整体抬高：survey_compile 16000、ask 8000、translate 8192、notes_gen 6000、recommend 4000、qa_judge 3000、tldr 1200 等。
- 新增按输入/任务/模型 cap 的动态地板；设置页路由表可直接编辑 max_tokens，预算默认 50M/日、1G/月且可改（0=不限制）。

## v1.49.0 — 2026-12-12（前端质感全面升级：成熟专业科研工作台）

> 计划档：[docs/2026-12-11-v1.49.0-前端质感升级-执行规划与验收门控.md](docs/2026-12-11-v1.49.0-前端质感升级-执行规划与验收门控.md)
> 设计规格：[docs/2026-12-11-v1.49.0-前端质感升级-设计规格与组件状态矩阵.md](docs/2026-12-11-v1.49.0-前端质感升级-设计规格与组件状态矩阵.md)
> 验收报告：[docs/2026-12-12-v1.49.0-验收报告.md](docs/2026-12-12-v1.49.0-验收报告.md)

本版**不改业务 API / DB schema / 阅读器几何 / 既有 id 与探针 / 依赖**，只升级七视图的视觉、交互反馈与响应式。

### 设计系统
- 全量语义 token（旧 token 名保留 alias）：主色 `#315FA8`、画布 `#F4F6F8`、暖纸 `#FCFBF8`；8 档字号（11.5–22）、4 档圆角、3 档阴影、2 档时长、全局 `:focus-visible` 2px 焦点环、`prefers-reduced-motion` 全站降级。
- 清理旧蓝死值与渐变；弱文字加深（对比度 3.03→≥4.76:1）；边框预算按"大盒"口径达标；每屏主行动 ≤1。

### 七视图
- **文献池**：行式列表（去逐行卡片框）、标题/元信息/状态徽标/操作四层；`⋯` 展开次级操作；工具栏分组、`第 X / Y 页`+边界禁用；移动端筛选折叠、工具栏 74px。
- **阅读器**：工具条 40/35px（缩放进"更多"）；rail 段卡 2px 语义线+右上标号；原文 surface-2、译文暖纸 15.5/1.85/36em；术语表 sticky；左栏"正在载入 PDF…"骨架与失败重试；rail 卡可键盘聚焦。
- **问答**：输入区 15.5/88；空态承诺+示例；历史按今天/昨天/更早分组；回答 15.5/1.8；claim 四档（强/弱/未锚定/未核验）图标+文字+色。
- **综述**：三栏协调、正文暖纸满栏连续（1440 约 49 字/行、1920 约 55 字/行）；版本/引用/未锚定/违规/质量指标归入工具条 header（不浮动）；右栏目录去重、去掉重复质量卡；版本下拉键盘可用。
- **笔记/推荐/设置**：笔记行卡+摘录暖纸；推荐空态去工程语言；设置 140px 标签网格、保存中状态、缓存表中文表头+横向滚动、清密钥二次确认。

### 响应式与可访问性
- 390/768/1440/1920 四档**元素级越界全部 0**（修复前 390：papers 43 / settings 486 / survey 264）；125%/150% 缩放亦无越界。
- 动态模态/抽屉/菜单统一焦点陷阱与 Esc 分层；toast 四型（成功/错误/提示/载入）ARIA 完整、错误持久；键盘全流程可走通。

### 性能
- `perf_papers`：idle p95 **91ms** / load p95 **75ms** / initial **934ms**（阈值 150/300/2000；基线 86/85/850，initial +9.9% 在 +10% 带内）。
- CSS 1119→1174 行（+4.9%，预算内）；JS 仅新增 focus/modal ≈110 行；零新依赖。

### 验收与已知红
- 全量 pytest、`qa ui/browser/tasks`、契约与发布审计结果见验收报告。
- 已知数据级红（非前端引入）：V30 公式块缺译；V49 三处图卡/热区；发布审计仅缺 `remote`（待用户决策仓地址）。

## v1.48.0 — 2026-12-10（后台任务下的前端响应性 + 论文入库元数据可靠性）

> 计划档：[docs/2026-12-10-v1.48.0-迭代规划与任务分解.md](docs/2026-12-10-v1.48.0-迭代规划与任务分解.md)
> 验收报告：[docs/2026-12-10-v1.48.0-验收报告.md](docs/2026-12-10-v1.48.0-验收报告.md)

本版只做两件事，且都按"机制化、可开关、不引入 schema/依赖变更"落地：**R1 后台任务时前端不降级**、
**R2 任意 PDF 的入库元数据保障（不是 per-venue 模板补丁）**。

### R1 文献池：后台导入/翻译时仍然快（用户点名"翻页非常卡、加载非常卡"）

- 后端 `/api/v1/papers` 读路径重构（默认开，`ZJNOTE_PAPERS_FAST=0` 完全回退）：
  - 译文页数/版面条数从"每次全库扫描"改为**SWR 快照**（过期先回旧值、后台单飞刷新）；
  - 列表只在**当前页**补计数（`translated` 筛选才全量）；
  - documents / doc_tax / collections 三类热点数据加 5–30s 快照（HTTP 写请求立即失效，后台写 ≤5s 可见）；
  - 响应加 `Server-Timing` 分解（不改变响应体）。
- 前端：翻页**不清空旧列表**（仅变淡）、`AbortController` 取消在途请求、4s 页缓存、
  渲染后**预取下一页**、任务轮询 4→5s / stats 8→12s 且页面隐藏时暂停。
- 实测（**真 Windows Chrome 无头 + 页面内真实时钟**，不用 virtual-time）：
  - 空闲翻页 P95 **193ms → 86ms**；导入进行中 P95 **386ms → 85ms**；单次最大 86ms（门限 800）；
  - 首次加载 2681ms → **约 1.0s**（空闲）/ 0.6s（有后台任务）。
- 新增门禁 `perf_papers`（`scripts/r52_perf_gate.py`，进 `qa accept --subset release`）：
  自己起服务、真跑一次导入做背景写、浏览器内测翻页；缺 Chrome 显式 skip；阈值
  空闲 P95 ≤150ms / 导入中 P95 ≤300ms / 单次 ≤800ms / 首屏 ≤2000ms（均以实测为准写死）。

### R2 元数据：任意会议/期刊 PDF 的标题/作者兜底（不是给 OFC 写特例）

现场：OFC 2026 模板 PDF 的 `/Title` 是 **"Conference title, upper and lower case, bolded, 18 point
type, centered"**；旧逻辑信任 `/Title` → 标题/doc_id/分类全被污染；作者抽出来了（首页 byline）
却**没落盘** → 文献池显示"待补"。真库同 PDF 能"看起来正常"，是因为那批文档来自 2026-10 的
`scripts/extract_ofc_meta.py`（`source=ofc-autox`，从**文件名**取标题 + span 级作者），
不是当前导入管线，也不是 agent 修补（`meta backfill` 审计显示只改过 doc_type/meta_status）。

- **通用占位判据** `titlefix.is_placeholder`（`Conference/Paper title` 等开头、或同时含
  `upper and lower case`/`18 point type` 与排版指令词）→ `sane_meta_title`/`_title_like`/
  `best_title` 全部拒收；`metadata.title_anomalies` 增 `placeholder`（回填也能看见）。
- **通用兜底链**：hint → 合法 `/Title` → 首页文字 → **文件名清洗**（去会话码/日期/arXiv 号）→ stem；
  标题仍不可信时**不用它生成 doc_id**，并写 `标题待补` + `meta_status=pending` + `meta_incomplete`。
- **作者落盘**：`_local_authors`（首页 byline，span 级）加入最终作者链（`authors_source=page1`）；
  并新增**机构名过滤**（University/Inc/实验室/公司… 不是作者）。
- **存量回填增强**：`meta backfill` 对缺作者文档先尝试首页 byline 本地补全（零网络），再清洗；
  真库已执行（dry-run 4 项 → apply 4 项，审计 `data/audit/meta-backfill-20261210-131039.jsonl`）。
- **离线一致性**：在线核验加进程内熔断（首次网络失败后 60s 跳过），离线导入不再逐篇等超时；
  online/offline 结果一致。
- 实测（临时库、同一份 OFC 模板 PDF、`ingest.verify=false`）：标题从模板串 → **真标题**、
  作者 0 → **8 位（page1）**、`doc_id` 不再含 `conference-title`、`meta_status=confirmed`。

### 测试与证据

- 新增：`tests/test_round52_meta_placeholder.py`（占位判据/回退顺序/文件名兜底/机构过滤）、
  `tests/test_round52_import_meta_fallback.py`（真 OFC PDF 临时库导入 + 文件名兜底，缺样本 skip）、
  `tests/test_round52_papers_fast.py`（分页/筛选/计数一致性/缓存命中与失效）；
  既有 `test_round30_import` / `test_round34_authors` / `test_round45_cite_clean` /
  `test_round51_meta_fallback` 全绿。
- 新增工具：`scripts/r52_perf_browser.py`（真实时钟浏览器测量）、`scripts/r52_perf_gate.py`（门禁）、
  `scripts/r52_ui_smoke.py`（列表真渲染冒烟）。诊断端点 `/api/v1/diag/client-perf` 仅
  `ZJNOTE_DIAG=1` 时注册。
- 视觉验收：空闲态与"服务端批量翻译任务运行中"两态截图交视觉专员复核 —— 列表完整可交互、
  无白屏/遮罩；任务历史胶囊显示「批量翻译中 0/88 页 · 另有 1 个任务」。

### 附带（v1.47.0 热修复，已含在本版）

（细节：`open_browser()` 旧顺序把无图形会话的 `sensible-browser` 排前 → 退出码 0 但不弹窗；`--boot` 在后台子 shell 开浏览器，`wsl bash -c` 回收进程树后 `cmd.exe start` 来不及执行；`start.bat` 的 UTF-8 中文 `rem` 让 cmd 行解析错乱。修法与回归测试见本版文件。）

- `start.bat`（WSL 开发目录）打不开网页：`open_browser` 优先 Windows interop、`--boot` 由 Windows 侧开浏览器、
  `.bat` 全 ASCII；回归测试 `tests/test_round51_launcher_browser.py`。

## v1.47.0 — 2026-12-09（发布前最后一版：机制复盘 + 四项根治，全链路正优化）

本版按用户确认的 D1–D10/S1–S7 执行，重点是**机制层根治**（不靠补数据），并且每处改动都满足
"功能不损失 / 性能不退化 / 数据不丢失 / 可验证"。

### 导入链路（用户点名：已有任务在跑时点"开始导入"对话框卡很久）

- **建索引长写事务拆分**：PDF 抽取移出写事务，写锁从 9–120 秒降到 **≤0.2 秒**；
  抽取失败不再删旧块（数据优先），失败可观测（`EXTRACT_FAILURES` + 日志）。
- **jobs 写非阻塞**：任务/进度落库改为"内存入队 + 后台 flusher（短超时/退避/有界）"，
  请求线程不再等数据库；终态"先落库后公开"保持三处一致。
- **前端"点击即关窗"**：点「开始导入」后**同步关窗**（实测 0.4ms），预检与提交后台执行；
  重复项自动跳过并 toast，失败可一键重开导入。`V61` 门按新语义重写（含负例）。
- 实测：导入进行中 `POST /import` p99 **7.93s → 0.17s**；忙时启动就绪 **10.81s → 2.69s**。

### 启动（用户点名：几十秒白等）

- 启动期写库后台化（migrate 短超时+重试、`mark_interrupted`/`prune` 延后），
  `create_app` 在 40 秒写锁下 **30.3s → 0.30s**，端到端就绪 **34.7s → 2.5–3.5s**。
- 启动器：单实例复用扫描无条件执行（修掉"带 `--port` 起第二个实例"），`ZJNOTE_NO_BROWSER=1`
  生效，浏览器并行打开，端口扫描剪枝；复用 READY **4651ms → 637ms**。
- 重依赖懒加载：`import zjnote.api.app` **2220ms → 281ms**，`serve` 就绪 **3738ms → 2916ms**，
  `zjnote --version` **0.31s → 0.07s**（webdir 元数据兜底 360→10ms）。

### 非标准 PDF（用户点名：学位论文/专著入库无弹性）

- 新增 **`doc_type` 体系**（paper/thesis/book/report/slides/unknown）+ 类型判定器（确定性规则优先）；
  `unknown` 保底：仍可索引/阅读/翻译/笔记/检索，`meta_status=pending` 可编辑。
- **元数据编辑**：`PATCH /api/v1/paper/meta`（12 字段白名单、校验、原子写、审计、只读 403），
  前端"编辑元数据"表单 + 类型/待补徽标与筛选。
- **引用按类型**：thesis→`@mastersthesis/@phdthesis`、book→`@book`、report→`@techreport`，
  彻底移除 `arXiv preprint` 兜底串（paper 类 98.12% 逐字节一致）。
- **页覆盖兜底**：抽取后校验页覆盖，不足走 pdfium 文本层/OCR 兜底并显式登记；CNKI 学位论文
  **28/88 → 88/88 页**、技术报告 0/53 → 53/53；新增 W87 全库页覆盖检查（坏件单列不静默）。
- 中文元数据：百分号/编码清洗、CNKI/万方特征（学校/学位/导师）；受控回填 CLI
  `zjnote meta backfill`（默认 dry-run，审计 jsonl）。

### 翻译与术语（用户点名：新论文没有术语首现解释；中文→中文浪费）

- **三条翻译路径统一**：句级（导入/CLI）接上文档术语表与首现解释，与阅读器/批量路径
  同页 explain 完全一致；两套 prompt 括号约定统一为「中文译名（通俗解释）」。
- 修句级路径重复翻译（同页调用 **43 → 4**）。
- **术语顺序不变量 + stale 自动补译**：全篇翻译前确保建表；术语表建/换后自动补译 stale 页；
  新增 `zjnote translate stale`（默认 dry-run，apply 有审计）。
- **图内文字术语闭环**：侧车写 `terms_sig`，术语表变更后自动重译 stale 图页；图内首现术语
  加短括号解释（D9）；正文/图内译名一致率门禁（机制层 100%，存量按需迁移并可见）。
- **中文→中文 0 调用**：页级前置门 + 块级兜底（混排页仍翻英文块），真库 3 篇中文文献
  **73 → 0 次调用**；图内中文标签同样 0 调用（W89 门）。

### 检索

- 修 FTS 一致性判据（旧口径 `COUNT(chunks_fts)` 在三种失同步状态下全失明），
  改为 rowid 比对；失同步自动 rebuild；search/ask 返回 `degraded` 原因（不静默空）。
- 热查 **276→24ms / 1339→76ms**；超预算回退完整结果（不再返回空）；top-20 结果逐条一致。

### 任务与门禁

- jobs 生命周期加固：终态保留/迟到访问不 KeyError、progress 不再静默丢、`list_jobs`
  忙时 **1041ms→2ms**、ask 同题幂等（2→1）；`jobs.updated_at` 迁移使 `mark_interrupted` 精确。
- 门禁自检：`rc` 与 `pass` 双校验、缓存键含代码指纹、需外部输入的门显式 SKIP 点名、
  browser 门前置校验服务版本；新增 G-UX（忙时交互/启动预算）、G-TYPE、G-TERMS/FIG、G-LANG、
  W87/W90 等检查。
- **机制复盘**：12 张机制卡（`docs/mechanisms/MC-01..12.md`）+ 矩阵（89 漏洞全部有归属）
  + 26 条 G-MECH 草案 + 任务注册表。

### 数据与兼容

- 迁移只加列（`documents.doc_type/meta_status/pages_total/pages_indexed/partial_pages`、
  `jobs.updated_at`），存量 1466 篇保持可读；元数据/回填/重抽均有审计与备份，
  回滚路径见 `docs/2026-12-09-v1.47.0-验收报告.md`。
- 快照基线受控重取 S1/S3/S5/S7a/S7b/S7c（逐类理由入 MANIFEST）；S4 未变。

## v1.46.0 — 2026-12-08（上线前终极校验 + 开源发布准备：更快、更稳、可公开发布）

本版不新增业务功能，聚焦"更快、更稳、可公开"：用户点名的三处慢（导入、实时翻译、图内文字）
全部做了链路级提速并在多篇多页样本上实测；同时把"静默失败、测试污染真库、打包缺件、
发布面证据"等上线前风险清成硬门。

### 更快（结果不变，只改快慢；均有 before/after 样本与逐项等价断言）

- **文献导入**：整篇翻译改页级并行（默认 4），跨文档导入并发 2；Web 导入默认"两阶段"——
  先返回可用（约 8–10 秒），笔记与整篇翻译由后台任务补齐并在任务条显示进度。
  实测 15 页论文 144 秒 → 55 秒（2.6×），28 页论文 322 秒 → 102 秒（3.2×），首响 8.8 秒（旧总时间的 6%）。
- **阅读实时翻译**：文档术语表建模移出首屏热路径（后台单飞建表）、服务端支持真增量块翻译、
  前端首屏优先（先译当前屏再看其余）、翻译请求超时 30 秒 → 180 秒（修掉"超时重试导致同页翻两遍"）。
  实测首块中文出现时间中位 8.8 秒 → 3.0 秒，首页整页 3–5× 更快。
- **图内文字**：区域识别与翻译默认并发 3（模块内 LLM 闸门防 429）、页面渲染后空闲 800ms 预取
  （只识别、零模型调用、不落盘），点击时首帧热区已在本地。多区页中位 15.4 秒 → 8.3 秒（p90 −64%）。
- **导入增强任务收尾刷新切片统计**，`has_note/has_translation` 不再短暂偏低。

### 更稳（问题根治，不修表面）

- **卡图文件名不变量**：修掉"块索引归一后卡图仍叫旧编号"导致的门禁误判与前端 404（全库 1,722 卡/394 篇），
  存量已修复并新增全库普查门（阈值 0）。
- **测试/门禁不再写用户真库**：产品侧只读开关 + 测试会话前后真库指纹（含配置文件字节）比对，写入即失败；
  门禁自身的路由自检改为隔离子进程，不再临时改用户配置。
- **静默失败棘轮**：`except: pass` 式吞错建立基线，新增即红；写路径静默失败列为必须修项（本轮 7 处全修）。
- **崩溃自愈**：门禁中途被终止后遗留的配置/暂存可自动恢复；快照沙箱有完整性戳与并发锁。
- **门禁可观测性**：抽样类门禁现在把"页面读取失败"的原因直接打出来（例如缺依赖），不再表现为"能力退化"。

### 可公开（发布准备）

- **打包可运行**：门类数据与前端随包发布，`pip install` 后按安装形态定位前端，缺前端时显式提示。
- **对外文档**：README 重写、新增《总体架构与数据流》自包含介绍页、本文件补齐 v1.45.x、
  贡献/安全文档更新（密钥只走环境变量、漏洞上报渠道、支持版本表）。
- **发布证据链**：发布面审计、可复现门（快照双跑 + 127 页行为指纹 + 环境指纹）、
  9 个子仓生成清单（单一 sha 语义、无重复条目）、离线包构建白名单与包内一致性断言、
  `probe-full` 全功能探针（37 项，支持 `--strict` 0 SKIP 发布门）。
- **发布流水线**：`publish_dryrun.py`（94 项检查）、`RELEASE-CHECKLIST.md`（54 项命令+证据路径）、
  GitHub Actions 三 job（语法/治理、测试+硬门、发布就绪），所有可缺输入的门显式 SKIP 并点名。

### 修复（用户可感知）

- 综述切片质量：`tax__computer_science` 因模型把占位符当引用抄回导致正文被整句删除，已用确认大纲重编译（score 40 → 85）。
- 综述历史版本：16 个 `pruned` + 1 个 `missing` 墓碑版本按设计无正文，`repair-md` 只重建真丢失（含侧车）。
- 图内文字：矢量图区词层稀疏属于结构性限制，按"区域级允许清单 + 证据"登记，不放宽阈值。
- 导入失败可见：整页 0 译文且有块失败时记 `failed_pages`（旧实现会写空侧车并报成功）。

### 验证

- `pytest` 全绿（760+ 项）；11 条门禁全过（含新增 W34b 全库不变量普查、W36 隔离子进程、W65 错误可观测）；
  九类行为快照与 127 页指纹受控重取并留理由；`qa tasks` failures=0；用户场景回归 21 条（含墓碑/允许清单受控断言）。

## v1.45.1 — 2026-12-02（收口补丁：时区、身份、依赖姿态与启动器版本识别）

- **推荐结果不再随机器时区漂移**：arXiv 发布时间按 UTC 解析、年份过滤用 UTC 年；评分快照在四位小数精度下零变化。
- **对外请求的身份统一**：User-Agent 与联系邮箱收敛到单一模块，版本号自动跟随、可由配置覆盖（不再有三个写死的版本号）。
- **去重窗口口径修正**：推荐报告里写的"抑制天数"与实际过滤窗口改为同源。
- **PyYAML 回到可选依赖**：无 yaml 时的内置解析与 `yaml.safe_load` 在真实分类树上逐字段相等，并新增"两种解析分类结果逐字相同"的契约测试。
- **启动器版本识别**：复用前先取运行实例自报版本，不一致则先停再起——修掉"改完代码像没生效"的老问题。
- 快照器对版本号做语义归一，发版不再让快照基线假红。

## v1.45.0 — 2026-12-02（缺陷修复批次 + 子仓拆分解耦）

- **搬移文献失败不再半途而废**：目录 + meta + 侧车目录 + 索引反向迁移；撤不回来时明确报"需人工修复"，不再返回假成功。
- **只有元数据、没有 PDF 的文献也能跨方向改分类**（判据改为"迁移前声明了 PDF 才要求存在"）。
- **真源写盘原子化**：`meta.json` 等真源写入统一走原子写，且字节与旧实现完全相同。
- **超时真的生效**：亚秒级 `timeout` 不再被吞成 300 秒。
- **熔断与缓存修正**：熔断命中留痕并计入调用记录（不虚增预算）；熔断状态按库根隔离；缓存命中不再把内部键混进返回结果。
- **无密钥也能跑"纯逻辑"路径**：比较 / 合并 / 批量等场景改为惰性构造模型客户端。
- **分类严格模式（默认关）**：`explain` 给命中明细与警告；开启严格匹配后全库分类结果逐篇不变。
- **推荐与元数据修正**：经典推荐的放宽分支真的降门槛重查；arXiv 改 https；证据来源按实际来源记录，不再一律写 OpenAlex。
- **新增第 9 个可独立安装子仓**：把 arXiv 元数据解析抽成独立模块，打断两个子仓的双向依赖；9/9 子仓通过独立部署验收。
- 测试从 460 项扩到 520 项全绿；默认路径九类快照与行为指纹零漂移；离线包在真 Windows（无 Python、无 WSL）冒烟通过。

## v1.44.28 — 2026-11-26（几何改动后的侧车批量刷新 + 迁移侧车 doc_id 修正）

v1.44.26 的几何改动会让部分页的图卡矩形变化 ⇒ 图内文字侧车与当前卡对不上（W60 报红）。
按 W60 第一阶段判据先列**可疑页 245**，真比对后 **92 页真失配**，4 分片逐页重建（0 失败）⇒
`qa tasks` **pass=true / failures=0**（W60/W34/W51/W81/W35 全清）。
另：`relocate.move_paper()` 现在会把 `figures/`、`translations/` 里每个 json 的 `doc_id` 一起改
（T10 抓到 2 份侧车文件内 id 仍是旧的）；全库幂等修复 16 份 + `fig_sidecar_recount --apply` 对齐 2 份
⇒ T10=0、`qa tails` PASS。`pytest` 460 全绿（新增 1 条迁移测试）。
注：本轮 `qa tasks` 的 4 项 `Connection refused` 是服务未在跑，重启后全绿（非产品缺陷）。

## v1.44.27 — 2026-11-26（审计纠偏 + V12 抖重测 + cont_cross 补标记）

**纠偏**：上一轮"112 块矩形装不下文本"是**块级口径的假阳性**（坐标刻度/图例是竖排短标签），
改成**逐行判**（一行 ≥40 字却 <0.06 页宽）后 40 页抽样 **0 处**；`role_audit.py` 新增 `--deep`。
**V12**：有样本却 0 对齐时等 3s 重测一次、取更好结果（重测仍 0 照样判红），行里记 `retried`；
`qa reader` 复跑 pass。
**cont_cross**：新增 `_mark_cont_cross()`（开关 `ZJNOTE_CONT_CROSS_MARK`，**默认关**）——
给"合并出来的跨栏续排块"补标记（左半在右半下方 + 左末无句号 + 右首小写），只打标记不动几何；
定点 5 页块数不变、2 页补上标记。`pytest` 459 全绿（新增 3 条）。

## v1.44.26 — 2026-11-26（并块必须并行号/几何：修"矩形装不下文本"的块）

`merge_head_rows` / `merge_affil_fragments` 并块时只拼文本/并 rect，**没并行号** ⇒
`repair_geometry()` 按"只拥有的那 1 行"重算 ⇒ 矩形被缩（实测 IC p1：150 字的机构块只有 0.066 页宽）。
修法（开关 `ZJNOTE_META_GEOM`，默认开，`=0` 回滚）：并块逐项并 `line_ids` + rect 并集；
`repair_geometry` 对"只拥有 1 行且会缩掉 >40% 宽度"的块保留 claimed 矩形。
定点：IC p1 该块 0.066 → **0.820**（150 字）；8 页定向集矛盾块 2 → 1；定点 9 页 A/B **NO-CHANGE**。
`_BLOCKS_CACHE_VERSION` 312→313（旧块缓存失效）；`pytest` 456 全绿（新增 3 条）。

## v1.44.25 — 2026-11-26（meta 快照同步 + 3 个新切片补综述 + W81-b 回补）

**T7**：改分类/迁移后 `meta.json` 变了而 `documents.meta_json` 快照没变 ⇒ 新增
`classify._sync_meta_snapshot()`（`set_manual` 收尾自动调用）+ 全量幂等对齐；复核不一致 0 行。
**W51**：P2 扩树后 `ee.circuits` / `ee.semiconductor_devices` / `ee.power-devices` 三个切片
从未生成综述 → 逐切片 `survey compile` 生成 `#v001`（各 6 篇、30+ 引用、白名单外 0、score 84.77 起），
现在"仍无版本的 tax 切片 = 0"。
**W81-b**：`ml.agent/2609.29808` 用 arXiv 直查回补作者 `José Luis Pino`（题名一致），同步索引与快照。
迁移后视觉复核：三页"文字成词"全过（去粘连生效）；两条框重叠指控经 rect 复测为误报；
新量化一个真家族「矩形与文本自相矛盾」112 块/103 页（下一轮修）。

## v1.44.24 — 2026-11-26（手动改分类链路的可重复验证）

新增 `scripts/qa_tax_move_e2e.py`：真浏览器走"搜索→详情→两级选择→保存分类→迁移→列表/阅读器→迁回"，
断言 toast 文案、`doc_tax.topic`、`has_pdf`、阅读器可打开；实测 `ee.machines ↔ ee.drives` 两次迁移全过。
新增常跑门禁 **V70**（只验接线不动数据）：门类 17 项、换门类后方向联动（electronics→18）、
未选方向点保存有提示。`qa browser --only V51,V70` pass；`pytest` 全绿。

## v1.44.23 — 2026-11-26（手动改分类把文献搞废：根因修复 + 两篇善后）

**现象**：把两篇论文改到电气工程子分类、点"保存分类"后，分类没变且再打开报
`论文不存在: ml.efficiency/…`。**根因**：`relocate.move_paper` 先搬目录后写索引且无回滚，
并发写库撞 `database is locked` ⇒ 目录已改名、库里仍指旧路径；`classify.set_manual` 又吞掉失败
继续写 `doc_tax` 并返回 `ok=True`。

**修复**：索引更新收进单事务 + 20 次退避重试（`_db_move`）；失败**回滚目录/meta/侧车目录**并返回
`ok=False, rolled_back=True`；成功后校验 `pdf_path` 存在；`set_manual` 迁移失败立即中止（不写 `doc_tax`）。
新增 `scripts/repair_moved_docs.py`（dry-run 默认）并已修好用户两篇：现分别在 `ee.machines` / `ee.drives`，
`doc_tax` = 电气工程 / 电机与电器，API 验证可打开。新增 3 条单测（成功 / 回滚 / 中止）+ 真机往返验证。

## v1.44.21 — 2026-11-26（粘连文本转正：去粘连默认开 + 全库重抽到 lv=26）

`ZJNOTE_DEGLUE` 默认开、`LAYOUT_VERSION` 25→26，全库分片重抽（约 15.9k 页，5+4+4 分片，
0 失败；15,855 页已迁移，余 26 页后台补）。**真实库对照**：未迁移页粘连行 4.88% → 已迁移页 **1.89%**（降 2.6 倍）。
判据未动：只补"字符间隙 ≥0.30pt"处的空格、只改 `line.t`、去空白后必须与原文本完全一致；`ZJNOTE_DEGLUE=0` 一键回滚。

已知尾巴：块文本变化使部分图内文字/翻译侧车判"陈旧"（抽样 31/60），需一轮侧车重建后再跑四门。

## v1.44.20 — 2026-11-26（粘连文本：行级按字符间隙补空格，开关默认关）

`Fig.1|Thecomparisonofthetypicaledgedetectors…` 这类**整行无空格**的通病，真因是
`extract_words(x_tolerance=1.5)` 卡在该页 1.3–1.5pt 的词间间隙上。新增 `ZJNOTE_DEGLUE`：
取行 bbox 内字符、**间隙 ≥0.30pt 视为词边界**，只处理 ≥25 字母连写且拉丁占多数的行，
并要求"去掉空白后与原文本完全一致"。
定点 9→0 连写；30 页抽样 **65→3**，行数与去空白文本 **0 页差异**。
**默认关**：打开需 `LAYOUT_VERSION` 升版 + 全库重抽 + 侧车新鲜度复核 + 四门（方案见发布说明）。

## v1.44.19 — 2026-11-26（空框回收 + T8 判据修正 → `qa tasks` 全绿）

**空框回收**：759 条"框底下没有字"的图内文字（291 页）收回 `box_page`，保留 source/target，
补 `box_dropped="no_ink"`，重算 `renderable`。前端本就不画，数据从此与渲染契约一致；
W35 最后一条红（`fea-… p2 r2` 精确 6/17）随之消失。

**T8 修正**："没有框"不再算"越界"——`box_dropped=outside_region|no_ink`、`snap=unlocated`
三类条目 `renderable()` 为 False、根本不渲染，不可能"渲染成巨框"；只对"有框但框非法"判红。

**门禁**：`qa tasks` **pass=true / failures=0**（W60=0、W81 全 0、W35 全过）、`qa tails` PASS、
`qa para` PASS。附带记录：改数据脚本与门禁并发跑导致 2 页侧车被旧副本覆盖，已重建。

## v1.44.18 — 2026-11-26（B-3 加固：稳定重排 + 元信息钉槽）

`ZJNOTE_BAND_REORDER` 仍默认关（评测结论不变）。子带重排改成**只搬正文行**、元信息行钉在原槽位，
避免"重排改变相邻关系 → 页脚机构行被 `group_lines` 并块 → affiliation 判据失效 → 判 body"的级联。
定点 9 页 改善 2 / 不变 7 / **退化 0**；机构并块本身仍在，记为下一轮主修（级联起点在
`assemble_title`/`group_lines` 的续接判据）。

## v1.44.17 — 2026-11-26（P1 族 B 评测：不转正 + 两件 A/B 工具修口径）

**结论（零用户可见变化）**：`ZJNOTE_GUTTER_CANDIDATES`（B-1/B-2）在定点 9 页与黄金 40 页切片上
**零变化**，没有转正依据；`ZJNOTE_BAND_REORDER`（B-3）在定点页把页脚机构行并成一块、角色翻成
`body`（机构行被当正文送翻译）⇒ **退化，继续默认关**。

**闸门**：`reorder_lines_in_band` 新增"元信息带不重排"闸（只影响 B-3 开启时的路径）+ 2 条测试。

**A/B 工具修口径**：`--baseline shipped` 按族分（B 族 old 臂保持出厂 A 族默认，否则 A 族效果被记到
B 头上，实测把 `FEA p4` 的 `cap_in_body 1→2` 记错）；`--lv-offset` 隔离 `page_layout.cols_json`
（两臂共用一个 lv 会互相覆盖）；块文本落盘 + `scripts/ab_order_diff.py` 供顺序 diff。

门禁：`pytest` 445 全绿、`qa para` PASS、`qa reader` 4 跑 3 过（1 次 V12 渲染竞态，已记录）。

## v1.44.16 — 2026-11-26（图内文字侧车：拒绝空结果覆盖 + 存量丢失修复）

**数据保护（先于一切）**：`analyze_page` 落盘前新增闸门——版面**确有图卡**却一条都没识别出来、
而旧侧车还有文本 ⇒ **保留旧侧车原样**（连签名一起保留，UI 继续提示"点此重算"），不再静默覆盖成空。
裁图入口把 `page`/`rect` 强制归一化（现场真因：字符串页码 ⇒ `page - 1` 抛 `TypeError` ⇒
图区被当成"无内容"丢弃）。

**门禁 T10**：侧车 `stats` 必须等于内容本身（`regions` / `texts` 两个等式），自相矛盾即红——
2026-11-20 一次孤儿清理把 133 页清空却留着 `stats.texts=44/73/98`，此前**全程没有红灯**。
另加 `scripts/fig_sidecar_recount.py`（只改 `stats`，默认 dry-run）与 `sidecar_prune_regions.py`
的"整页清空需 `--allow-full-clear`"闸门。

**存量修复**：129 页（当前版面仍有图卡）逐页重建识别与译文；W60 的 8 页真失配复算后**归零**。

## v1.44.14 — 2026-11-25（P0 书目红线 + P1 阅读器判据 + P2 学科树 + P3 体验）

**P0 书目红线（先于一切）**：新增核验层（Crossref/arXiv/DataCite，含**容器记录剔除**——
假 DOI 会解析到期刊级记录、题名又恰好等于错题名，只按"解析成功+题名像"会把它钉死）；
题名刊头剔除、作者带多行整取；入库即核验 + `meta.bib` 台账；新增门禁 **T8**。
库内实测：FeFET 作者 5→**17**、AND-type 题名/作者 0→**22** + 正确 DOI、占位符 DOI 清空，
`bad_doi = 0`。详见 `docs/RELEASE-1.44.14.md`。

**P1 阅读器**：题注几何闸、正文续写救援、图卡解耦、图内文字拆分、公式角色、栏缝候选化+
越界不短路、band 内双栏重排——七个 `ZJNOTE_*` 开关，**默认关**（默认行为与 v1.44.13 一致）。
定点证据见发布说明；首个 30 页黄金 A/B 抓到并修正了一处真退化（真题注被降级）。

**P2 学科树**：11/13/27 → **16 门类 / 77 一级 / 177 方向**；自检脚本 + 12 条回归锁；
**防"扩树改派存量"**闸（`classify_all(force=False)`，实测 skipped_assigned 1,289/updated 169）；
弃权 + 新方向提案 + 手动跨学科迁移（改分类同时搬目录/doc_id/侧车）。用户点名的 5 篇全部归位。

**P3 体验**：下拉漂移（显式定位+跟随+视口夹取）、大纲区卡死（正文 106px→447px）、
思考档归一（读/写/回显）、问答空内容（token 下限 8000 + 空洞阶梯 + 失败留痕）、
推荐降级（Crossref 免密钥备源，不依赖用户申请 key）、术语建模失败可重试、图区识别并发（默认关）。

## v1.44.13 — 2026-11-25（W60 归零 + 图内文字译文全量恢复 + 两处底层修复）

**用户指示**：不限制当日 LLM，把 W60 归零扎实收尾。已把 `budget.daily_tokens` / `monthly_tokens`
置 **0（不限）**，然后完成三件事：

- **W60 归零**：全库只读复算（6 分片 / 2,089 页侧车 / 与 W60 同口径 0.002 容差）**desync = 0**。
  过程中的两处真修复：
  ① `figbind` 的"重渲卡图后同步 crop_rect"只按 `r{idx}` 匹配，图卡 idx 归一后会把**新卡矩形写进旧编号区域**
  （p6 的 r2 抄 r0、p8 的 r1 抄 r0）⇒ 现在先比 `rect`（容差 0.004）再写；
  ② 对 84 个 desync 页做定向重分析（翻译由新加的 carry-over 保护自动带回）。
- **译文全量恢复**：事故冲掉的 **1,054 页 / 6,139 条 prose** 已全部补回。
  `qa tasks` 口径实测：**W67 = 0**（每份侧车都 `stage=translated`）、**W39 = 0.10%**（94/94,050，阈值 2%）。
  剩余的 33 页"无中文"是 **symbol/code 类**（坐标轴刻度/代码），按设计就该保留原文。
- **`translate_strings` 批量失败的真根因**：模型对"重复条目/OCR 碎词"会漏项或合并，
  返回数组长度与输入不等 ⇒ 旧实现把**整批**判失败（0/N 全丢，正是用户"48 处一处没译"的同源病灶）。
  现在长度不匹配就**对半拆开递归重试**（≤4 层，单条兜底）；实测一页 33 条从 `0/33` → **33/33**。

门禁：`pytest` **364 passed**；`reader` ✅、`para` ✅、`ui` ✅、`tails` ✅（上一版实测）。

## v1.44.12 — 2026-11-25（两道防呆：预算耗尽不许重算 + 侧车重写不许丢译文）

> 本版是**事故修复**。为验证 W60 归零，我对全库跑了 `figures refresh`；当时**当日 token 预算已耗尽**
> （3,000,000 用满），`analyze_page(force=True)` 绕开缓存去调模型 → 调用失败 → 侧车被写成
> `stage=recognized` + 空译文。**1,054 页图内文字译文被冲掉（6,139 条 prose）**。本版加两道防呆，
> 并把该事故如实登记（不含数据恢复，恢复需要 LLM）。

- **`figures refresh` 预算前置检查**：跑之前先查 `llm.budget`，超限直接拒绝并**一个文件都不碰**
  （`figure sidecar: 拒绝重算 —— 已达当日 token 上限 …`）。此前它会在预算耗尽时"假装重算"。
- **`analyze_page` 写盘前把旧译文按 `source` 并回**：新结果没译文、旧结果有 ⇒ 保留旧的
  （译文只增不减；除非用户显式要求重译）。这条直接防住"重算把译文冲掉"。
- 数据现状（如实）：`data/figures` 2,089 页侧车中 **1,054 页零中文译文**；`qa tasks` 的 W67/W39
  因此报红（1,027 页 `recognized` / 54.5% 无译文），属**本次事故的后果**，不是代码回归。
- W60 **未归零**：最后一次 `qa tasks` 报 **288 处**。原因两条：①侧车重算依赖 LLM（预算耗尽即失败）；
  ②`crop_rect` 的墨迹拟合不幂等，反复重算会持续产生新的细微差异。

## v1.44.11 — 2026-11-25（跨栏行合并加"行尾连字符"守卫；收尾汇报）

- `_join_flow_run` 新增守卫：若同基线的**左片段以 `-` 收尾**（换行连字符），不合并成通栏行。
  现场（FeFET p1）：左栏末行 `… require real-time and accu-` 与右栏首行 `accumulate…` 同基线且
  两截都贴缝，旧 `touch` 判据会把两条**栏内行**并成通栏行。已确认两处"通栏摘要"页
  （`2609.36111 p1` 1,694 字、`2609.30914 p1` 503 字）合并不受影响。
- 该页剩余的两处半句块来自**文本层缺陷**（pdfplumber 把两栏词流并成一条 line、且 `Figure 1` 题注
  无空格），已在 RELEASE-1.44.3 §6 登记为已知残余，不在本版强行处理。
- 门禁：`pytest` **364 passed**、`reader` ✅（V1 1.19%、V2 0、V3 2/12、G8 100%）、`para` ✅、`ui` ✅、`tails` ✅。

## v1.44.10 — 2026-11-25（重新导入不再把作者写空 + meta_json 快照回写，tails 复绿）

- **`import_` 写 `meta.json` 前与既有文件合并**：新值为空、旧值非空 ⇒ 保留旧
  `authors`/`authors_source`。现场：48 篇"DB 有作者、文件被写成 `[]`+空来源"（`/Author` 缺失的
  PDF 每次重导都会算出空作者）。这是 W81-d 反复出现的根因。
- 数据修复：`documents.meta_json` 快照按 `meta.json` 回写 **49 篇**（文件即真相），
  `qa tails` 的 T7 由 49 行 → **0**，`tails` 复绿。
- W60（侧车 `crop_rect` 与当前图卡不一致）持续下降（583 → 552 → 继续），
  全库 `figures refresh` 后台运行中（已重算 **183** 页）。

## v1.44.9 — 2026-11-25（图卡身份去重 + 数据面尾巴清理：W76/W38/W81-d 归零，W34 修复，W60 续清）

- **同一张卡被登记两次**（`layout.normalize_card_idx` 新增去重）：`ml.training/2605.05049 p5` 的
  `b0`/`b1` 都是 `caption`、`fig.idx=1`、矩形完全相同 ⇒ W34 判"两卡绑同一图区"，侧车 r1/r2 退化
  成同一个矩形（前端按 idx 取图区会拿错）。现在按"矩形完全一致（1e-4）"去重，保留题注文本/行数
  更多的那个，另一个摘卡并标 `junk`（`fig_dropped.drop_reason=duplicate_card_same_rect`）。
- 数据面清理（脚本级，无产品逻辑改动）：
  * `meta.json` 作者按 DB 回写 **48 篇**（此前 DB 有作者、文件为 0，W81-d 因此判"不可追踪"）；
  * 非论文文档（期刊目次）补 `meta_incomplete`（W81-d 4 → **0**）；
  * 删除半套裁图 1 处（W76 → **0**）与**游离裁图 2,637 个**（同页重复图 249 组，W38 → **0**）；
  * `figures refresh` 重算 `ml.training/2605.05049`（7 页）与 `ml.moe/2206.03382`（12 页），
    两页侧车恢复为**两个不同**的 `crop_rect`。
- W60（侧车 `crop_rect` 与当前图卡不一致）**583 → 552**，全库 `figures refresh` 仍在后台跑。

## v1.44.8 — 2026-11-25（`qa tasks` 可跑完：W60 读版面上限 + 整门打点，并如实登记 5 项尾巴）

- **W60 读版面页数上限**（`MAX_LAYOUT60=40`）：图卡几何一改，几乎每个图侧车都变"manifest 与
  crop 不一致"，旧实现会逐页 `page_blocks`（1,500+ 页）⇒ W60 单项 20+ 分钟。现在只重算前 40 页，
  其余记 `layout_skipped` 并**保留 suspects 计数**（趋势可见，门禁不假绿）。
- `qa tasks` 返回体新增 `elapsed_s`（整门耗时），便于以后按时间归因。
- 首次完整跑出结论（约 20 min），**如实登记的 5 项尾巴**：
  ① W60 `crop_rect` 与当前图卡不一致 **583 处**（本轮图卡 idx/几何变更后侧车未重建）；
  ② W38 同页两张卡图片完全相同 1 对；③ W81-d 缺作者但未标 `meta_incomplete` 4 篇；
  ④ W76 半套裁图 1 处（`net.dc-network__2610.20981/p10_1.rect`）；⑤ W34 图卡语义 4 处。
  这些都需要 `figures refresh` / 元数据补标，属**数据面尾巴**，下一轮按页面清单清。

## v1.44.7 — 2026-11-25（W66 探针改"真实时间"会话：图内文字链路终于可量）

- `scripts/fig_visible_zh.py` 不再走 `render.reader()` 的 `--virtual-time-budget` DOM 快照，
  改为**真开浏览器、真点「图内文字」按钮、按墙钟等**（最多 30 s/卡），只看该卡自己的
  `__figStatus` / `.figzpanel li`。原因：虚拟时间预算是**整页时钟**，图内文字首次铺开要 ~15 s
  真实墙钟，加预算会让 `qa reader` 的 V12 七页"没有可见块"连红（两次回滚已记录）。
- 浮层条数判据修正：**面板没打开时读不到 `li`**（内容点开才填），旧判据把"读到 0"当成
  "说了 1 段却没列"（`2609.30914 p4` 假红）。现在只在面板确实打开时才硬对账。
- 实测：W66 五个抽样页**逐项一致**（`5 页 · 可见文字被译率 55/167`），其中
  `2609.30998 p13` 从"前端没有 `__figStatus`"变成 **22/22 热区、3/3 已译、0 待补译**。

## v1.44.6 — 2026-11-24（`qa tasks` 的 W65 不再拖死整门）

- **`figbench.measure` 增加总时长预算**（`budget_s`，默认 900 s）与 **45 s 每页硬超时**（原 90 s）：
  `qa tasks` 的 W65 曾因个别病理图页吃满 90 s，把整门拖到 **3600 s 超时**（v1.44.3 实测）。
  到预算即停、剩余页跳过，并在报告里置 `capped=true`（抽样结论照出，不假装扫全库）。
- `tasks` 的 W65 行同步输出 `capped`，便于审计"这次是不是被预算截断"。

## v1.44.5 — 2026-11-24（图内文字侧车复用契约 + 两处门禁口径）

- **侧车复用必须"同 id 且同几何"**（`figures.analyze_page`）：图卡 idx 归一后，旧侧车的 `r1`
  （原第 1 张卡）按 id 被复用给了**新 r1（第 2 张卡）**，该区 `crop_rect` 指向另一张图 ⇒
  前端 IoU 失配、图内文字一条不铺。现在几何对不上就丢弃该区缓存并重算（实测 p13 的
  `r0/r1` 恢复为两张卡各自的矩形）。
- **`__figTextProbe` 预算 8s → 30s**（`app.js` 调用点）：冷缓存首次"识别+翻译+铺热区"实测 15 s。
- **W65 前提数据化**：题注已绑定时 `capAuto=0` 是正确结果，不再判红。
- **V40 豁免无学科数据**：探针新增 `noTax`/`pendingTax`，判据改为 `badges ≥ cards − noTax`。
- **两处回滚（有证据）**：`render.BUDGET_DEFAULT` 18s→60s 会让 V12 七页"没有可见块"；
  `__figTextProbe` 里"等卡片 20 s"会把探针快照推到虚拟时间预算之外（同样 V12 连红）。
  说明：虚拟时间预算是**整页时钟**，加预算只能加在图内文字那一段。

## v1.44.4 — 2026-11-24（图内文字侧车与图卡身份的三处根治）

- **图内文字侧车签名纳入"块版面"**（`figures.page_sidecar_sig` 与 `analyze_page` 两处必须同口径）：
  块角色/矩形一变，侧车里的文字锚点就过期，前端一条也铺不出来（`__figStatus.total = 0`）。
- **图卡 `fig.idx` 按页归一到 0..N-1**（`layout.normalize_card_idx`）：某页 `r0` 卡被准入撤销后，
  其余卡保留原编号（1、2），而前端按 `regions[idx]` **位置**取图区 ⇒ 取错/越界。
- **`/doc/figure_img` 内容指纹兜底**：idx 归一后磁盘上仍是旧文件名（`p13_1.png`），
  请求 `idx=0` 会 404 ⇒ 卡片显示"图未生成"。现在按前端带的 `v=<sha8>` 反查同页卡图。
- 门禁：`pytest` 364 passed、`reader`、`para` 全绿（`ui` 的 p13 三项另见 RELEASE 说明）。

## v1.44.3 — 2026-11-24（A3 栏间续排根治 + 存量尾巴清零 + 用户侧 15 条复验）

- **A3 定版（真根治）**：`layout.reorder_body_columns` 按"页首通栏带 + 两栏正文带"重排阅读顺序
  （开关 `ZJNOTE_BAND_ORDER`），并校准行上的 `c`；五道硬门保证只在"作者带 + 双栏正文"的干净页生效。
  `split_cross_gutter_blocks` 增加"续排不拆"守卫（`ZJ_XGUT_CONT`）+ 1,200 字体积上限。
  现场页 `math.optimization/2609.30914 p1`：**14 块 → 11 块**，`…where BQPhy replaces native Julia…`
  合成一块；reader 门 **V1 2.35% → 1.25%**、V2 0、V3 2/12、G8 100%。
- **修掉两个被 A/B 逼出来的既有缺陷**：①`repair_geometry()` 用列表下标当行号（重排后 rect 错位，
  点击/高亮全偏）；②`figfind.proposals()` 一页被调 3 次（+32% 冷启）→ 两级记忆化后回到 **+3%**。
- **门禁假红**：`qa reader` 的 G8 用裸 `block_id` 当跨页键（恒 0%）；"是否需刷新 sidecar"只比 id 集合。
  都改为"(页, block_id)" / "(block_id, 源文前 40 字)"；V1/V2/V3 补"数值数据行不是句子"口径。
- **存量尾巴**：术语 **18 篇 / 177 页 / 802,461 tokens** 全量补算（缺术语页 0、sig 不一致 0）；
  作者补写 6 篇（新增空格分隔作者行规则 + 单位/厂商过滤 + 分隔证据置信度）；综述标题修 **10 个版本**
  （`col--*` 集合综述改从 `collections.name` 回捞）；新增 `scripts/trans_refresh.py` 清译文 sidecar 对齐。
- **用户侧 15 条复验**：`scripts/round44_accept.py` 走 HTTP 用户路径，**12 项 11 PASS**
  （唯一 FAIL 为 `FeFET` 行级抽取残余，已登记）。

## v1.44.2 — 2026-11-23（v1.44 收尾：验收复核 + 术语补算工具 + 视觉双验）

- **新增 `scripts/terms_backfill.py`**：给"有译文、无本文术语"的页补术语并重译（可断点、可限量、记账 token）。
  小批量实测：**2 篇 / 6 页 / 23,824 tokens**（建词条 35、40 条）；全量 26 篇 232 页一条命令可续。
- **视觉子代理逐页复核**（4 页真图）：混合"上通栏+下双栏"仅 `fefet-p1`/`fefet-p2`；`operator-p4`/`fea-p3` 为标准双栏
  且 `operator-p4` 确有 TABLE II 与 2 处公式；**4 页均无窄侧栏** ⇒ 修正了"A3 应针对窄侧栏"的假设。
- **验收复核**：`pytest` 362 passed；`availability_check` 14/14；`library_sweep` 尾巴 **0**
  （layout 落后/孤儿行/旧标签/空译页全 0）。
- **如实记录未完成项**：A3 带状版式（默认关，需按"通栏图+双栏带边界"重做）、
  术语全量 232 页、图侧车 re-admit、`qa tails`/11 门全量（本版以绝对计数+可用性自测替代）。

## v1.44.1 — 2026-11-23（A5 公式带否决 + 综述 UI 三项 + 作者补写）

- **A5 图/公式准入**：`figbind.veto()` 新增 `math_band`（矩形内文本数学符号+数字 ≥35% 且无句末标点 ⇒ 不收卡，
  `ZJNOTE_FIG_ADMIT_V2` 默认开）。G 金标 200 页：**语义退化 0**、改善 24；`moe-hub p5` 图卡 3→5（召回提升）。
- **综述 UI**：①轮询改**原地更新徽标**（不再重建 `#s-slices`，修"下拉几秒自动收回"）+ 单飞锁 + hidden/悬停跳过；
  ②`select()` 同 slug 幂等（修"生成大纲后整页卡死"的重入源）；③新增 `DELETE /survey/proposals?stale_only=true`
  + UI"清理过期提案"（保留 1 条审计；实测删 2 留 1）；④`openMore()` portal 到 body + 按按钮定位 + 翻转/夹紧，
  `.menu` z-index 60→300（修"更多菜单被遮挡"）。
- **作者补写**：`ingest authors --backfill` 真跑（只写 ≥2 位；实测作者分布 0 位 **7** / 1 位 **88** / ≥2 位 **1364**，
  较上一版减少 40 篇"<2 位"）。
- **A3 带状版式（诚实交代）**：实现了分带栏缝检测 `detect_body_gutters()`，但对用户点名的"窄左栏 + 宽右栏"
  混合页（IC p1 / FEA p4）**检不出栏缝**（左栏太稀疏、通栏摘要行跨缝）⇒ **默认关**（`ZJNOTE_COLUMNS_V3=0`），
  代码保留、等后续按"文档强标志"定向开启。**本版不宣称修好这两页**。

## v1.44.0 — 2026-11-23（v1.44 首批：阅读器几何/幻影表/翻译编排/作者/综述标题/思考档/推荐降级）

> 目标：按"定点 → 小批量 → 全量"三阶 A/B，把用户本轮试用反馈的机制漏洞逐条堵住；
> **已定型模块行为改动为 0**（DeepSeek 路径 prompt 未动、G 金标 200 页 0 退化）。

- **阅读器几何（A1/A2）**：`page_blocks` 末段新增两道**后置硬约束**——
  `_split_cross_gutter_blocks()`（跨栏块按侧拆开）与 `_split_banner_transitions()`（"短横幅行 → 长正文行"拆分，
  修"摘要混入作者块"）；新增 `detect_body_gutter()` 几何空带检测（不假设栏缝位置，仅用于分组）。
  A/B：S 样本 9 页 改善 1/不变 8/退化 0；G 金标 **200 页 改善 7/不变 193/退化 0**。
- **幻影表治理（A4）**：`tables.table_struct_ok()`（≥2×2、非空≥60%、单元格中位≤18 字、句读结尾≤30%）；
  `attach_tables` 结构不达标不挂；`layout._demote_phantom_tables()` 末段统一降级
  （先文本语义：≥25 词且（句末≥2 或逗号≥3）⇒ 正文；再结构）。
  定点：Operator-Level p4 3→1、p5 1→0、FeFET p1 1→0、IC p1 1→0；
  A/B：S 样本 改善 4/不变 5/退化 0；G 金标 **改善 24/不变 176/退化 0**。
- **翻译编排（B1/B3/B4）**：`batch.run` 页循环前显式 `build_terms`（失败重试 1 次，记 `terms_failed` 但不写
  `_TERMS_TRIED`）；`translate_strings` ≤20 条分批 + `max_tokens=clamp(600,60n+200,4000)` + 失败退避重试 +
  仍失败抛 `TranslateStringsPartial`（不再静默返回原文）；`figures` 的 `stage` 按 **prose 覆盖率**判定
  （有未译 ⇒ `partial` + 逐 region `untranslated`）。
- **作者信息（C）**：新增 `zjnote/ingest/authors.py` 三级回退（`pdf-meta` → `xmp dc:creator` → 首页文本），
  处理逗号/空格/粘连三种真实写法 + 标题词过滤 + 作者区窗口；置信度 high/medium/low，
  `backfill` 默认**不写 low**（宁缺勿错）；CLI `zjnote ingest authors [--backfill] [--llm] [--limit]`。
  实测目标集 135 篇：≥2 位 59 篇（high 10/medium 30/low 19），默认写回 40 篇。
- **综述标题（D1）**：`runs._recover_title()`（sidecar → slice.title → 邻版 frontmatter → slug），
  `repair_missing_markdown` 用它拼 H1；新增 `zjnote survey fix-titles [--apply] [--slug]`；
  已修 `tax__computer_science` v020/v021（H1 与 sidecar title = "计算机科学与技术 · 学科切片综述"）。
- **思考档与外部模型（E）**：问答页统一 3 档（off/low/high）；`Settings.route` 把遗留 `medium/mid/normal`
  归一为 `high`；`_extract_text` 空 `content` 回退 `reasoning_content`；`chat()` 空内容按 finish 原因
  友好重试（length ⇒ max_tokens×2；stop ⇒ 降一档 thinking）；超时 180→300s（可按路由覆盖）；
  `max_tokens` 未配置时按模型能力 60%（≥3000）。
- **推荐降级（F）**：`classics.py` 按方向记 `degraded_topics` + 429/超时退避重试 2 次；
  前端只有整块降级才显示大提示，否则显示"N 个方向用了缓存"。

**质量门**：`pytest` 362 passed；`availability_check` 14/14 PASS；缓存签名纳入新开关 +
`_BLOCKS_CACHE_VERSION 284→286`（避免旧块污染）。

## v1.43.1 — 2026-11-23（可用性事故修复：D37 来源全停用 / D38 网页打不开）

> 你点开 start.bat 看不到网页、设置页两个来源都写着「已停用」。这一版只修这两件事 +
> 把"能不能用"变成一条可复跑的自测。**根因都在我上一版之前埋的坑里，不是新引入的。**

- **D37（主因）配置写入没有隔离**：`settings_store._root()` 写死源码仓库根、不看 `ZJNOTE_HOME`
  ⇒ **在库副本上点一次设置页"保存"，写的是真库的 `zjnote.json`**（与此前版本同类）。
  后果：`deepseek-official.enabled` 被写成 false；`nanhuinfer.base_url` 被写成
  `http://127.0.0.1:8788/maas/v1`（**本服务自己的端口**，必然连不上）。
  修：`_root()` 复用 `config._library_root()`；新增 `tests/test_round43_config_isolation.py`（5 条，
  含"副本写配置后真库逐字节不变"）。
- **D37 ②设置页凭表单快照覆盖真值**：`enabled`/`base_url` 无条件随保存发送 ⇒ 任何渲染时序异常都会
  静默关来源/改地址。修：只在用户**真动过**复选框时发送 `enabled`；`base_url` 为空不发送；
  服务端每次写 provider 追加 `data/logs/config-changes.jsonl`（不含密钥）。实测：真页面点两次"保存"，
  `enabled`/`base_url`/`routes`/`budget` 全部不变。
- **D38 启动器"说一句 started 就走"**：`start.sh --daemon` 不再立刻返回，而是**等到健康检查通过**
  才报就绪（默认 90 s，`ZJNOTE_READY_TIMEOUT` 可调），进程中途死掉立即停止等待，等不到就打印日志尾巴
  并**退回前台**（前台进程活在本调用里 ⇒ WSL 不会回收实例 ⇒ 页面一定打得开）。
  实测 `./start.sh --daemon` **9 s** 就绪。`--check` 新增**配置体检**（谁被停用 / base_url 是否指向自己 / 是否全停用）。
- **新增 `scripts/availability_check.py`**：一条命令的全链路可用性自测（9 段 17 项：服务/库/来源真实连通/
  配置/问答真跑/阅读器/综述/导入/后台），本次 **17/17 PASS，19.4 s**，产物 `data/qa/availability/*.json`。
- **新增 `scripts/ui_snapshot.py`**：真页面截图（含逐来源"测试连接"），供视觉复核；
  本轮由 flash 视觉子代理原生读图确认"两来源均显示已连通、无已停用字样、无报错横幅"。
- **恢复用户配置**：两来源均 `enabled:true`，`api_key_ref` 直指 `secrets.json`（消除 env 分叉告警），
  `nanhuinfer.base_url` 回 `https://api.deepseek.com/v1`（实测 6 个模型）。
  改前配置留档 `archive/zjnote.json.before-provider-fix-*`。

## v1.43.0 — 2026-11-23（收尾：D32 根因修复 / 反爬脏条目清零 / 交叉矩阵独立上下文）

> 你要求"这种半成品尾巴不要留下"。这一版把三处真尾巴做完，AGPL 按你的要求继续留着。

- **D32 根治**（产品改动，最小化）：`zjnote survey repair-md` 现在**正文与 `.json` 清单一次补齐**。
  此前只重建 md，侧车仍缺 ⇒ `qa tasks` 的 W56（判据 `path.with_suffix(".json").is_file()`）立刻红，
  还得再手工跑脚本。新增 `runs.build_manifest_from_row()` / `runs.ensure_manifest()`（幂等，
  库里没存的字段写空值 + `backfilled`，不编造），`scripts/survey_backfill_manifest.py` 改调同一函数（单一真源）。
  新增 `tests/test_round43_repair_sidecar.py`（4 条，`tmp_path` 最小库）：双缺同补 / 仅缺侧车时正文逐字节不变 /
  幂等 + `--dry-run` 不落盘 / 墓碑不复活。真库实测 `repair-md --dry-run` = `to_rebuild: []`、
  `survey_backfill_manifest.py` = `candidates: 0`。
- **反爬脏条目清零（4 条，不是 2 条）**：除你点名的两条 `has_pdf=0`，还查出两条 `has_pdf=1` 的同类脏数据——
  它们的 `paper.pdf` 其实是反爬网页（`file` 判 `HTML document`，419 B / 5,559 B），且**已进检索**（各 2 chunk + 1 doc_tax）。
  处置：`archive/round43-dirty-entries/<doc_id>/` 存 `impact.json` + `row.json` + 文件副本后，
  走产品 `DELETE /paper?force=true` 删除 ⇒ 残留 0；`documents 1452 = has_pdf 1452`、
  `chunks 75,555 = chunks_fts 75,555`、`survey_slices.stale` 归 0。
- **交叉矩阵：每格独立浏览器上下文**：原"一个 context + 每格 reload"停在 43–44/49，
  真因是共享 context 的弹层/滚动/累积 console 错误互相污染。新增 `run_cross_matrix()`：
  每格 `new_context()` → 导航点击 → 等 `#view-<tab>.active` → 状态准备 → 点代表控件 → 关上下文，
  错误与 POST 计数按格独立，点不动时退化并标 `fallback`/`blocked`。实测见 `data/qa/round42/controls-cross.json`。
- **库内版本一致化 229 → 0**（新增 `scripts/library_sweep.py`，四类**绝对计数**）：
  ① `page_layout.lv` 落后 27 页/7 篇 → **0**：其中 6 篇 OFC slides 会让 pdfminer 卡死（120 s 超时 kill 后零页），
  新增 **fitz 兜底**（`pdfsrc.fitz_word_pages` + `rag/index._FitzPage` 适配层，同一套栏判定算法吃两种后端；
  实测 3 页 1.0–1.6 s；`m3m.3` 因连 fitz 都慢为 157 s 一次性成本），`zjnote index reflow` 加 `--pdf-timeout`；
  ② 孤儿 `page_layout`/`page_tables` 14 行 → **0**；③ 退役标签 197 个/195 篇 → **0**（`model-perf→ml.efficiency`、
  `dc-network→net.dc-network`，用产品自己的 `taxonomy.map_legacy`，映射到哨兵 `unclassified` 的直接丢弃）；
  ④ "空译页 3" 经查是**口径错**（table/空源/`skip_reason=meta` 按设计不译）⇒ `zjnote/qa/tails.py` 与脚本同时改为
  "**该有**译文却空着"口径 → **0**。
- **交叉矩阵 43–44/49 → 49/49**（每格独立浏览器上下文 `run_cross_matrix()`）；顺带修掉三处选择器写错
  （notes 的 `#n-q` 实为 `#n-filter`、"打开一条"实为跳阅读器、reader 术语面板真实入口是 `#r-gloss-doc`）。
- **`POST /doc/translate` 认 `force` 并落盘**（旧实现既不认 force 也不写 sidecar，"重翻一页"拿到的是缓存旧结果）。
- **反爬脏条目 4 条清零**（比点名多 2 条：`has_pdf=1` 但 `paper.pdf` 实为 419 B / 5,559 B 的 HTML），
  删前全部存档到 `archive/round43-dirty-entries/`；复核 documents 1452 = has_pdf = 磁盘 PDF、chunks = FTS。
- **D36 性能地雷（清尾巴时踩出来的）**：`qa audit` 由 15 s 涨到 **21 min**（100% CPU 不返回）——
  版面热路径有**三处** pdfplumber 入口（`tables.extract_page_tables` / `tables._page_data` /
  `pdfsrc.words`→`figtruth._word_boxes`），病理 PDF 在 `pdfminer.decompress_corrupted` 里死循环。
  新增 `zjnote/reading/pdfguard.py`（登记表 `data/qa/pathological-pdfs.json` + 子进程硬超时），
  并把早退**下沉到 `pdfsrc` 五个原语**（一处生效，figtruth/figbind/tables/layout 全免疫），
  表格超时结果也缓存 ⇒ 只慢一次。实测 `w1e.3` 首次 25 s → 之后 0.1 s，`audit` 回 **14.1 s**。
- **D35 W32 口径**：`qa tasks` 报"摘要是被切开的窄块"实为**取错块**（取 Abstract 标题的下一个 body，
  而该页 ICCV 版权条碎块 y0≈0.00 排在标题前）+ 摘要以项目链接收尾被判"没句号" ⇒
  改几何口径（标题下方+正文+最长块）并接受 URL 收尾；复测 7 页 `bad 0`。
- 守卫 `assert_isolated()` 超时放宽到 90 s（副本首请求要扫侧车，冷启动实测可达 60 s，曾把"服务没热"误判成"未隔离"）。

## v1.42.9 — 2026-11-22（隔离副本工具化：D31 / D31b；P2 在真隔离副本上复跑 97/101）

> 产品行为零变更：只改测试资产。你要求的"小幅度更改，直到完美"这轮收在**证据的可信度**上——
> 同一个数字（97/101）必须能在**安全的副本**上复现。

- **D31**：`tmp-lib` 这类"临时库副本"是**文件级**拷贝，而库的真相是**路径级**的
  （`documents.pdf_path` 1453 条、`survey_runs.path` 274 条指向真库）⇒ 在副本上删综述版本
  删的是**真库 markdown**（综述页整页空白，本轮复发 3 次，每次都用 `zjnote survey repair-md` 重建）。
- **D31b**：我写的隔离守卫 `assert_isolated()` 前两版是**失效开放**的——
  v1 读 `data["items"]`（接口实际返回 `data["runs"]`，恒 0 条 ⇒ 判"通过"）；
  v2 只抽最新 7 条（那 7 条正是副本里刚新建的，**采样偏差**）。
  v3 改为**库级全量核对**（只读打开副本 DB，全扫 `survey_runs.path` / `documents.pdf_path` /
  `note_path` / `page_tables.source_path`）+ 接口样本**不作为放行依据** + **拒真库本体**。
  实测：`iso-lib` 放行、`tmp-lib` 拒绝（274/1453/1453 条越界）、真库拒绝。
- **新脚本** `scripts/make_lib_copy.py`：真拷 `papers/`（不建软链）+ 改写库内路径列 + audit。
  第一版对每一列做 `LIKE` 扫描，`chunks.text`（1.6 GB / 7.5 万行）在 9p 上卡死 300 s；
  收敛到"像路径"的列后 **18 s** 完成（291 + 1454 + 1454 行）。
- **P2 复跑（隔离环境）**：`controls-iso.json` 静态 **97/101 = 96.0%**（含窄屏补测；
  有效分母 98 ⇒ 97/98 ≈ 99.0%）、四分类账 点到 97 / 不可点 3 / 状态依赖 1 / **缺口 0**、
  动态 168、交叉 43/49、JS 错误 **0**；判定逻辑同时改为**四分类账**并把"窄屏补测点到的"算作已覆盖。

## v1.42.8 — 2026-11-22（v1.42 收口：静态控件 **68.3% → 96.0%**；D19 自愈）

> 你要求"接着磨 P2 状态依赖控件，小幅度更改，直到完美"。这一版只动测试脚本 +
> 一个自愈命令，产品行为零变更。

- **P2 静态控件 97/101 = 96.0%**（上一版 77.2%，本轮起点 68.3%）。四处"小改动"各解开一批：
  1. **`#r-back` 延后点击**：它是"返回文献池"，点了之后剩余 reader 控件全落到 papers 视图
     ⇒ 5 个"自动/单栏/双栏 + 上一栏/下一栏"被判 disabled（真因就是这个，不是控件坏了）。
  2. **点前恢复"对照"形态**：`[data-mode=flow]`（通读）会把版面三键与翻栏键一并 `disabled`
     ⇒ 点版面键之前先切回对照。reader 视图因此 **32/32 = 100%**。
  3. **导入弹层里的 10 个控件排到最后一批**（弹层会盖住整页），并**先切回文献池**再开弹层
     —— 之前它们一直 hidden，是因为跑到那里时页面已停在别的页签，`#p-import` 不可见。
  4. **已下线控件单独分类**：`papers.js:initBatchMenu()` 把 `#p-batchpop` 的 innerHTML 整体
     重写成 5 个 `[data-bk]` 按钮，`#p-batchtr` / `#p-translated` 在运行期**根本不存在**
     ⇒ 记为"已下线"，不再混进"工具没测到"。
- **有效分母**：101 − 2 个已下线 = 99；**97/99 + 窄屏补测 1（`#s-info-toggle` 只在 ≤1279px 可见，
  用 1100px 专门点了一次）= 98/99 ≈ 99%**。
- **动态控件 170 次点击 / 交叉矩阵 44/49 / JS 错误 0**。
- **D19 自愈**：新增 `zjnote survey repair-md [--dry-run]` —— 综述页空白（md 丢了但 DB 的
  `sections_json` 还在）从此一条命令修好；起因是本轮 accept 后又发现 `v020/v021` 的 md 再次消失。
- `pytest` 350 passed / 0 failed / 3 skipped。

## v1.42.7 — 2026-11-22（v1.42 版本线 L2 收口：静态覆盖 68.3% → **77.2%**）

> P2 最后一段打磨。核心是三件"状态播种"没做到位的事，全在脚本侧。

- **整轮扫描也播种**：此前只有 `--only-view` 会播种，整轮扫描里 `p-selall/p-seldel/p-batchtr/
  p-translated` 与 10 个 `imp-*` 必然是 hidden。现在**初始视图与每次切视图后都播种**
  （勾一篇→出现选择条；开"批量处理"→出现批量项；开"导入"→出现弹层内 10 个控件）。
- **展开器前置**：点折叠面板内的控件前先展开、且点击时**不再清理弹层**
  （清理会把刚展开的弹层关掉——这就是 imp-* 永远 hidden 的直接原因）。
- **新增两个开关**（只在**库副本**上使用，符合规划硬规则③）：
  `--allow-destructive`（破坏性控件也点；危险端点多半需要确认串，只会弹"确认串不匹配"）、
  `--file-chooser`（文件选择框也点，系统选择器被自动取消，只验"点得动+不报错"）。
- **阅读器用双栏文档**（`ml.agent/2610.04277`）：否则"上一栏/下一栏"永远是 disabled。
- **结果**：静态 **78/101 = 77.2%**（此前 68.3%）；动态 154 次点击；交叉矩阵 43/49；
  **JS 错误 0**、点击失败 0。剩余 23 个：折叠容器内 12（弹层时序）、`disabled` 5、
  运行期重渲染后无 id 5、样式隐藏 1——**逐条登记，不冒充"已验证"**。

## v1.42.6 — 2026-11-22（v1.42 版本线 L2 收尾：7 页签 × 7 状态机交叉矩阵）

> 规划里"7 × 7 交叉"此前只做到 7 × 2。本版把矩阵建起来，49 格逐格判定。

- **`scripts/ui_controls.py` 新增阶段 D**：每个 (页签, 状态) 先"把界面推进到该状态"，
  再点该状态下的代表控件，逐格记 `ok / skipped / fallback / error`。
  覆盖：papers（默认/勾选/批量菜单/详情/搜索/排序/导入弹层）、reader（默认/翻页/缩放/双栏/更多/术语/通读）、
  ask（默认/聚焦/来源/模型/思考档/历史/发送前）、survey（默认/版本/大纲/更多/信息区/正文两档）、
  notes（默认/搜索/清空/滚动/空态/打开/回读）、recommend（默认/勾选/历史/滚动/生成前/回看/多选条）、
  settings（默认/来源表单/路由/预算/缓存/兴趣/术语开关）。
- **结果**：49 格中 **45 格点到且无错**（3 格用 fallback 并标注）、4 格被状态时序挡住
  （菜单遮挡 / 节点重绘 / 列表未渲染）；**JS 错误 0**。
- **`--cross-only`**：交叉矩阵可单独跑（170 s），迭代选择器时不必每次重跑静态/动态两段。
- 两条自省教训写进脚本注释：①按"想象中的 id"写选择器 ⇒ ask 整列 7 格假失败；
  ②用 hash 直跳切页签 ⇒ `view.active` 还是 papers，40 格超时。**先读真实 DOM 再写选择器。**
- **D30（测试卫生）**：`tests/conftest.py` 加**会话级配置护栏**——跑测前快照 `zjnote.json`/`secrets.json`，
  结束后原样还原。起因：实测跑一次 `pytest` 之后真库配置多出
  `translate: {skip_refs, skip_appendix, doc_terms:false}`（有测试用 `create_app(load_settings())`
  建了真库 client 并走到设置写入）。护栏加上后实测：**跑完 pytest 配置零漂移**。

## v1.42.5 — 2026-11-22（v1.42 版本线根治：孤儿目录体检 + 设置逐层合并）

> 两处"静默数据损坏"的**根治**，都带回归测试。本版之后 `qa tasks` 的 W44/W78-d 不再靠人工修。

- **D24/D27 根治：孤儿目录可体检、可一键补登记**。`ingest/repair.py` 新增
  `orphans()`（只读扫描"磁盘有 `paper.pdf`、`documents` 无行"）与
  `register_orphans()`（走正常 `import_pdf` 补登记；**中间目录与无 PDF 目录自动跳过**并报原因），
  CLI 侧：`zjnote ingest health --orphans` / `--register [--dry-run]`。
  实测：造一个合成孤儿 → `--orphans` 能列出（含 `duplicate_of` 标注）、`--register --dry-run`
  只出计划不动库。
- **D29 根治：`PUT /settings` 改为逐层合并**。旧实现 `{**old, **new}` 是浅合并，
  设置页保存一次就会删掉同级里表单没渲染的键——实测丢过 `routes.ask.max_tokens`
  与 `translate.doc_terms`，而且**经 API 读回来是默认值**，肉眼完全看不出丢过。
  现在第二层是 dict 就继续并。**回归测试**：`tests/test_round42_orphans.py` 三条（孤儿扫描 / dry-run 不改库 / 合并保留同级键）。
- 顺带把 `GET /settings` 的 `translate.doc_terms` 回填生效值（v1.42.4 的 D28 已修，本版补测通过）。

## v1.42.4 — 2026-11-22（v1.42 版本线补漏：设置页"看不见就等于被关掉"）

> 迭代到这一版，问题已经不在"功能对不对"，而在"**门禁自己在改真库配置**"和
> "**设置页读不到生效值 ⇒ 保存一次就把功能关掉**"。

- **D28：设置页的「术语表」勾选框永远未勾选** ⇒ 用户点一次「保存」就把 `doc_terms=false`
  写进配置，术语功能被静默关闭（`qa tasks` 的 W78-d 反复报"术语表默认关"）。
  根因：`GET /api/v1/settings` 的 `translate` 段只回**用户覆盖**，而 `doc_terms` 不在默认表里，
  前端 `tr.doc_terms === undefined ? true` 拿不到值。修法：GET 回**生效值**
  （缺省 = 开，与 `reading/docterms.py` 的 `cfg.get("doc_terms", True)` 一致）。
- **D24/D27：导入不是原子的，会留孤儿目录**。本轮实证两次：
  ① `papers/unclassified/2611.22215`（有 PDF、无库行）；② `papers/ml.training/2611.22215`
  （我的重导入在"分类校正 → 目录搬家"后留下的**中间目录**）。
  处置：真论文按正常管线重导入为 `ml.training/communicate-the-change-…-382065`（209 块），
  两个残留目录都移入 `archive/orphans-2026-11-22/`（**不删除**）。
  **建议**：`ingest health` 增"有 paper.pdf 无库行"体检 + 一键登记；搬家后清理旧目录。
- **D26：`qa tasks` 的 W56 需要 manifest 而 `survey_backfill_manifest.py` 要手动跑**。
  本轮两次重建 md 后都得补 manifest，已按门禁提示执行（`--apply` 写 2 个）。
- **D29：Chrome 门（`qa ui` / `qa browser`）会改真库配置**——新增的 `config_guard` 当场抓到
  `routes.ask.max_tokens: 3000 → None`（设置页"路由"表格保存时丢掉表单外的键），
  以及此前的 `translate.doc_terms=false`。已按快照恢复。
  **建议**：门禁跑在库副本上（`ZJNOTE_HOME` 指副本），或跑完 `config_guard diff` 强制复原。

## v1.42.3 — 2026-11-22（v1.42 版本线收口：孤儿目录归位 + 引用锚点可追溯 + 配置回滚）

> 三件事都来自"门禁把真问题摊在桌面上"，而不是新功能。

- **孤儿目录归位（D24）**：`papers/unclassified/2611.22215` 有 `paper.pdf`、有 `meta.json`（含真实
  arXiv 号与标题），但 `documents` 里**没有这一行**。按正常管线重新导入：
  `import_pdf(domain="auto")` → `ml.training/communicate-the-change-…-382065`（209 个检索块、
  `doc_tax` 为 `computer_science/machine_learning/ml.training`），旧目录移入
  `archive/orphans-2026-11-22/`（非删除）。**根因**：导入是"先落文件、后建库行"，
  中途被打断（任务取消 / 进程重启）就留下孤儿目录，且**没有任何自愈或提示**。
- **本地导入不再丢 arXiv 号（D25 配套）**：`import_pdf` 只从**文件名/标题**猜 arXiv 号，
  而本地 PDF 常被存成 `paper.pdf` ⇒ 新导入的这篇 `arxiv=""`、`year=null`。
  本次按同目录旧 `meta.json` 补回 `arxiv/year/url` 并 `index sync-meta`。
- **引用锚点可追溯（D25）**：模型常把 **arXiv 号**当引用键写（`[[@2611.22215]]`），
  而库里锚点是 `ckey`/`bibkey` ⇒ 提案与正文里全是死链（`qa tasks` W53 报"锚点不在库内"）。
  新增 `survey/compile.normalize_cites()`：**只在白名单外**把 arXiv 号映射回该篇的 `ckey`
  （含去版本号），未知键**保持原样**不掩盖问题；`slices` 记录补 `arxiv` 字段供映射；
  `propose()` 与 `compile_slice()` 落库前统一归一化。
- **配置回滚（D23）**：`zjnote.json` 的 `translate` 段（`skip_refs/skip_appendix/doc_terms=false`）
  是**本次会话里被自动化写进去的**——会话开始时的副本（23:32）里根本没有这一段。
  按"保持原状、不自作主张"处理：**移除该段**（原文件备份在
  `archive/zjnote.json.before-translate-restore`），`doc_terms` 回到代码默认（开）。

## v1.42.2 — 2026-11-22（v1.42 版本线收口：AGPL 边界收成单点，`release` 门转绿）

> 这是本轮最后一道红灯。做法**不是**"把检测放宽"，而是**把 AGPL 依赖收进一个可审计的单点**。

- **`zjnote/reading/pdfsrc.py` 成为整个运行时里唯一接触 PyMuPDF 的地方**：
  新增惰性直通 `fitz_available()` / `fitz_open()` / `fitz_rect()`（函数内导入，缺库即降级）；
  `reading/figtruth.py` 的 **4 处 `import fitz`** 全部改为调用它。
  **行为零变化**：三篇样本（图密/双栏/短篇）的 `word_rows / ink_rects / page_truth`
  输出与改前**逐字一致**（`data/qa/round42/figtruth-before.json` 对照）。
- **`qa release` 从"已知红"转为通过**：新增 `AGPL_ALLOW = ("zjnote/reading/pdfsrc.py",)`，
  且该文件**顶层** `import fitz` 依然判红（顶层导入等于"必装 AGPL"）；其余任何 `import fitz` 仍致命。
  结果里如实列在 `optional_agpl` 下，附"惰性/可选/缺失即降级"的理由。
- **文档同步**：README「许可与依赖」、`SECURITY.md`、`NOTICE` 三处都改成同一口径——
  "可选 AGPL、单点、缺失即降级"，并明确**仍未做**的事（真值层彻底切到 pdfium 后端 + 全库 A/B）。
- 验证：`pytest` 347 passed / 0 failed / 3 skipped；`qa audit --sample 60` failures=[]；
  `qa release` pass=true；figtruth 输出逐字一致。

## v1.42.1 — 2026-11-22（v1.42 版本线补测：契约 100% 覆盖抓到 1 处 500）

> v1.42.0 冻结后继续把"覆盖率"推到底（把 34 条写端点也在**完全隔离的副本库**上真跑），
> 随即抓到一处**功能性 500**。按"新版本=新文件"的纪律另起本版。

- **修复：手动指定学科分类一直是 500**（`ingest/classify.set_manual`）。SQL 的 `VALUES`
  写了 10 个值却只有 8 个占位符（`source` 既想用字面量 `'manual'` 又占了位置），
  而绑定传了 9 个 ⇒ 每次调用都 `sqlite3.ProgrammingError: uses 8, there are 9 supplied`，
  `POST /api/v1/paper/tax` **必 500**。修正占位符后实测：接口 200、`doc_tax` 正确落
  `source='manual'`、`meta.json.tax` 同步（真库/副本库均验证）。
  这个功能此前**完全不可用**，是"契约层把覆盖率推到 103/103 才暴露"的典型。
- **测试**：`test_round32.py::test_figure_prompt_differs_only_in_glossary_slot` 在样本**没有术语表**时
  前提不成立（两段术语区都是同一句兜底文案，`doc_terms` 的可见差异全落在派生自术语表的缩写块）
  ⇒ 改为 `pytest.skip`，不放宽断言。
- **测试资产**：契约套件新增 `--deep`（仅在完全隔离副本上运行破坏性端点）+ 全套夹具升级
  （有版本的切片、真笔记 id、collections/notes/paper-tax/cleanup 的 body）
  ⇒ **端点覆盖 103/103 = 100%**、**0 个 500**；`pytest` 347 passed / 0 failed / 3 skipped。

## v1.42.0 — 2026-11-22（v1.42 版本线 · 发布前全功能全链路测试）

> 这一版**不加功能**：把"敢不敢发"这件事用五套可复跑脚本量化下来，并修掉量出来的问题。

- **契约假成功收口（C1–C7）**：`DELETE /providers/{p}`、`/survey/runs/{id}`、`/notes/{id}`、
  `/cache/{key}`、`/recommend/history/{day}` 与 `POST /jobs/{id}/cancel`，以及
  `POST /providers/{p}/check` —— 对象不存在时全部返回 **200 + `ok:false`/`deleted:false`**，
  调用方（含前端 toast）分不清"删掉了"与"本来就没有"。现在统一 **404 + 可执行提示**。
- **数据一致性三处修复**：① 一篇文献（`ml.training/2611.11238`）有 PDF、有版面却 **0 切片**，
  检索永远搜不到 → 补建 125 条切片；② 领域重挂残留的 **54 条孤儿切片**（同一篇论文会被搜到两次）→ 清理；
  ③ 一个综述版本自称 `status=ok` 但 markdown 已丢 → 标 `missing`（下拉本来就过滤它）。
- **上传上限**：`POST /import/upload` 过去直接 `await request.body()`，上 GB 的文件会先整个进内存
  （本机 7.8 GB / 2 GB swap，v1.39.0 已实测过一次 OOM）。现在先看 `content-length`，
  超 **200 MB** 直接 413，并在无该头时用读后长度兜底。
- **文档与转义**：`docs/api-contracts.md` 只覆盖 41/88 路径（半更新）→ 从路由重导出（88 路径 / 103 操作）；
  README 写死的库规模 1454/15652/74807 已漂移 → 改为指向 `/api/v1/stats`；
  设置页兴趣模块的 `${e.message}` 是全仓 23 处 `innerHTML` 拼接里**唯一**没走 `esc()` 的一处 → 已修。
- **测试基建（本轮主要产出）**：
  `scripts/e2e_contract.py`（OpenAPI 枚举 103 操作 × 合法/非法/空 body 三类路径）、
  `scripts/roundtrip_check.py`（文件 ↔ 数据库六类往返对账）、
  `scripts/perf_battery.py`（**配对交替 + A/A 本底 + 三态判定**）、
  `scripts/soak_test.py`（90 min 三阶段持久性）、
  `scripts/release_quality.py`（回环/穿越/上传/密钥/XSS/文档/无障碍七段）、
  `scripts/e2e_round42.py`（一条命令复跑）。
- **测量学结论（已写入脚本注释与报告）**：分块采样的 A/A 噪声中位 **12.3%**、最大 **59.5%**；
  改成**配对交替**后进程内本底降到中位 **0.28%**、最大 **1.50%**；但**跨进程**比同一份代码
  仍能差 **11–13%**（文件型端点）——因此"零退化即红"不可执行，闸门定为
  **超 max(该端点 A/A 本底, 3%) 才红**，且必须叠加 A/A 对照与 ABBA 换臂。

## v1.41.1 — 2026-11-21（v1.41 · 四项尾巴收口）

- **图卡评分修好一维**：`figscore` 里 `edge` 键重复定义（Sobel 被边框墨迹覆盖），且 Sobel 的映射
  区间让它在实际取值上恒等于 1（常数、零信息）。改为**反向映射**（图内结构边密度低）后，
  冻结样本 AUC **0.9694 → 0.9799**，特征数 11 → 12。`SCORE_VERSION` 5→6，`calib.json` 已对齐。
- **新基建**：标定脚本保存完整特征并可产出冻结样本 ⇒ 权重改动从此能在**同一批样本**上重算 AUC
  （之前"0.9694 vs 0.9789"的对比其实是两个不同抽样，不可比）。
- **图区问题定性纠正**：`2511.16652` p1 的题注锚定卡 geometry 是**对的**（卡 rect == crop_rect，
  覆盖整张图）；真正的问题是那一页 **VLM 给的 bbox 落在空白像素上**。登记为独立一轮。
- **分类统计口径**：覆盖率分母剔除"门类没有方向"的论文并单列；但实测该项为 0 行，
  且 173 篇无 topic 的文档其实是 ML/系统类 —— **"补 7 个门类词表"这条路线对本库无效**，
  真瓶颈是 159 篇 `pending_topic` 的置信度阈值。

> 与 v1.41.0 相比：v1.41.0 记录里"B5 未修"的说法**已过时**，以本版为准。

## v1.41.0 — 2026-11-21（v1.41 · 尾巴清理轮）

- **增量综述不再丢正文**：接受提案后，未被改动的章节现在**逐字继承**（原来会被骨架覆盖、
  甚至整节丢失）；比当前章节短于 40% 的提案会被**质量闸挡下**并给出原因；
  落库的 markdown 与 sections 现在一致（原来会出现"页面 5,526 字、导出没有"）。
  实测同一切片：`groups` 保住、`intro 1436→1436`、`outlook 1454→2334`、综合分 84.8 → 87.58。
- **增量提案此前根本不可用**：模型 `finish=length` 返回空正文时不重试，导致提案永远是空的、
  apply 只能报"没有已接受的提案"。现在会关掉思考重试一次（实测 0 字 → 2,360/2,596 字）。
- **apply 的评分口径对齐编译路径**（补传 papers）：`coverage 0.70→0.77`、`freshness 0.85→0.95`。
- **分类不再要求"有笔记"**：`note="none"` 导入也能按标题+摘要正常分类，不再"先落 unclassified 再搬一次目录"。
- 消费过的提案会标成 `applied`，不再每隔一次就提示"有 N 条已接受的提案基于更早版本"。
- 清理：`.work/dist-trial` 139 MB、5 份 `stage=recognized` 侧车、3 个测试切片版本、占位元数据
  （`pages=XXXX-XXX` / `doi=…XXX…`）。
- **性能**：经四轮测量方法修正后，与 v1.38.1 **全部端点持平（±2%）**，无劣化；
  同时把"怎么正确比性能"的 4 条陷阱固化进 `scripts/perf_probe.py`。

> 此前版本说明里出现过的"search 37× 快 / layout 22× 快"**已撤回**：那是拿内存耗尽的缺陷态当基线。

## v1.40.0 — 2026-11-21（v1.40 · 缺陷修复轮）

- **设置页不再有"假开关"**：`recommend` / `ingest` / `retrieval` / `survey` / `server` 五段现在
  都能读到、也能写进 `zjnote.json`；写入**不认识的配置段会直接 400 并列出被拒字段**，
  不再"返回成功但悄悄丢弃"。
- **每日推荐不再恒空**：去重窗口默认 0 天（永久）→ **7 天**；候选不足时沿查询回退链累积
  （短语 AND → 全词 OR → 单最窄词）。实测主区从 **0 条 → 4 条**，且"推荐 → 一键入库 → 文献池立即可见"整链跑通。
- **推荐任务真的会重跑了**：`POST /recommend/run` 改用当前配置（原来用进程启动快照，
  设置改了不生效），并把 `force` 透传下去（原来收了参数却不传给执行体）。
- **精读笔记失败会说话了**：失败不再只埋在 `note` 字段里，而是进 `warnings`（软缺陷，不翻 `ok`）。
- **熔断器不再被一次 DNS 抖动打满**：只有"连上了但没回包"（超时 / 408 / 504）才熔断；
  `URLError`（域名解析失败、连接被拒）改走短退避 —— 原来一次瞬时抖动会让该路由被封 10 分钟。
- **年份不再猜"今年"**：元数据抽不到年份就留空（排序本来就把缺值排最后）。
  实测新导入的 `2405.20797` 正确显示 **2024**（修前会写成 2026）。
- **单块重译不会丢掉别人的修订**：`save_override` 的读-改-写全程持锁，落盘改原子替换。
- 接口语义修正：`POST /survey/decide` 传非法 `decision` 回 **400**（原来 500）、
  `entry_id` 不存在回 **404**（原来 200 + `ok:false`）；删除一条永不命中的重复 `GET /taxonomy` 路由。
- 门禁口径修正：`tasks` 的 W51 现在接受 `incremental` 作为当前版本（原来只认 `full`，
  导致"用户一接受增量提案，门禁就红"）。

> ⚠ **仍未修（已登记）**：`merge.apply` 生成的增量版会**丢掉未改动章节的正文**
> （实测引言 1,436 字 → 149 字、综合分 84.8 → 66.78）。在修好之前建议**不要**让增量版自动成为当前版本。
>
> ⚠ CHANGELOG 缺 v1.35.0–v1.38.0 四轮条目（未补，避免凭记忆写错）；见各自 `docs/RELEASE-*.md`。

## v1.39.0 — 2026-11-21（第三十九轮 · 系统级分析与优化轮）

> 本轮以**分析 / 优化 / 验收**为主，功能面只做"让本该生效的功能真的生效"的修复。

- **「用着用着就变卡」修掉了**：实测老化实例（连续 7h15m）RSS **5.72 GB**、宿主 7.8 GB、
  `/api/v1/papers` **>90 s 超时**；同代码新进程 0.12 s。根因是 PDF 解析/渲染的本地内存
  （MuPDF store + glibc arena）不归还，不是接口写坏。已做：**6 处无上限缓存加界** +
  `tables` 只缓存纯数据 + **任务收尾与每 10 分钟的自动内存卫生**；冷算 24 页 577 MB →
  36 页稳定 **292 MB**。
- **导入即翻译不再静默全丢**：`translate.py` 里一处 `return` 误写在循环体内，含 junk 块的页
  会整页返回 `None`，而导入仍报成功、页数照加。已修为 `continue`，并给 `write_sidecar`
  加空载荷守卫与原子写。
- **前端两处跨文档串数据修复**：图内文字的错误提示、表头译文原先只按页内序号缓存，
  切到另一篇后会串到别人的图上；现在换文档一并清空。
- **新增只读诊断面**：`GET /api/v1/debug/mem`（内存画像 + 全模块容器扫描）、
  `POST /api/v1/debug/trim`（手动内存卫生）；`scripts/perf_probe.py`（固定序列回放 + A/B）。
  新环境变量 `ZJNOTE_MEM_HYGIENE_S`（默认 600，0 = 关闭周期性卫生）。
- **已知未修**（已登记并给出改法）：增量综述会丢「子主题（按大纲）」整节；
  设置页 `recommend`/`ingest`/`retrieval` 三段读不到、写入返回成功但实际丢弃；
  每日推荐主区因永久去重长期为空；精读笔记失败不进 `warnings`。
- 文档：新增《功能与架构全景》《竞品与定位》《客户端化工作量与开源分发形态》三份。

> ⚠ **CHANGELOG 缺 v1.35.0–v1.38.0 四轮条目**（本轮未补，避免凭记忆写错）。
> 这四轮的用户可感知变化见各自的 `docs/RELEASE-1.35.0/1.36.0/1.37.0/1.38.0.md`
> 与 `memory/version-history.md`；补写应作为独立的小任务，逐轮对照发布说明。

## v1.34.0 — 2026-11-14（第三十三轮）
- **领域经典推荐可用了**：方向选择改为"按可用池优先 + 每日轮转 + 池空顺延"；新增
  `recommend.classics_recycle_days`（默认 30 天）回收窗口；检索被限流（429）时允许用过期缓存；
  新增 `classics_diag` 让空态说清原因；锚点池 +15 条（每条经 arXiv API 核实）。
- **综述大纲可编辑**：论文按标题显示、组可增删/排序、论文可在组间移动、未分配池、
  实时校验可点击定位、`PUT /survey/outline` 保存（`source=user`）、"按写作要求重生成"（1 次模型调用）。
- **阅读器双术语表**：上端两个按钮「本文术语」「领域术语」，下拉面板显示（术语/中文/简要说明），
  按英文首字母 A→Z（非字母归 `#`），再点收起；领域表聚合自该领域各篇术语表（人工表优先）。
- **启动器生命周期修复**：`start.bat` 默认前台（关窗即停服）、`--background` 才是后台；
  复用前比对健康检查里的版本与本地代码版本（旧进程自动停掉再起）；`start.sh` 退出时**真的**结束服务进程。
- 其他：`/api/v1/doc/citations` 一次返回多风格引用；`GET /survey/outline` 的"过期"判定与成文同一口径。

## v1.33.0 — 2026-11-14（第三十二轮）
- 修综述成文**死锁**（大纲指纹改为与"当前切片"比，而不是与上一版比）。
- 经典推荐去重改为内容键（arxiv → doi → 标题哈希），无 arXiv/PDF 渠道的条目不推荐。
- 引用支持 `auto`（中文 GB/T、英文 IEEE）/ACL/纯文本，英文条目不再出现「等」。
- 每篇文档级术语表 + 首现内联解释（默认开）；顶栏只留「文献 / 今日 token / 版本」且不换行。

## v1.32.0 — 2026-11-13（第三十一轮）
- 启动器可靠性重写（不再删 `.port`、隐藏启动后仍探活、浏览器三级兜底）。
- 导入收尾：失败条目逐条可见、损坏 PDF 预检拒收；综述提案改为显式 opt-in。
- 统计与切片口径实时（`/api/v1/stats` + `churn_new`）。

更早版本见 `memory/version-history.md`（本地开发记录，不随仓库发布）。
