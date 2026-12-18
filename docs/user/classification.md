> v1.54.0 用户文档（分类方法学内容沿用 v1.53.8 标准对齐结论；v1.54.0 未改分类规则与外部映射）。

# v1.53.8 分类方法学与标准对齐

> 日期：2026-12-16；状态：**v1.53.8 交付文档**（分支 `dev/v1.53.8`，基线 v1.53.7 tag `c2780b7`）。
> 范围：本轮只做**标准映射 / 出处 / 方法学 / 外部标签与覆盖率评估**；**不拆树、不改分类结果、不加 DB 迁移、不跑 LLM**。
> 关联文件：`zjnote/data/taxonomy.yaml`（`version: 3`，新增 `standards`/`mapping_policy` + 节点 `mapping`/`standard_codes`）、`zjnote/ingest/taxonomy.py`（只读 helper）、`scripts/taxonomy_audit.py`（结构与标准自检）、`scripts/taxonomy_eval.py`（外部标签/覆盖率评估）、`scripts/standards_catalog.py`（冻结校验目录）、`tests/test_v1538_taxonomy_standards.py`；方案过程稿 `docs/2026-12-16-v1.53.8-分类标准映射方案-draft.md`（含 177 topic 附录 C）。

## 0. 一句话结论

**现行分类器不是经典分类算法**：它是「自建专家词表 + 加权规则打分 + 置信度阈值」的可解释启发式（rule-based / knowledge-based），没有训练、没有语料 IDF、没有概率校准；v1.53.8 **不改**这套算法与阈值，只补齐**标准出处、近似映射、可审计校验、外部标签/覆盖率评估与文档**。标准映射均为**近似归属、非官方认定**，不得对外表述为"按国家标准分类/官方认定"。

## 1. 分类方法（如实，精确到代码行）

### 1.1 方法名与判定链路

- 方法：**加权关键词规则打分 + arXiv 类目加分（自建专家词表）**；`v1.53.8` 未改公式/权重/阈值/判定顺序。
- 输入：`title`、`abstract`、可选 `tldr`、可选 `cats`；`has_notes` 仅保留签名（v1.41.0 B27 起不再作为硬门槛，`taxonomy.py:578-583`）。
- 归一化：小写 + **去掉全部空白**（`_norm`，`taxonomy.py:363-370`）；默认子串匹配；可选严格模式 `ZJNOTE_CLASSIFY_STRICT=1`（仅 ≤3 字符 ASCII 词整词匹配，默认关）；可选绝对分差弃权 `ZJNOTE_CLASSIFY_GAP=1`（默认关）。
- 词权重：`w(k) = spec × rare`，`spec = 1 + 0.6×(词数−1)`，`rare = 1.0 (df≤2) / 0.45 (3≤df≤4) / 0.2 (df≥5)`；`df`=关键词出现在多少个 topic 的关键词表里（`kw_df`，排除 `unclassified`；**不是语料文档频率 IDF**）。
- 命中：每层取权重最高的 top-cap 命中求和（`_hits_weighted`）：topic/title、topic/abstract cap=6；topic/tldr cap=3；field/title、field/abstract cap=3；disc/title、disc/abstract cap=2。
- 打分（对每个 topic t，`taxonomy.py:545-556`）：

  ```text
  S(t) = 2.0·Hw(title, K_t, 6) + 1.0·Hw(abstract, K_t, 6) + 0.5·Hw(tldr, K_t, 3)
       + 0.8·Hw(title, K_field, 3) + 0.4·Hw(abstract, K_field, 3)
       + 0.3·Hw(title, K_disc, 2) + 0.15·Hw(abstract, K_disc, 2)
       + 0.35·1[arxiv_cats(t) ∩ cats ≠ ∅]
  ```

- 置信度：`conf = round(top1 / (top1 + top2 + 0.3), 3)`（`taxonomy.py:568`）；阈值 `low_confidence_threshold = 0.55`（`taxonomy.yaml`）。
  - 口径更正（相对复盘文档 §2.1）：分母是 **`+0.3`**（非 0.5）；不是"总分归一后比阈值"，而是**置信度**比阈值。
  - **UI/文档统一称「规则匹配度（非概率，未校准）」**，不称"概率/准确率"。
- 判定（`taxonomy.py:559-620`）：无得分/无文本 → `unclassified`；可选 gap 弃权 → `pending_topic`；`conf<0.55` 且并列方向≥2 且 top1≥1.5 → `multi`（主方向+并列）；`conf<0.55` 且 top1≥1.5 → `pending_topic`（保留 field/discipline 半分类）；`conf<0.55` 且 top1<1.5 → `unclassified`；否则 `classified`。并列方向 = 分数 ≥0.85×top1 的前 3 个。
- 回退：低置信 → `pending_topic`/`unclassified`；`legacy_domains` 仅用于旧 `documents.domain` 迁移；无 PyYAML 时 `_mini_parse` 兜底（v1.53.8 已扩展解析 `standards/mapping_policy/mapping/standard_codes`，并与 `yaml.safe_load` 逐字段等价）；taxonomy 缺失抛 `TaxonomyDataMissing`。
- 覆盖范围：`doc_tax` 表结构不变（无新列）；证据只通过 `classify(explain=True)` / CLI / 文档获得，不写库。`source='manual'` 不被自动分类覆盖。

### 1.2 已知限制（v1.53.8 实测，写进方法学而非隐藏）

1. **主路径未启用 `cats`/`tldr`**：`import_.py:920` 调 `classify()` 未传 `cats`/`tldr`；`classify.py:116` 传 `cats=[]`；`zotero.py:217-219` 也未传。因此公式里的 `arxiv_cats +0.35` 与 `tldr 0.5` 在**主导入路径实际不生效**；v1.53.8 保持默认不接（避免分类结果漂移），后续若接入需显式开关 + 回归对比。
2. `qa_taxonomy.py` 第 3 条断言（`has_notes=False` 必须非 classified）仍按旧语义，当前仅因探测标题无关键词而通过；换含关键词标题会失败（实测 `"Co-packaged optics for AI datacenters"` → classified/`optics.cpo`/0.627）。建议后续更新该断言口径。
3. `computing`（计算科学）名实不符：9 个 field 中 6 个实为机械/航空/热能；本版标 `mixed` + 备注「v1.54 拆树」，field 按真实学科映射。
4. 库内 `documents` **没有 arXiv 主类目列**；类目仅零星出现在 `title/meta_json`（见 §4）。
5. 标准覆盖盲区：arXiv 无机械/土木/环境工程主类目；ACM CCS 仅计算学科、EE 仅部分覆盖；GB/T 与教育部目录不是一一对应。

## 2. 标准出处（可引用）

| 标准 | 名称/版次 | 发布机构 | 日期/状态 | URL | 备注 |
|---|---|---|---|---|---|
| **GB/T 13745-2009** | 《学科分类与代码》（Classification and code of disciplines）；代替 GB/T 13745-1992 | 国家质量监督检验检疫总局、中国国家标准化管理委员会（归口：国家标准委） | 2009-05-06 发布，2009-11-01 实施；现行；2025-03-27 复审继续有效 | <https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=4C13F521FD6ECB6E5EC026FCD779986E>；<https://std.samr.gov.cn/gb/search/gbDetailed?id=7a%2Bsull3JOA%3D&mode=p> | 62 一级/676 二级/2382 三级；第 1 号修改单 2012-03-01 实施；**第 2 号修改单 `[待验证]`**；代码表取科技部《科技统计工作文件（2021版）》pp.63+ 摘选 |
| **教育部《研究生教育学科专业目录（2022年）》** | 学位〔2022〕15号；同时印发管理办法 | 国务院学位委员会、教育部 | 2022-09-13 印发；2023 年起实施 | <http://www.moe.gov.cn/srcsite/A22/moe_833/202209/t20220914_660828.html>；<http://fx.xwapp.moe.gov.cn/article/202209/63214de5f858056a22552341.html> | 14 门类；面向学位授权/培养，非论文分类法；交叉学科含 1401/1405/1406 等 |
| **arXiv Category Taxonomy** | 在线现行版（读取日 2026-12-16） | arXiv | 版本/最近修订日期 `[待验证]` | <https://arxiv.org/category_taxonomy> | cs/eess/math/stat/physics/cond-mat/quant-ph/q-bio/...；无机械/土木/环境工程主类目；`cs.SY`=eess.SY 别名、`math.IT`=cs.IT 别名、`stat.TH`=math.ST 别名 |
| **ACM CCS 2012** | ACM Computing Classification System, 2012 revision | Association for Computing Machinery（ACM） | 2012 年发布（现行版；更新公告 `[待验证]`） | <https://dl.acm.org/ccs>；官方 SKOS XML：<https://dl.acm.org/pb-assets/dl_ccs/acm_ccs2012-1626988337597.xml> | 13 顶层；本方案路径逐条核自官方 SKOS XML；`acm.org` 介绍页本机 403，未直读 |
| UNESCO ISCED-F 2013（参考） | International Standard Classification of Education — Fields of Education and Training 2013；11 broad/29 narrow/~80 detailed | UNESCO / UNESCO Institute for Statistics | ISCED-F 2013 手册（UNESCO-UIS 2014）；通过日期 `[待验证]` | <https://connect.unevoc.unesco.org/home/tvetipedia+glossary/lang=en/show=term/term=ISCED+Fields+of+Education+and+Training+2013> | **仅文档引用**；教育课程/学历统计口径，不参与分类 |
| OECD Frascati Manual 2015（参考） | *Frascati Manual 2015*；Fields of R&D (FORD) | OECD Publishing, Paris | 2015；DOI 10.1787/9789264239012-en | <https://doi.org/10.1787/9789264239012-en> | **仅文档引用 + 门类级 `oecd_ford` 参考**（不参与分类）；Table 2.2 六大 broad fields；§2.44 明确 FORD 与 ISCED-F 目的不同、无法直接对应 |

**声明（统一文案）**：「本分类为 zjnote 自建可解释规则体系；标准映射为**近似映射（approximate mapping）、非官方认定**，仅用于检索、统计与互操作参考，不是 GB/T 13745-2009、教育部目录、arXiv 或 ACM CCS 的官方认定。一份文献可近似对应多个标准代码。」`taxonomy.yaml` 顶层 `mapping_policy.disclaimer` 与 `taxonomy.standard_codes()` 返回的 `disclaimer` 均带此声明。

## 3. 映射总览

### 3.1 映射原则

- 16 门类：**14 个可主映射**；`computing` 标 `mixed`（v1.54 拆树）；`civil_env` 实含土木+环境+交通（并列 560/610/580、0814/0830/0823）；`interdisciplinary` 标 `cross`（多主码）；`general`（含 `unclassified`）标 `none`，不映射。
- 77 field：`general/pending` 豁免；其余 76 个均有 GB/T 二级主码 + 教育部一级主码 + arXiv 主类目；CS/EE 相关 12 门类下 **60 个 field** 有 ACM CCS 节点路径；其余 17 个（materials 6/physics 6/chemistry 4/general 1）ACM 不适用、留空。
- topic：**不单独写 `standard_codes`**，继承所属 field（`mapping_policy.topic_inherit=field`；`taxonomy.standard_codes(topic_slug)` 返回 `inherited_from` 与 field 码）；`unclassified` 无映射。
- 强度：`strong/medium/weak/cross/mixed/none`；`weak/cross/mixed` 必须写 `mapping.note`；代码合法性由 `scripts/standards_catalog.py` 冻结目录离线校验（GB/T 3/5 位、教育部 4 位、arXiv 类目、ACM 路径、名称一致）。
- **`slug` 一个不改**（16/77/177 与基线集合完全一致，audit 强制）；既有 `keywords/arxiv_cats/legacy_domains/阈值` 不改；`classify` 输出不变（200 条 fixture 逐字一致 + 全库只读快照未重跑）。

### 3.2 16 门类映射（完整）

| discipline | 中文名 | GB/T 13745-2009（主/辅） | 教育部 2022（主/辅） | arXiv 主类目（汇总） | ACM CCS 顶层 | 强度 |
|---|---|---|---|---|---|---|
| `electronics` | 电子科学与技术 | 510 电子与通信技术（主）、140 物理学（辅）、416 自然科学相关工程与技术（辅） | 0809 电子科学与技术（主）、0803 光学工程（辅） | physics.optics、cond-mat.mes-hall、physics.app-ph、eess.SP、eess.IV | Hardware、Applied computing | strong |
| `electrical` | 电气工程 | 470 动力与电气工程（主） | 0808 电气工程（主） | eess.SY | Hardware、Applied computing、Networks | strong |
| `microelectronics` | 微电子学与固体电子学 | 510 电子与通信技术（主）、430 材料科学（辅） | 0809 电子科学与技术（主）、1401 集成电路科学与工程（辅） | cond-mat.mtrl-sci、cs.AR、cond-mat.mes-hall、physics.app-ph | Hardware、Information systems、Applied computing | strong |
| `computer_science` | 计算机科学与技术 | 520 计算机科学技术（主）、413 信息与系统科学相关工程与技术（辅） | 0812 计算机科学与技术（主）、0835 软件工程（辅）、0839 网络空间安全（辅） | cs.NI、cs.LG、cs.DC、cs.AR、cs.CR、cs.DB、cs.GR | Networks、Security and privacy、Computing methodologies、Computer systems organization、Software and its engineering、Information systems、Human-centered computing | strong |
| `computing` | 计算科学 | 520 计算机科学技术（主）、110 数学（辅）、460 机械工程（辅）、470 动力与电气工程（辅）、590 航空、航天科学技术（辅） | 0812 计算机科学与技术（主）、0701 数学（辅）、0802 机械工程（辅）、0807 动力工程及工程热物理（辅）、0825 航空宇航科学与技术（辅） | cs.NE、cs.MS、math.NA、eess.SY、physics.app-ph、cs.RO | Computing methodologies、Hardware、Mathematics of computing、Applied computing、Computer systems organization | mixed |
| `materials` | 材料科学与工程 | 430 材料科学（主） | 0805 材料科学与工程（主） | cond-mat.mtrl-sci、cond-mat.soft | — | strong |
| `physics` | 物理学 | 140 物理学（主）、170 地球科学（辅） | 0702 物理学（主）、0708 地球物理学（辅） | physics.app-ph、cond-mat.mes-hall、physics.optics、quant-ph、physics.geo-ph、physics.plasm-ph | — | strong |
| `chemistry` | 化学与化工 | 150 化学（主）、530 化学工程（辅） | 0703 化学（主）、0817 化学工程与技术（辅） | physics.chem-ph、q-bio.BM、cond-mat.mtrl-sci | — | strong |
| `info_comm` | 信息与通信工程 | 510 电子与通信技术（主）、520 计算机科学技术（辅） | 0810 信息与通信工程（主） | eess.SP、cs.NI | Hardware、Applied computing、Networks、Computing methodologies | strong |
| `control` | 控制科学与工程 | 413 信息与系统科学相关工程与技术（主）、120 信息科学与系统科学（辅） | 0811 控制科学与工程（主） | eess.SY、cs.RO | Computing methodologies、Mathematics of computing、Applied computing、Computer systems organization、Information systems | strong |
| `energy` | 能源与动力工程 | 470 动力与电气工程（主）、480 能源科学技术（辅） | 0807 动力工程及工程热物理（主）、0858 能源动力（辅） | eess.SY、physics.app-ph、physics.flu-dyn | Hardware、Networks、Applied computing、Computing methodologies | strong |
| `civil_env` | 土木工程与环境工程 | 560 土木建筑工程（主）、610 环境科学技术及资源科学技术（辅）、580 交通运输工程（辅） | 0814 土木工程（主）、0830 环境科学与工程（辅）、0823 交通运输工程（辅） | physics.app-ph、physics.geo-ph、eess.SY | Applied computing、Computing methodologies、Computer systems organization | strong |
| `biomedical` | 生物医学工程 | 416 自然科学相关工程与技术（主）、180 生物学（辅）、320 临床医学（辅） | 0831 生物医学工程（主）、0710 生物学（辅）、1001 基础医学（辅）、1002 临床医学（辅） | eess.IV、eess.SP、physics.bio-ph、q-bio.QM | Computing methodologies、Applied computing、Hardware、Computer systems organization | strong |
| `math` | 数学 | 110 数学（主）、910 统计学（辅） | 0701 数学（主）、0714 统计学（辅） | math.OC、math.AP、math.AG、math.PR、stat.ME | Mathematics of computing、Applied computing、Information systems | strong |
| `interdisciplinary` | 交叉学科 | 140 物理学（主）、510 电子与通信技术（主）、520 计算机科学技术（主）、430 材料科学（主） | 1401 集成电路科学与工程（主）、1405 智能科学与技术（主）、1406 纳米科学与工程（主） | quant-ph、cs.LG、physics.optics | Hardware、Computer systems organization、Theory of computation、Security and privacy、Computing methodologies、Applied computing | cross |
| `general` | 综合与未分类 | — | — | — | — | none |

> 门类级 `acm_ccs2012` 为顶层节点汇总；`oecd_ford` 为 Frascati 2015 六大 broad fields 参考（1 自然科学/2 工程与技术/3 医学与健康/4 农业与兽医/5 社会科学/6 人文与艺术），不参与分类。`computing` 的 `mapping.note` 明确写「v1.54 拆树」。

### 3.3 77 field 映射（完整，附录 A）与 ACM CCS（附录 B）

- 77 行 field 映射表见 **附录 A**（GB/T 二级主/辅、强度/备注、arXiv 主/辅）。
- 60 个 CS/EE 相关 field 的 ACM CCS 节点路径见 **附录 B**（自顶向下；弱/部分路径已注明）。
- 177 topic 的完整清单与继承/子类说明见方案稿 **附录 C**（`docs/2026-12-16-v1.53.8-分类标准映射方案-draft.md`）与 `taxonomy.yaml`（topic 自身 `arxiv_cats` 已全部合法，继承 field 主类目）。
- 关键校验数：63 个不同 arXiv 类目全部合法；77 field 中 76 有 `arxiv_cats`、177 topic 中 176 有（仅 `general/pending`、`unclassified` 为空）；泛类目集中：`physics.app-ph` 55、`eess.SY` 55、`eess.SP` 41、`cond-mat.mtrl-sci` 39。

## 4. 评估

### 4.1 本轮做了什么（不是人工 gold）

拍板明确：本版**不做**人工 gold set（另立计划）；本轮做**外部标签基准尝试** + 不可靠时降级 coverage 评估 + smoke 样例。报告：`docs/2026-12-16-v1.53.8-分类外部标签与覆盖评估.md`（机读 JSON 同名 `.json`），由 `scripts/taxonomy_eval.py` 只读 DB 生成（本机在只读快照上运行，未动真实库）。

### 4.2 外部标签结果：**不可靠，已降级为覆盖率评估**

| 指标 | 结果 |
|---|---|
| 样本（只读快照，源自 `data/index.sqlite`） | documents 1,524；有 arXiv ID 713（46.8%）；doc_tax 1,524；manual 1 |
| 可提取 arXiv 主类目行 | **14 / 1,524（0.92%；占 arXiv 行 1.96%）**：`cs.LG`×10、`cs.DC`×2、`astro-ph.IM`×2 |
| 合法类目且可映射 | 12（有效标签 12；`astro-ph.IM` 无对应门类不评估） |
| accuracy / macro-F1 / 混淆矩阵 | 12/12 命中（accuracy=1.0、macro-F1=1.0、混淆矩阵仅 `computer_science→computer_science`×12）；**样本量 < 30，仅作极小样本核对，不得宣称分类准确率** |
| 降级判定 | `degraded_to_coverage=true`（阈值 30） |
| 根因 | 索引库**无 arXiv 主类目列**；类目只零星出现在 `title`/`meta_json`（如 `arXiv:2506.16419v1 [cs.LG] 19 Jun 2025`）；713 篇有 arXiv ID ≠ 713 篇有主类目 |

**覆盖率评估（降级主结果）**：

| 子集 | n | topic 覆盖 | field 覆盖 | discipline 覆盖 | classified+multi | pending_topic | unclassified | 匹配度中位 | manual |
|---|---|---|---|---|---|---|---|---|---|
| 全库 | 1524 | 92.6% | 99.6% | 99.6% | 92.6% | 7.0% | 0.4% | 0.577 | 1 |
| 有 arXiv ID | 713 | 91.7% | 99.9% | 99.9% | 91.7% | 8.1% | 0.1% | 0.576 | 1 |
| 无 arXiv ID | 811 | 93.3% | 99.4% | 99.4% | 93.3% | 6.0% | 0.6% | 0.577 | 0 |

状态计数：classified 975、multi 436、pending_topic 107、unclassified 6（合计 1,524）。→ 覆盖 92.6%，待定 7.0%。

### 4.3 Smoke 样例（27 条，非 gold）

- 分层抽样（按库内门类，每门类优先 1–2 篇），统一在 `docs/…-分类外部标签与覆盖评估.md` §5 列表；每条含 doc_id、标题、库内 `doc_tax`、**仅标题** `classify(explain=True)` 结果、命中证据、与库内是否一致。
- 本轮 27 条、覆盖 14 个门类；仅标题分类与库内一致 14/27（**不是准确率**：库内分类含摘要/历史字段，且仅标题是降级信号；仅供人工复核方法与证据）。
- 标记：`smoke：仅标题规则分类 + 库内 doc_tax 对照，非 gold；需人工复核`。

### 4.4 人工 gold set 计划（待用户/领域专家标注；未伪称已完成）

| 项 | 计划 |
|---|---|
| 规模/分层 | ≥300；16 门类分层（每门类 ≥12），强制纳入 multi/pending/unclassified/manual；arXiv 有/无各半 |
| 双标 | ≥100 篇双人独立标注（不看算法输出与 arXiv 主类目）；报告 Cohen's κ；分歧由第三人/用户裁决 |
| 指标 | discipline/field/topic top1 accuracy、macro-F1、覆盖率、待定率、混淆矩阵、标准映射一致率、与 v1.53.7 基线对比 |
| 门槛（待基线校准） | discipline top1 ≥85%、field macro-F1 ≥0.70、topic top1 ≥65%、覆盖率 ≥80%、待定率 ≤20%；未过不发布 |
| 工具/产物 | 后续新增 `scripts/taxonomy_gold_eval.py`；gold 清单与标注手册入 `data/gold/` 或 `docs/`；裁决记录留档 |
| 前置条件 | 建议先补 `documents`/`meta_json` 的 arXiv 主类目字段（或离线 arXiv API 缓存），否则外部标签仍不可用 |

## 5. 限制与残余风险

1. **外部标签不可用**（本轮核心限制）：库无 arXiv 主类目列；14 行提取量不足以评 accuracy；本报告不构成准确率结论。
2. **无人工 gold**：≥300/≥100 双标计划未执行；当前只有 27 条 smoke（非 gold）。
3. **标准引用边界**：GB/T 第 2 号修改单、ISCED-F 通过日期、arXiv 版本日期、ACM 更新公告 `[待验证]`；ACM 介绍页被迫用官方 SKOS XML 交叉验证；条款级未逐条核（本方案只引用标准号/版次/代码表/表 2.2/CCS 节点）。
4. **映射非一一对应**：GB/T ↔ 教育部 ↔ arXiv ↔ ACM 四套口径互不等价；`computing`/`civil_env`/`interdisciplinary` 为伴生问题，本版只标注不拆树。
5. **置信度非概率**：启发式比值未校准；UI 已改称「规则匹配度（非概率，未校准）」；历史/第三方若引用 `confidence` 需注明。
6. **主路径未用 cats/tldr**：见 §1.2；接入需单独版本 + 开关 + 回归。
7. **`qa_taxonomy.py` 旧断言**：见 §1.2；本版未改该脚本，建议后续更新。
8. **评测脚本依赖**：`taxonomy_eval.py` 依赖 `standards_catalog.py`（冻结）与只读 DB；若库结构变更需同步。

## 6. 实现落点与验收（v1.53.8）

| 交付 | 落点 | 验收/证据 |
|---|---|---|
| 标准声明 + 映射 | `zjnote/data/taxonomy.yaml`（`version: 3`）：6 条 `standards`、`mapping_policy`；16 门类/77 field 的 `mapping` + `standard_codes`；topic 继承 | `python3 scripts/taxonomy_audit.py --strict`（映射 15/15、76/76、176/176；ACM 60/17；slug 不变 → 通过） |
| 只读 helper | `zjnote/ingest/taxonomy.py`：`standards()`/`standard()`/`mapping_policy()`/`standard_codes(slug)`/`mapping_report()`；`_mini_parse` 扩展；**classify 未改** | `tests/test_v1538_taxonomy_standards.py`（17 passed）；200 条 fixture 与 v1.53.7 逐字一致；`_mini_parse == yaml.safe_load` |
| 结构+标准自检 | `scripts/taxonomy_audit.py` + `scripts/standards_catalog.py`（GB/T 62 一级/738 二级、MOE 29、arXiv 157、ACM 13 顶层/93 去重路径/158 引用） | `--strict` 通过；变异负例（缺码/错码/改 slug/ACM 缺失/weak 无 note）被测试捕获 |
| 外部标签/覆盖评估 | `scripts/taxonomy_eval.py`；产物 `docs/2026-12-16-v1.53.8-分类外部标签与覆盖评估.{md,json}` | 只读 DB；降级为 coverage；27 条 smoke；tiny DB 端到端测试通过 |
| 文档 | 本文件；README 分类说明；使用说明 HTML；CHANGELOG v1.53.8；方案稿保留 | 文档审查 + `rg "近似映射"` / `rg "非官方"` |
| 回归 | 既有 `doc_tax` 不写、不迁移；`classify` 不变；slug 不变；`papers.js` 仅改"置信度"→"规则匹配度（非概率，未校准）"；`zjnote/__init__.py` 版本 → 1.53.8 | `pytest`：`test_v1538_taxonomy_standards.py`、`test_round16.py`、`test_round45_taxonomy.py`、`test_round47_fixes.py` 全绿 |
| 未做/后续 | 不拆树；不接 arXiv cats；不加 DB 迁移；不做人工 gold；不做标准码 UI 展示（API/详情页留 v1.54）；不改阈值/公式 | 见 §5 |

**复现命令**（只读）：

```bash
python3 scripts/taxonomy_audit.py --strict
python3 scripts/taxonomy_eval.py --db <index.sqlite 只读快照> --min-labels 30 --smoke 32
PYTHONPATH=.:.pylibs python3 -m pytest -q tests/test_v1538_taxonomy_standards.py tests/test_round16.py tests/test_round45_taxonomy.py tests/test_round47_fixes.py
```

## 7. 文献与方法出处

**标准出处**：见 §2（GB/T 13745-2009；教育部 2022 目录；arXiv Category Taxonomy；ACM CCS 2012；UNESCO ISCED-F 2013；OECD Frascati Manual 2015）。

**候选 ML/LLM 方法出处**（仅作后续候选；本版**未**使用；DOI 发布前须逐条核 `[待验证]`）：
- Manning, Raghavan & Schütze, *Introduction to Information Retrieval*, Cambridge University Press, 2008（文本分类：朴素贝叶斯/kNN/SVM）。
- Salton & Buckley, "Term-weighting approaches in automatic text retrieval", *Information Processing & Management* 24(5):513–523, 1988, DOI 10.1016/0306-4573(88)90021-0 `[待验证]`。
- Joachims, "Text categorization with Support Vector Machines", ECML 1998, DOI 10.1007/BFb0026683 `[待验证]`。
- Devlin et al., "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding", NAACL 2019, DOI 10.18653/v1/N19-1423 `[待验证]`。
- Grootendorst, "BERTopic: Neural topic modeling with a class-based TF-IDF procedure", arXiv:2203.05794, 2022 `[待验证]`。
- Gilardi, Alizadeh & Kubli, "ChatGPT outperforms crowd workers for text-annotation tasks", *PNAS* 120(30):e2305016120, 2023, DOI 10.1073/pnas.2305016120 `[待验证]`。

> 上述方法若引入，只能标 `source=model-candidate`，输出候选而非硬判；须过 gold set 与回归门槛，不覆盖 manual。

---

## 附录 A：77 field 映射表（与 `taxonomy.yaml` 一致）

| # | 门类 | field（discipline/field） | 中文名 | GB/T 13745-2009 二级（主；辅） | 强度/备注 | arXiv 主类目（建议主；辅） |
|---|---|---|---|---|---|---|
| 1 | 电子科学与技术 | `electronics/photonics` | 光电子学 | 51020 光电子学与激光技术；14030 光学（辅） | 强 | `physics.optics`；eess.SP, cs.ET |
| 2 | 电子科学与技术 | `electronics/microdevices` | 微纳电子器件 | 51030 半导体技术；14050 凝聚态物理学（辅） | 中 | `cond-mat.mes-hall`；physics.app-ph, eess.SP |
| 3 | 电子科学与技术 | `electronics/semiconductor_devices` | 半导体器件 | 51030 半导体技术；14050 凝聚态物理学（辅） | 中 | `physics.app-ph`；cond-mat.mtrl-sci, eess.SP |
| 4 | 电子科学与技术 | `electronics/circuits` | 电路与系统 | 51010 电子技术；51040 信息处理技术（辅） | 中 | `eess.SP`；cs.AR, eess.SY |
| 5 | 电子科学与技术 | `electronics/display_tech` | 显示与光电成像技术 | 51020 光电子学与激光技术；51040 信息处理技术（辅） | 中 | `eess.IV`；physics.optics, physics.app-ph |
| 6 | 电气工程 | `electrical/machines` | 电机与电器 | 47040 电气工程 | 强 | `eess.SY`；physics.app-ph |
| 7 | 电气工程 | `electrical/power_systems_app` | 电力系统运行与控制 | 47040 电气工程；48080 能源系统工程（辅） | 强 | `eess.SY`；— |
| 8 | 微电子学与固体电子学 | `microelectronics/ferroelectric` | 铁电与新型存储材料 | 51030 半导体技术；43010 材料科学基础学科（辅） | 中 | `cond-mat.mtrl-sci`；physics.app-ph |
| 9 | 微电子学与固体电子学 | `microelectronics/memory_device` | 存储器件与存储芯片 | 51030 半导体技术；52030 计算机系统结构（辅） | 中 | `cs.AR`；cond-mat.mtrl-sci, cs.ET |
| 10 | 微电子学与固体电子学 | `microelectronics/device_physics` | 半导体物理与器件建模 | 14050 凝聚态物理学；51030 半导体技术（辅） | 中 | `cond-mat.mes-hall`；physics.app-ph |
| 11 | 微电子学与固体电子学 | `microelectronics/nanofab` | 微纳加工与表征 | 51030 半导体技术；43035 材料合成与加工工艺（辅） | 中 | `cond-mat.mtrl-sci`；physics.ins-det |
| 12 | 微电子学与固体电子学 | `microelectronics/process` | 集成电路工艺 | 51030 半导体技术；43035 材料合成与加工工艺（辅） | 中 | `physics.app-ph`；cond-mat.mtrl-sci |
| 13 | 微电子学与固体电子学 | `microelectronics/packaging` | 先进封装与集成 | 51030 半导体技术；51010 电子技术（辅） | 中 | `cs.AR`；physics.app-ph, eess.SP |
| 14 | 计算机科学与技术 | `computer_science/networks` | 计算机网络 | 52030 计算机系统结构；51050 通信技术（辅） | 强 | `cs.NI`；cs.DC |
| 15 | 计算机科学与技术 | `computer_science/machine_learning` | 机器学习 | 52020 人工智能；52040 计算机软件（辅） | 强 | `cs.LG`；cs.AI, cs.CL, cs.CV |
| 16 | 计算机科学与技术 | `computer_science/hpc` | 高性能计算 | 52030 计算机系统结构；52050 计算机工程（辅） | 强 | `cs.DC`；cs.PF |
| 17 | 计算机科学与技术 | `computer_science/systems` | 计算机体系结构与系统 | 52030 计算机系统结构；52040 计算机软件（辅） | 强 | `cs.AR`；cs.OS, cs.DC |
| 18 | 计算机科学与技术 | `computer_science/security` | 信息安全与密码学 | 41320 信息安全技术；52040 计算机软件（辅） | 强 | `cs.CR`；cs.LO |
| 19 | 计算机科学与技术 | `computer_science/data_management` | 数据管理与数据库 | 52040 计算机软件；52060 计算机应用（辅） | 强 | `cs.DB`；cs.IR |
| 20 | 计算机科学与技术 | `computer_science/graphics` | 计算机图形学与可视化 | 52060 计算机应用；52040 计算机软件（辅） | 强 | `cs.GR`；cs.CV |
| 21 | 计算科学 | `computing/intelligent_computing` | 智能计算与计算智能 | 52020 人工智能；52040 计算机软件（辅） | 强 | `cs.NE`；cs.AI, cs.ET |
| 22 | 计算科学 | `computing/scientific_computing` | 科学计算与数值模拟 | 11061 计算数学；52060 计算机应用（计算机仿真，辅） | 强 | `cs.MS`；physics.comp-ph, math.NA |
| 23 | 计算科学 | `computing/numerical` | 数值分析与算法 | 11061 计算数学；11074 运筹学（辅） | 强 | `math.NA`；cs.MS |
| 24 | 计算科学 | `computing/design` | 机械设计与可靠性 | 46020 机械设计；46015 机械学（辅） | 错位 | `eess.SY`；physics.app-ph |
| 25 | 计算科学 | `computing/dynamics` | 机械动力学与振动 | 46015 机械学；13020 振动与波（辅） | 错位 | `eess.SY`；physics.class-ph |
| 26 | 计算科学 | `computing/flight_dynamics` | 航空器动力学与控制 | 59015 航空器结构与设计；59035 飞行器控制、导航技术（辅） | 错位 | `eess.SY`；physics.flu-dyn |
| 27 | 计算科学 | `computing/manufacturing` | 机械制造与加工工艺 | 46025 机械制造工艺与设备；46050 机械制造自动化（辅） | 错位 | `eess.SY`；physics.app-ph |
| 28 | 计算科学 | `computing/thermal` | 工程热物理与传热 | 47010 工程热物理；47020 热工学（辅） | 错位 | `physics.app-ph`；physics.flu-dyn |
| 29 | 计算科学 | `computing/mechanism` | 机构学与机器人机械 | 46015 机械学；41310 控制科学与技术（辅） | 错位 | `cs.RO`；eess.SY |
| 30 | 材料科学与工程 | `materials/optical_materials` | 光电材料 | 43010 材料科学基础学科；43045 无机非金属材料（辅） | 强 | `cond-mat.mtrl-sci`；physics.optics |
| 31 | 材料科学与工程 | `materials/metals` | 金属材料 | 43040 金属材料 | 强 | `cond-mat.mtrl-sci`；— |
| 32 | 材料科学与工程 | `materials/polymers` | 高分子材料 | 43050 有机高分子材料 | 强 | `cond-mat.soft`；cond-mat.mtrl-sci |
| 33 | 材料科学与工程 | `materials/ceramics` | 无机非金属与陶瓷 | 43045 无机非金属材料 | 强 | `cond-mat.mtrl-sci`；— |
| 34 | 材料科学与工程 | `materials/energy_materials` | 能源材料 | 43010 材料科学基础学科；按体系入 43040/43045/43050（辅） | 中 | `cond-mat.mtrl-sci`；physics.app-ph |
| 35 | 材料科学与工程 | `materials/computational_materials` | 计算材料学 | 43010 材料科学基础学科（计算材料学）；11061 计算数学（辅） | 强 | `cond-mat.mtrl-sci`；physics.comp-ph, cs.MS |
| 36 | 物理学 | `physics/applied_physics` | 应用物理 | 14080 应用物理学；14030 光学（辅） | 强 | `physics.app-ph`；physics.optics |
| 37 | 物理学 | `physics/condensed` | 凝聚态物理 | 14050 凝聚态物理学 | 强 | `cond-mat.mes-hall`；cond-mat.str-el, cond-mat.supr-con |
| 38 | 物理学 | `physics/optics_phys` | 光学与光子学（物理） | 14030 光学；14015 理论物理学（辅） | 强 | `physics.optics`；quant-ph |
| 39 | 物理学 | `physics/quantum_phys` | 量子物理 | 14015 理论物理学；14030 光学（量子光学，辅） | 中 | `quant-ph`；— |
| 40 | 物理学 | `physics/geophysics` | 地球与空间物理 | 17020 固体地球物理学；17025 空间物理学（辅） | 强 | `physics.geo-ph`；physics.space-ph |
| 41 | 物理学 | `physics/plasma` | 等离子体与核物理 | 14055 等离子体物理学；14065 原子核物理学（辅） | 强 | `physics.plasm-ph`；nucl-ex, physics.acc-ph |
| 42 | 化学与化工 | `chemistry/physical_chem` | 物理化学 | 15030 物理化学 | 强 | `physics.chem-ph`；physics.atm-clus |
| 43 | 化学与化工 | `chemistry/cheminformatics` | 化学信息学与计算化学 | 15030 物理化学（计算化学）；18037 分子生物学（生物信息学，辅） | 中 | `q-bio.BM`；physics.chem-ph, cs.LG |
| 44 | 化学与化工 | `chemistry/materials_chem` | 材料化学 | 15065 材料化学 | 强 | `cond-mat.mtrl-sci`；physics.chem-ph |
| 45 | 化学与化工 | `chemistry/catalysis` | 催化与化学工程 | 15030 物理化学（催化化学）；53024 化学反应工程（辅） | 中 | `physics.chem-ph`；cond-mat.mtrl-sci |
| 46 | 信息与通信工程 | `info_comm/comm_systems` | 通信系统 | 51050 通信技术；51040 信息处理技术（辅） | 强 | `eess.SP`；cs.IT |
| 47 | 信息与通信工程 | `info_comm/wireless` | 无线通信与频谱 | 51050 通信技术；51070 雷达工程（辅） | 强 | `eess.SP`；cs.IT, eess.SY |
| 48 | 信息与通信工程 | `info_comm/networking_protocol` | 通信网络与协议 | 51050 通信技术；52030 计算机系统结构（辅） | 强 | `cs.NI`；eess.SP |
| 49 | 信息与通信工程 | `info_comm/electromagnetics` | 电磁场与微波技术 | 14040 无线电物理；51070 雷达工程（辅） | 中 | `eess.SP`；physics.app-ph |
| 50 | 信息与通信工程 | `info_comm/signal_proc` | 信号处理 | 51040 信息处理技术；51050 通信技术（辅） | 强 | `eess.SP`；eess.AS |
| 51 | 控制科学与工程 | `control/control_theory` | 控制理论 | 12030 控制理论；41310 控制科学与技术（辅） | 强 | `eess.SY`；math.OC |
| 52 | 控制科学与工程 | `control/robotics_ctrl` | 机器人学与控制 | 41310 控制科学与技术；52020 人工智能（辅） | 强 | `cs.RO`；eess.SY |
| 53 | 控制科学与工程 | `control/autonomous` | 自主系统与自动驾驶 | 41310 控制科学与技术；58070 交通运输系统工程（辅） | 强 | `cs.RO`；eess.SY, cs.CV |
| 54 | 控制科学与工程 | `control/system_identification` | 系统辨识与学习控制 | 12030 控制理论；41310 控制科学与技术（辅） | 强 | `eess.SY`；cs.LG |
| 55 | 控制科学与工程 | `control/industrial_ctrl` | 工业控制与自动化 | 41310 控制科学与技术；52060 计算机应用（辅） | 强 | `eess.SY`；— |
| 56 | 能源与动力工程 | `energy/power_systems` | 电力系统 | 47040 电气工程；48080 能源系统工程（辅） | 强 | `eess.SY`；— |
| 57 | 能源与动力工程 | `energy/renewable` | 新能源与储能 | 48060 一次能源；48040 储能技术（辅） | 强 | `physics.app-ph`；eess.SY |
| 58 | 能源与动力工程 | `energy/combustion` | 燃烧学 | 47010 工程热物理（燃烧学）；48010 能源化学（辅） | 中 | `physics.flu-dyn`；physics.chem-ph |
| 59 | 能源与动力工程 | `energy/thermal_eng` | 动力机械与热能工程 | 47030 动力机械工程；47020 热工学（辅） | 强 | `physics.app-ph`；eess.SY |
| 60 | 土木工程与环境工程 | `civil_env/structures` | 结构与防灾 | 56030 工程结构；56035 土木建筑结构（辅） | 强 | `physics.app-ph`；eess.SY |
| 61 | 土木工程与环境工程 | `civil_env/geotech` | 岩土与地下工程 | 56015 土木建筑工程基础学科（岩土力学）；17050 地质学（辅） | 中 | `physics.geo-ph`；— |
| 62 | 土木工程与环境工程 | `civil_env/environmental` | 环境工程 | 61030 环境工程学；61020 环境学（辅） | 强 | `physics.app-ph`；physics.chem-ph |
| 63 | 土木工程与环境工程 | `civil_env/transport` | 交通运输工程 | 58070 交通运输系统工程；58010 道路工程（辅） | 强 | `eess.SY`；cs.AI |
| 64 | 生物医学工程 | `biomedical/biomedical_imaging` | 生物医学影像 | 41660 生物医学工程学；32011 临床诊断学（医学影像学，辅） | 强 | `eess.IV`；q-bio.QM |
| 65 | 生物医学工程 | `biomedical/biosignals` | 生物医学信号与健康监测 | 41660 生物医学工程学；51040 信息处理技术（辅） | 强 | `eess.SP`；q-bio.QM |
| 66 | 生物医学工程 | `biomedical/neural_eng` | 神经工程与脑机接口 | 41660 生物医学工程学；18047 神经生物学（辅） | 强 | `eess.SP`；q-bio.NC |
| 67 | 生物医学工程 | `biomedical/biomechanics` | 生物力学与生物材料 | 41660 生物医学工程学；13041 生物力学（辅） | 强 | `physics.bio-ph`；cond-mat.soft |
| 68 | 生物医学工程 | `biomedical/bioinformatics` | 生物信息与计算生物学 | 18037 分子生物学（生物信息学）；18039 专题生物学研究（计算生物学，辅） | 强 | `q-bio.QM`；q-bio.GN, q-bio.BM |
| 69 | 数学 | `math/optimization` | 运筹与优化 | 11074 运筹学；11061 计算数学（辅） | 强 | `math.OC`；cs.MS |
| 70 | 数学 | `math/analysis` | 分析与微分方程 | 11034 数学分析；11044/11047 常微分方程/偏微分方程（辅） | 强 | `math.AP`；math.CA |
| 71 | 数学 | `math/algebra` | 代数与几何 | 11021 代数学；11024 代数几何学、11027 几何学（辅） | 强 | `math.AG`；math.NT, math.RT |
| 72 | 数学 | `math/probability` | 概率论与随机过程 | 11064 概率论 | 强 | `math.PR`；— |
| 73 | 数学 | `math/statistics` | 统计与数据科学 | 11067 数理统计学；91035 科学技术统计学（辅） | 强 | `stat.ME`；stat.ML |
| 74 | 交叉学科 | `interdisciplinary/quantum` | 量子信息与量子计算 | 14015 理论物理学；52030 计算机系统结构（辅） | 跨域 | `quant-ph`；cs.ET |
| 75 | 交叉学科 | `interdisciplinary/ai4science` | AI for Science | 52020 人工智能；52060 计算机应用（辅） | 跨域 | `cs.LG`；physics.comp-ph, q-bio.QM |
| 76 | 交叉学科 | `interdisciplinary/photonic_computing` | 光子计算与类脑计算 | 51020 光电子学与激光技术；52030 计算机系统结构（辅） | 跨域 | `physics.optics`；cs.ET, cs.NE |
| 77 | 综合与未分类 | `general/pending` | 待定 | 不映射（系统保留门类） | 不映射 | `—（不映射）`；— |

## 附录 B：ACM CCS 2012 节点路径（60 个 CS/EE 相关 field）

| # | field | 中文名 | ACM CCS 2012 节点路径（自顶向下） |
|---|---|---|---|
| 1 | `electronics/photonics` | 光电子学 | Hardware → Integrated circuits → Interconnect → Photonic and optical interconnect；Hardware → Emerging technologies → Emerging optical and photonic technologies；Applied computing → Physical sciences and engineering → Electronics（弱） |
| 2 | `electronics/microdevices` | 微纳电子器件 | Hardware → Emerging technologies → Analysis and design of emerging devices and systems；Hardware → Integrated circuits（弱） |
| 3 | `electronics/semiconductor_devices` | 半导体器件 | Hardware → Integrated circuits；Hardware → Very large scale integration design（弱） |
| 4 | `electronics/circuits` | 电路与系统 | Hardware → Very large scale integration design → Analog and mixed-signal circuits；Hardware → Electronic design automation；Hardware → Integrated circuits |
| 5 | `electronics/display_tech` | 显示与光电成像技术 | Hardware → Emerging technologies → Emerging optical and photonic technologies；Applied computing → Physical sciences and engineering → Electronics（弱） |
| 6 | `electrical/machines` | 电机与电器 | Hardware → Power and energy；Applied computing → Physical sciences and engineering → Engineering（弱） |
| 7 | `electrical/power_systems_app` | 电力系统运行与控制 | Hardware → Power and energy → Energy distribution（Smart grid）；Hardware → Power and energy → Energy generation and storage；Networks → Network types → Cyber-physical networks |
| 8 | `microelectronics/ferroelectric` | 铁电与新型存储材料 | Hardware → Emerging technologies → Memory and dense storage；Hardware → Emerging technologies → Spintronics and magnetic technologies（部分） |
| 9 | `microelectronics/memory_device` | 存储器件与存储芯片 | Hardware → Emerging technologies → Memory and dense storage；Hardware → Integrated circuits；Information systems → Information storage systems |
| 10 | `microelectronics/device_physics` | 半导体物理与器件建模 | Hardware → Emerging technologies → Analysis and design of emerging devices and systems；Applied computing → Physical sciences and engineering → Physics（弱） |
| 11 | `microelectronics/nanofab` | 微纳加工与表征 | Hardware → Emerging technologies → Analysis and design of emerging devices and systems；Hardware → Very large scale integration design（弱） |
| 12 | `microelectronics/process` | 集成电路工艺 | Hardware → Very large scale integration design；Hardware → Electronic design automation（弱） |
| 13 | `microelectronics/packaging` | 先进封装与集成 | Hardware → Integrated circuits；Hardware → Communication hardware, interfaces and storage（弱） |
| 14 | `computer_science/networks` | 计算机网络 | Networks → Network architectures；Networks → Network protocols；Networks → Network performance evaluation；Networks → Network types；Security and privacy → Network security |
| 15 | `computer_science/machine_learning` | 机器学习 | Computing methodologies → Machine learning（Learning paradigms / Machine learning approaches / Machine learning algorithms）；Computing methodologies → Artificial intelligence → Natural language processing / Computer vision |
| 16 | `computer_science/hpc` | 高性能计算 | Computing methodologies → Parallel computing methodologies；Computer systems organization → Architectures → Parallel architectures / Distributed architectures |
| 17 | `computer_science/systems` | 计算机体系结构与系统 | Computer systems organization → Architectures；Computer systems organization → Embedded and cyber-physical systems；Software and its engineering → Software organization and properties → Contextual software domains → Operating systems |
| 18 | `computer_science/security` | 信息安全与密码学 | Security and privacy → Cryptography；Security and privacy → Systems security；Security and privacy → Network security；Security and privacy → Formal methods and theory of security |
| 19 | `computer_science/data_management` | 数据管理与数据库 | Information systems → Data management systems；Information systems → Information retrieval；Information systems → World Wide Web（部分） |
| 20 | `computer_science/graphics` | 计算机图形学与可视化 | Computing methodologies → Computer graphics；Human-centered computing → Visualization（Scientific visualization / Information visualization / Visual analytics）；Computing methodologies → Artificial intelligence → Computer vision（部分） |
| 21 | `computing/intelligent_computing` | 智能计算与计算智能 | Computing methodologies → Artificial intelligence；Computing methodologies → Machine learning → Machine learning approaches → Neural networks；Hardware → Emerging technologies → Biology-related information processing（部分） |
| 22 | `computing/scientific_computing` | 科学计算与数值模拟 | Computing methodologies → Modeling and simulation；Mathematics of computing → Mathematical software；Applied computing → Physical sciences and engineering（按领域） |
| 23 | `computing/numerical` | 数值分析与算法 | Mathematics of computing → Mathematical analysis → Numerical analysis；Mathematics of computing → Mathematical software |
| 24 | `computing/design` | 机械设计与可靠性 | Applied computing → Physical sciences and engineering → Engineering；Computer systems organization → Embedded and cyber-physical systems（弱） |
| 25 | `computing/dynamics` | 机械动力学与振动 | Applied computing → Physical sciences and engineering → Engineering；Computing methodologies → Modeling and simulation（弱） |
| 26 | `computing/flight_dynamics` | 航空器动力学与控制 | Applied computing → Physical sciences and engineering → Aerospace；Computer systems organization → Real-time systems（弱） |
| 27 | `computing/manufacturing` | 机械制造与加工工艺 | Applied computing → Physical sciences and engineering → Engineering；Computer systems organization → Embedded and cyber-physical systems（弱） |
| 28 | `computing/thermal` | 工程热物理与传热 | Applied computing → Physical sciences and engineering → Engineering；Computing methodologies → Modeling and simulation（弱） |
| 29 | `computing/mechanism` | 机构学与机器人机械 | Computer systems organization → Embedded and cyber-physical systems → Robotics；Hardware → Emerging technologies → Electromechanical systems；Hardware → Emerging technologies → Analysis and design of emerging devices and systems（弱） |
| 30 | `info_comm/comm_systems` | 通信系统 | Hardware → Communication hardware, interfaces and storage；Hardware → Communication hardware, interfaces and storage → Signal processing systems；Applied computing → Physical sciences and engineering → Telecommunications |
| 31 | `info_comm/wireless` | 无线通信与频谱 | Networks → Network types → Wireless access networks；Networks → Network components → Wireless access points, base stations and infrastructure；Hardware → Communication hardware, interfaces and storage；Applied computing → Physical sciences and engineering → Telecommunications |
| 32 | `info_comm/networking_protocol` | 通信网络与协议 | Networks → Network protocols；Networks → Network architectures；Networks → Network services |
| 33 | `info_comm/electromagnetics` | 电磁场与微波技术 | Hardware → Communication hardware, interfaces and storage（弱）；Applied computing → Physical sciences and engineering → Electronics / Telecommunications（弱；ACM CCS 对电磁场理论覆盖很弱） |
| 34 | `info_comm/signal_proc` | 信号处理 | Hardware → Communication hardware, interfaces and storage → Signal processing systems → Digital signal processing；Computing methodologies → Artificial intelligence → Natural language processing → Speech recognition（语音部分）；Applied computing → Physical sciences and engineering → Telecommunications |
| 35 | `control/control_theory` | 控制理论 | Computing methodologies → Artificial intelligence → Control methods → Computational control theory；Mathematics of computing → Mathematical analysis → Mathematical optimization（部分）；Applied computing → Physical sciences and engineering → Engineering（弱） |
| 36 | `control/robotics_ctrl` | 机器人学与控制 | Computer systems organization → Embedded and cyber-physical systems → Robotics → Robotic control；… → Robotics → Robotic autonomy |
| 37 | `control/autonomous` | 自主系统与自动驾驶 | Computer systems organization → Embedded and cyber-physical systems → Robotics → Robotic autonomy；Computing methodologies → Artificial intelligence → Computer vision（部分）；Computer systems organization → Embedded and cyber-physical systems |
| 38 | `control/system_identification` | 系统辨识与学习控制 | Computing methodologies → Machine learning；Computing methodologies → Artificial intelligence → Control methods；Mathematics of computing → Probability and statistics（部分） |
| 39 | `control/industrial_ctrl` | 工业控制与自动化 | Information systems → Information systems applications → Process control systems；Computer systems organization → Real-time systems；Computer systems organization → Embedded and cyber-physical systems |
| 40 | `energy/power_systems` | 电力系统 | Hardware → Power and energy → Energy distribution（Smart grid）；Hardware → Power and energy → Energy generation and storage；Networks → Network types → Cyber-physical networks（部分） |
| 41 | `energy/renewable` | 新能源与储能 | Hardware → Power and energy → Energy generation and storage → Renewable energy；… → Energy generation and storage → Reusable energy storage；… → Energy generation and storage → Fuel-based energy |
| 42 | `energy/combustion` | 燃烧学 | Applied computing → Physical sciences and engineering → Engineering（弱）；Computing methodologies → Modeling and simulation（弱；ACM CCS 不覆盖燃烧物理） |
| 43 | `energy/thermal_eng` | 动力机械与热能工程 | Applied computing → Physical sciences and engineering → Engineering（弱）；Hardware → Power and energy（弱） |
| 44 | `civil_env/structures` | 结构与防灾 | Applied computing → Physical sciences and engineering → Engineering（弱；ACM CCS 不覆盖结构工程） |
| 45 | `civil_env/geotech` | 岩土与地下工程 | Applied computing → Physical sciences and engineering → Earth and atmospheric sciences（弱） |
| 46 | `civil_env/environmental` | 环境工程 | Applied computing → Physical sciences and engineering → Earth and atmospheric sciences（弱）；Computing methodologies → Modeling and simulation（弱） |
| 47 | `civil_env/transport` | 交通运输工程 | Applied computing → Physical sciences and engineering → Engineering（弱）；Computer systems organization → Embedded and cyber-physical systems（智能交通，部分） |
| 48 | `biomedical/biomedical_imaging` | 生物医学影像 | Computing methodologies → Artificial intelligence → Computer vision；Applied computing → Life and medical sciences；Hardware → Emerging technologies → Biology-related information processing（部分） |
| 49 | `biomedical/biosignals` | 生物医学信号与健康监测 | Hardware → Communication hardware, interfaces and storage → Signal processing systems；Applied computing → Life and medical sciences → Health informatics |
| 50 | `biomedical/neural_eng` | 神经工程与脑机接口 | Computer systems organization → Embedded and cyber-physical systems → Sensors and actuators；Hardware → Emerging technologies → Biology-related information processing → Bio-embedded electronics；Computing methodologies → Machine learning（部分） |
| 51 | `biomedical/biomechanics` | 生物力学与生物材料 | Applied computing → Life and medical sciences → Computational biology（弱）；Hardware → Emerging technologies → Electromechanical systems（弱） |
| 52 | `biomedical/bioinformatics` | 生物信息与计算生物学 | Applied computing → Life and medical sciences → Bioinformatics；… → Computational biology；… → Genomics；… → Systems biology |
| 53 | `math/optimization` | 运筹与优化 | Mathematics of computing → Mathematical analysis → Mathematical optimization；Applied computing → Operations research；Mathematics of computing → Discrete mathematics（组合优化） |
| 54 | `math/analysis` | 分析与微分方程 | Mathematics of computing → Mathematical analysis；Mathematics of computing → Continuous mathematics（部分） |
| 55 | `math/algebra` | 代数与几何 | Mathematics of computing → Discrete mathematics（弱；代数/几何多不在 CCS） |
| 56 | `math/probability` | 概率论与随机过程 | Mathematics of computing → Probability and statistics |
| 57 | `math/statistics` | 统计与数据科学 | Mathematics of computing → Probability and statistics → Statistical paradigms；Information systems → Information systems applications → Data mining |
| 58 | `interdisciplinary/quantum` | 量子信息与量子计算 | Hardware → Emerging technologies → Quantum technologies → Quantum computation；Computer systems organization → Architectures → Other architectures → Quantum computing；Theory of computation → Models of computation → Quantum computation theory；Security and privacy → Cryptography（量子密码，部分） |
| 59 | `interdisciplinary/ai4science` | AI for Science | Computing methodologies → Machine learning；Applied computing → Physical sciences and engineering（Physics / Chemistry）或 Life and medical sciences（按领域） |
| 60 | `interdisciplinary/photonic_computing` | 光子计算与类脑计算 | Hardware → Emerging technologies → Emerging optical and photonic technologies；Hardware → Integrated circuits → Interconnect → Photonic and optical interconnect；Computer systems organization → Architectures → Other architectures（光学/神经形态计算，部分） |

## 附录 C：机器可读位置

- 机器可读：`zjnote/data/taxonomy.yaml`（`standards`/`mapping_policy`；门类与 field 的 `mapping`/`standard_codes`；topic 继承）。
- 只读 API（Python）：`zjnote.ingest.taxonomy.standards()`、`standard_codes(slug)`、`mapping_report()`、`mapping_policy()`。
- topic 全量清单（177 行）：`docs/2026-12-16-v1.53.8-分类标准映射方案-draft.md` 附录 C；每个 topic 继承 field 主类目 + 现有 `arxiv_cats` 子类。
- 评估机读：`docs/2026-12-16-v1.53.8-分类外部标签与覆盖评估.json`。
