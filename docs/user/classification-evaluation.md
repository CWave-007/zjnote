# v1.53.8 分类外部标签与覆盖率评估报告（自动生成）

> 生成：`python3 scripts/taxonomy_eval.py --db /tmp/v1538_eval_snapshot.sqlite --min-labels 30 --smoke 32`；DB 只读：`/tmp/v1538_eval_snapshot.sqlite`（只读快照（由 data/index.sqlite 只读复制；真实库未改动））；样本：documents 1524 行（有 arXiv ID 713）。
> **重要**：本报告是**外部弱标签基准尝试 + 覆盖率评估**，**不是**人工 gold set；当前库无独立 arXiv 主类目列，主类目只能从 title/meta_json 零星提取。

## 1. 结论（先看这里）

- **外部标签**：从 1524 行中仅提取到 14 行 （占全库 0.92%；占有 arXiv ID 行 1.96%）；其中有效标签 12 行 → 外部标签**不可靠，已降级为 coverage 评估**。
- **accuracy / macro-F1 / 混淆矩阵**：仅 12 行有效样本，**不作准确率结论**（详见 §3）。
- **覆盖率（全库）**：topic 92.6% / field 99.6% / discipline 99.6%；classified+multi 92.6%；pending_topic 7.0%；unclassified 0.4%。
- **arXiv 子集 vs 非 arXiv**：topic 覆盖率 91.7% vs 93.3%；classified+multi 91.7% vs 93.3%；pending 8.1% vs 6.0%。
- **分类结果未改变**：v1.53.8 只加标准映射/证据/评估；本报告读取现有 `doc_tax`，不重跑、不写库。

## 2. 数据与方法

| 项 | 说明 |
|---|---|
| 样本 | `documents LEFT JOIN doc_tax` 全量行（只读） |
| 外部标签来源 | `documents.title` / `meta_json` 中的 `[cs.LG]` 式 arXiv 主类目；用 `scripts/standards_catalog.ARXIV` 校验合法性 |
| 期望门类 | `ARXIV_EXPECTED`（arXiv 类目 → 可接受 zjnote 门类集合，一对多；`None`=无对应，不纳入 accuracy） |
| 预测 | `doc_tax.discipline`（分类器产物；**未喂 cats**；pending_topic 的门类也计入） |
| 指标 | accuracy（命中任一可接受门类）、macro-F1、混淆矩阵、topic/field/discipline 覆盖率、待定率、置信度中位数 |
| 限制 | ① 库无独立 arXiv 类目列，提取率极低；② arXiv 主类目为作者自选、多标签；③ arXiv 与 16 门类非一一对应；④ 不是人工 gold；⑤ 仅当前库快照 |

## 3. 外部标签基准（尝试结果）

| 指标 | 值 |
|---|---|
| 全库行数 | 1524 |
| 有 arXiv ID 行 | 713 |
| 可提取类目行 | 14（全库 0.92%；arXiv 行 1.96%） |
| 合法类目且可映射 | 12 |
| 有效标签（有预测门类） | 12 |
| 降级为 coverage | 是（阈值 30） |
| accuracy | 1.0 |
| macro-F1 | 1.0 |

提取到的类目分布（前 20）：`cs.LG`×10、`cs.DC`×2、`astro-ph.IM`×2

| doc_id | arXiv 类目 | 期望门类（可接受） | 预测门类 | 命中 |
|---|---|---|---|---|
| `machine_learning/2506.16419` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.attention/2002.05202` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.attention/2301.02152` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.efficiency/2009.05257` | `cs.DC` | computer_science, computing | `computer_science` | ✅ |
| `ml.efficiency/arxiv-2211-15841v1-cs-lg-29-nov-2022` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.efficiency/megablocks` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.hardware/2506.20886` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.moe/2411.08982` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.serving/arxiv-2506-05871v1-cs-lg-6-jun-2025-bestserve-serving-strategies-with-optimal-goodput-in-collocation-and-disaggregation` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.serving/bestserve` | `cs.LG` | computer_science | `computer_science` | ✅ |
| `ml.serving/serving-large-language-models-on-huawei-cloudmatrix384` | `cs.DC` | computer_science, computing | `computer_science` | ✅ |
| `ml.training/2404.05019` | `cs.LG` | computer_science | `computer_science` | ✅ |

混淆矩阵（极小样本，仅供核对）：

| 期望 \ 预测 | 计数 |
|---|---|
| `computer_science` | `computer_science`×12 |

**结论**：当前库无法支撑基于 arXiv 主类目的准确率评估；外部标签仅能从 title/meta_json 零星提取；有效标签数 12（阈值 30）。**已降级为 coverage 评估**；accuracy/macro-F1/混淆矩阵只作极小样本参考，不得对外宣称分类准确率。

## 4. 覆盖率评估（降级主报告）

| 子集 | n | topic 覆盖 | field 覆盖 | discipline 覆盖 | classified+multi | pending_topic | unclassified | 置信度中位 | manual |
|---|---|---|---|---|---|---|---|---|---|
| 全库 | 1524 | 92.6% | 99.6% | 99.6% | 92.6% | 7.0% | 0.4% | 0.577 | 1 |
| 有 arXiv ID | 713 | 91.7% | 99.9% | 99.9% | 91.7% | 8.1% | 0.1% | 0.576 | 1 |
| 无 arXiv ID | 811 | 93.3% | 99.4% | 99.4% | 93.3% | 6.0% | 0.6% | 0.577 | 0 |

状态计数（全库）：`classified`=975、`multi`=436、`pending_topic`=107、`unclassified`=6

## 5. Smoke 样例（20–40 条，人工可复核；**非 gold**）

抽样：按库内门类分层，每门类优先 1–2 篇；`title_only` 列是**仅标题**跑 `taxonomy.classify(explain=True)` 的结果（不传 cats/abstract），用于人工核对「标题是否足以支撑该分类」；`stored` 为库内现有 `doc_tax`。**smoke 不是准确率样本，不得计入 gold 指标。**

| # | doc_id | 标题（截断） | 库内（门类/一级/方向/状态） | 仅标题分类（方向/状态/匹配度） | 命中证据（前 5） | 与库内一致 |
|---|---|---|---|---|---|---|
| 1 | `unclassified/2612.13650` | When Early Offline Evaluation Rejects Better Conversion Models | chemistry/catalysis/chem.catalysis/classified | chem.catalysis/classified/0.87 | conversion@title | ✅ |
| 2 | `civil.geotech/2612.13597` | TimeH2O: A Foundation Model for Time Series Forecasting | civil_env/geotech/civil.geotech/classified | None/pending_topic/0.549 | casting@title, foundation@title, foundation@title.field, foundation@title.field | — |
| 3 | `networks/2504.20290` | FALCO: Foundation Model of Astronomical Light Curves for Time Domain Astronomy. Implementa | civil_env/geotech/civil.geotech/classified | civil.geotech/classified/0.718 | foundation@title, foundation@title.field, foundation@title.field | ✅ |
| 4 | `cg.geometry/2612.13394` | Learning Spatial Priors on Unstructured Meshes for Electrocardiographic Imaging | computer_science/graphics/cg.geometry/classified | None/pending_topic/0.549 | aging@title, learning@title.field, learning@title.field, learning@title.field, learning@title.field | — |
| 5 | `chem.reactor/2612.13544` | Recovery, Transfer and Forgetting with On-Policy Distillation | computer_science/machine_learning/ml.compression/multi | None/pending_topic/0.549 | recovery@title, distillation@title, distillation@title.field, distillation@title, distillation@title.field | — |
| 6 | `unclassified/2612.13395` | Atmospheric graph for wind power forecasting | computing/manufacturing/mec.am/multi | mec.am/classified/0.87 | casting@title | ✅ |
| 7 | `ic.general/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5` | Intelligent Computing: The Latest Advances, Challenges, and Future | computing/intelligent_computing/ic.general/classified | ic.general/classified/0.914 | intelligent computing@title | ✅ |
| 8 | `photonics/2609.04213` | Toward Model-Driven Digital Twin Configuration: Separating Structure Semantics and Runtime | control/industrial_ctrl/ctrl.fault/classified | ctrl.fault/classified/0.739 | runtime@title.field, runtime@title.field, runtime@title.field, digital twin@title.field, digital twin@title | ✅ |
| 9 | `unclassified/2612.13371` | Implementation aspects of Koopman models for control - A tutorial | control/control_theory/ctrl.mpc/multi | None/unclassified/0.44 | control@title.field, control@title.disc, control@title.field, control@title.disc, control@title.disc | — |
| 10 | `ee.machines/design-optimization-of-frction-disc-based-electromagnetic-br-bd6664` | Design Optimization of Frction Disc-Based Electromagnetic Brakes for Higher Braking Torque | electrical/machines/ee.machines/classified | ee.machines/classified/0.867 | electromagnetic brake@title, braking torque@title, torque@title.field, torque@title.field, torque@title.field | ✅ |
| 11 | `unclassified/e7-94-b5-e5-8a-a8-e6-b1-bd-e8-bd-a6-e7-94-a8-e6-b0-b8-e7-a3-66a234` | 电动汽车用永磁同 | electrical/machines/ee.machines/classified | None/unclassified/0.0 | — | — |
| 12 | `ee.power-devices/2612.13490` | Approximate Bayesian inversion of geophysical data using flow maps | electronics/semiconductor_devices/ee.power-devices/classified | None/pending_topic/0.549 | sic@title, SiC@title.field, SiC@title.field, ald@title | — |
| 13 | `ee.power-devices/2612.13598` | A Temporal Geometric-Information Coordination Framework for Smile Authenticity Recognition | electronics/semiconductor_devices/ee.power-devices/classified | None/unclassified/0.44 | robotics@title.disc, robotics@title.disc, robot@title.field, robotics@title.disc, robot@title.field | — |
| 14 | `comm.modulation/2612.13503` | CISMix: Channel-Independent Encoding and Support-Aware Channel Mixing for Irregular Time S | info_comm/comm_systems/comm.modulation/multi | comm.modulation/classified/0.557 | channel@title, gan@title, GaN@title.field, GaN@title.field, casting@title | ✅ |
| 15 | `unclassified/2612.13278` | Availability-Adaptive Scheduling for Collaborative Edge Domain Adaptation under Intermitte | info_comm/networking_protocol/None/pending_topic | None/pending_topic/0.549 | availability@title, scheduling@title, scheduling@title.field, scheduling@title.field, scheduling@title.field | — |
| 16 | `machine_learning/2402.00326` | PIRATENETS:PHYSICS-INFORMEDDEEPLEARNINGWITH RESIDUALADAPTIVENETWORKS | interdisciplinary/ai4science/None/pending_topic | None/pending_topic/0.541 | sic@title, SiC@title.field, SiC@title.field, network@title.field, network@title.field | — |
| 17 | `pcom.neuromorphic/2612.13289` | Automatic Training and Optimization of Biorealistic Spiking Neural Networks via Exact, Eve | interdisciplinary/photonic_computing/pcom.neuromorphic/multi | pcom.neuromorphic/multi/0.511 | gan@title, GaN@title.field, GaN@title.field, network@title.field, network@title.field | ✅ |
| 18 | `me.piezoelectric/2612.13207` | Equal Layer Weights Are Not Enough: Layer Specialization in Deep kNN and Input-Adaptive We | materials/ceramics/me.piezoelectric/classified | me.piezoelectric/classified/0.87 | knn@title | ✅ |
| 19 | `ml.efficiency/2609.02694` | RBMD 2.0: Random batch molecular dynamics package for large-scale simulations on multi-GPU | materials/computational_materials/me.dft-md/classified | me.dft-md/classified/0.661 | ack@title, simulation@title, GPU@title.field, simulation@title.field, simulation@title.field | ✅ |
| 20 | `math.optimization/2609.30914` | Cross-Backend QIEO: Universal Runtime Portability across OpenMP5, CUDA, HIP, and Multi-Lan | math/optimization/math.optimization/multi | hpc.heterogeneous/classified/0.657 | ack@title, cuda@title, portability@title, OpenMP@title.field, CUDA@title.field | — |
| 21 | `unclassified/2612.13634` | Noise Schedule Tuning for Flow Matching | math/optimization/None/pending_topic | math.scheduling/classified/0.87 | matching@title | — |
| 22 | `fer.fe-hfo2/an-and-type-1t-fefet-array-with-robust-write-and-read-operat-e5acae` | An AND-type 1T-FeFET array with robust write and read operations | microelectronics/ferroelectric/fer.fe-hfo2/classified | fer.fe-hfo2/classified/0.977 | write and read operations@title, fefet array@title, 1t-fefet@title, and-type@title | ✅ |
| 23 | `fer.fe-hfo2/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a` | Low-power edge detection based on ferroelectric field-effect transistor | microelectronics/ferroelectric/fer.fe-hfo2/classified | fer.fe-hfo2/classified/0.689 | transistor@title.field, transistor@title.field, ferroelectric@title, ferroelectric@title.field, ferroelectric@title.disc | ✅ |
| 24 | `geo.space/2612.13495` | Effective Lead Time and Decomposition Leakage in Data-Driven Forecasts of Solar Activity I | physics/geophysics/geo.space/classified | geo.space/classified/0.582 | fso@title, solar activity@title | ✅ |
| 25 | `phys.plasma/2612.13268` | MSAF-NeXt: A Unified Multi-Scale Feature Fusion Framework for Facial Emotion Recognition A | physics/plasma/phys.plasma/multi | phys.plasma/classified/0.718 | fusion@title, fusion@title.field, fusion@title.field, benchmark@title.field, benchmark@title.field | ✅ |
| 26 | `unclassified/2612.13644` | The $G$--Equivariant Gromov--Wasserstein distance | None/None/None/unclassified | None/unclassified/0.0 | — | — |
| 27 | `unclassified/1` | 1.阿里云磐久超节点互连与应用 | None/None/None/unclassified | None/unclassified/0.0 | — | — |

## 6. 人工 gold set 计划（本版不做，待用户/领域专家标注）

| 项 | 计划 |
|---|---|
| 规模 | ≥300 篇；16 门类分层（每门类 ≥12），强制纳入 multi/pending/unclassified/manual；arXiv 有/无各半 |
| 双标 | ≥100 篇双人独立标注（不看算法输出与 arXiv 类目）；报告 Cohen's κ；分歧由第三人/用户裁决 |
| 指标 | discipline/field/topic top1 accuracy、macro-F1、覆盖率、待定率、混淆矩阵、标准映射一致率、与 v1.53.7 基线对比 |
| 门槛 | discipline top1 ≥85%、field macro-F1 ≥0.70、topic top1 ≥65%、覆盖率 ≥80%、待定率 ≤20%（待基线校准）；未过不发布 |
| 工具 | 后续新增 `scripts/taxonomy_gold_eval.py`；gold 文件放 `data/gold/`（或 docs 附件）；标注手册与裁决记录入库 |

## 7. 复现与限制

- 复现：`python3 scripts/taxonomy_eval.py --db /tmp/v1538_eval_snapshot.sqlite --min-labels 30 --smoke 32`（只读 DB；`file:<db>?mode=ro`）。
- 若未来 `documents`/`meta_json` 补存 arXiv 主类目（或接入 arXiv API 缓存），本脚本的 `evaluate_rows` 可直接复跑，取消降级。
- 本报告不构成对分类准确率的宣称；方法学结论见 `docs/2026-12-16-v1.53.8-分类方法学与标准对齐.md`。
- 残余风险：外部标签提取规则 `[cat]` 可能误抓正文中的方括号；当前仅 10 条左右，已逐条列在 §3。

