# zjnote · 本地优先的科研阅读与写作工作台

> 把你硬盘里的一堆 PDF，变成一条可检索、可核验、可版本化的科研阅读与写作流水线——全程只在本机运行，**文件是唯一真源**。

**版本**：v1.54.0　｜　**平台**：Linux / WSL / Windows（macOS 未验证）　｜　**许可**：原创代码 MIT；含 PyMuPDF 的阅读器/组合分发 AGPL-3.0-or-later　｜　**分发**：单文件离线包（内置运行时，安装/启动不联网）

**当前状态（2026-12-18）**：v1.54.0 **已发布**（用户 2026-12-18 验收；[Release v1.54.0](https://github.com/CWave-007/zjnote/releases/tag/v1.54.0)）。已验证：Linux 最终包全链路 **42/42 PASS**（含浏览器）、Windows 真机 **39 PASS / 0 FAIL / 3 SKIP（仅无 Playwright 的浏览器项）**、全量 pytest **EXIT=0**、用户侧真浏览器全按键走查并修复 **10 项真实交互缺陷**、demo 展示力视觉 P0/P1 清零、A2/A3/DS 内容修复视觉复验 **P0=0**、启动器冷启 **4s**/复用 **1s**；全库 A/B（v1.52→v1.54）与 Windows 真机复验进行中。**未通过严格验收与用户批准前不正式发布**；证据与残余见 [v1.54.0 发布说明](docs/releases/v1.54.0.md)。

[![version](https://img.shields.io/badge/version-v1.54.0-blue.svg)](CHANGELOG.md)
[![platform](https://img.shields.io/badge/platform-Linux%20%7C%20WSL%20%7C%20Windows-2ea44f.svg)](#支持范围)
[![offline](https://img.shields.io/badge/offline-single%20zip-1f6feb.svg)](docs/user/offline-install.md)
[![license](https://img.shields.io/badge/license-MIT%20%2B%20AGPL--3.0--or--later-orange.svg)](#许可与第三方)
[![ci](https://github.com/CWave-007/zjnote/actions/workflows/ci.yml/badge.svg)](https://github.com/CWave-007/zjnote/actions/workflows/ci.yml)

![阅读器：左栏原文、右栏译文，图内文字悬停显示中文](docs/assets/reader-hover.gif)

> 上图来自**离线包内置 demo**（Attention / Qwen / DeepSeek-V3 三篇，127 页预置译文）：左侧原文、右侧译文与图卡；图内文字中文在鼠标悬停热区出现，原图不动。

---

## 它解决什么问题

科研阅读工具常见的三件事，zjnote 把它们接成一条可核验的流水线：

1. **读得懂**：PDF 版面 → 段落/图卡/公式/表格 → 中文译文；图内文字、公式、表格**分开处理**，不把表格硬译成数字墙。
2. **查得到、说得清**：本地全文检索 + 带引用问答 + 生成笔记；回答里的引用回到**论文页/段/图区**，能核对。
3. **写得出、可回滚**：按切片生成综述：先大纲、再按大纲成文；**范围、校验、修复、预检、进度、版本、候选、增量提案、回滚**全有明确状态。

而且它**本地优先**：PDF 原件只读，笔记/索引/侧车/版本都在你的硬盘；没有 Key 也能读 demo；只有你主动调用模型时，相关文本/图区才会发给你配置的模型来源。

## 核心机制

| 机制 | 做法 | 你能看到什么 |
|---|---|---|
| **文件是真源** | `library/` 存论文/笔记/侧车/版本；SQLite 索引可重建；迁移/回滚版本化 | 换机/恢复只需复制目录；索引坏了可重建 |
| **可核验阅读** | 版面块带坐标；译文按块对齐；图卡/公式/表格分开；图内文字悬停 | 每段译文可回原文；图卡可回原图/裁切 |
| **可靠综述** | 范围一致、服务端大纲修复、自动重生成/兜底、无效不覆盖、编译预检、并行成文、进度/徽标 | 大纲生成约 35–50s；60 篇 8 组成文约 2–2.5 分钟；错误可操作 |
| **内容兜底** | 幽灵文字层检测+局部重抽+原图区域卡；整表 raw；题注清洗；侧车状态对账 | 不再输出乱序数字墙/残表；不伪造侧车 |
| **成本与失败可见** | 任务路由、预算/熔断、分阶段错误、降级说明、作业进度 | 慢/失败有原因；不会"假装成功" |
| **离线分发** | 单 zip + 内置运行时 + 39 wheels + 法务件 + MANIFEST sha256 | 解压即用；启动 3–5s；发布门禁 L0–L6 |

## 截图

| 阅读器：公式/图卡与题注 | 阅读器：表格整表原样 |
|---|---|
| ![阅读器题注与图卡](docs/assets/reader-caption.png) | ![阅读器表格](docs/assets/reader-table.png) |

| 综述：大纲与范围 | 综述：版本与评分 |
|---|---|
| ![综述大纲](docs/assets/survey-outline.png) | ![综述版本](docs/assets/survey-version.png) |

| 问答：强锚定 + 证据回源 | 每日推荐：分数 / TL;DR / 与本地库关系 |
|---|---|
| ![问答](docs/assets/ask-answer.png) | ![每日推荐](docs/assets/recommend.png) |

![文献池](docs/assets/library.png)

> 以上截图全部来自内置 demo（3 篇论文，无个人数据）；v1.54.0 新界面：默认分类切片、范围选择器、校验/未分配提示、版本徽标（"范围 60/828 篇""自动骨架 · 未使用大纲"）。

## 快速开始

### 方式 A：离线包（推荐）

1. 从 [Release v1.54.0](https://github.com/CWave-007/zjnote/releases/tag/v1.54.0) 下载/解压 `zjnote-v1.54.0-offline.zip` 到可写目录；
2. Windows 双击 `run.bat`；Linux/WSL 运行 `./start.sh`；
3. 首次启动离线安装依赖（1–3 分钟，只做一次）并打开 `http://127.0.0.1:8790/`；
4. 无 Key 先读 demo；要新翻译/问答/综述，到「设置 → 模型来源」配置 Key。

详见 [离线安装指南](docs/user/offline-install.md) 与 [快速上手](docs/user/quickstart.md)。

### 方式 B：从仓库运行（开发/自建）

```bash
# 依赖：Python 3.12+（本机已装 PyMuPDF 等）；开发用 PYTHONPATH 指向 .pylibs
./start.sh                 # 前台（Linux/WSL）
./start.sh --boot          # 后台并等待就绪（约 3–4s）
./start.sh --check         # 自检（不启动服务）
./start.sh --stop          # 停止
```

空库想用 demo：`cp -a library-demo/. library/`（或直接用离线包）；仓库开发默认读 `library/` 与 `data/`。

## 五分钟走通

1. **文献池**：看分类与论文列表；点任意论文进入阅读器。
2. **阅读器**：左原文/右译文；悬停图内文字；点图卡/公式/表格看回源；切换页面/缩放。
3. **检索/问答/笔记**：检索 `attention`/`MoE`；问答带引用；一键生成笔记（需 Key）。
4. **综述**：`综述` → 默认分类切片 →（>60 篇时选范围）→ 生成大纲 → 编辑保存 → 按此大纲成文 → 看版本/候选/对比/提案/回滚。
5. **备份**：停止服务后复制 `library/` 与 `data/`。

更细：[**3 篇 demo 怎么玩**](docs/user/demo-tour.md) · [综述](docs/user/survey.md) · [阅读器](docs/user/reader.md) · [FAQ](docs/user/faq.md) · [排障](docs/user/troubleshooting.md)。

## 能力清单

- **阅读**：多栏/图表/公式/脚注/跨页处理；段落级原文-译文对齐；图卡/Lazy 图内文字；公式原图卡；表格表卡与整表原样；TOC/脚注/参考文献角色；页面缩放/翻页。
- **检索与问答**：SQLite FTS + 中文 2-gram/短语；重排；带引用回答；引用自检（0 越界/未锚定比例）；检索限流。
- **笔记**：按论文生成结构化笔记（Markdown），可编辑、可回滚。
- **分类**：规则 + 可选 LLM；领域/方向两级；外部标准映射与评估；手动覆盖；可重跑/审计。
- **综述**：切片（分类/学科）→ 范围（抽样 60/全量）→ 大纲（校验/修复/兜底）→ 预检 → 并行成文 → 版本（当前/固定/淘汰）→ 候选 2 份 → diff → 增量提案/应用 → 回滚/删除。
- **导入**：PDF 入库、去重、元数据、分类、索引、版面/翻译/图卡侧车；坏 PDF 拒绝并报告。
- **任务与恢复**：作业进度/取消/恢复；熔断/冷却；分阶段错误；版本化迁移/备份/dry-run/回滚。
- **离线包**：L0–L6 门禁（文件/版本/法务/种子/安装/索引/重启持久/翻译/图译/问答/笔记/综述/坏 Key/空输出/上游 500/断连/恢复/浏览器）；Linux 42/42 PASS（v1.54.0）。

## 质量与验证（v1.54.0 当前证据）

> 只列已执行并留有证据的项；未完成的明确标注。详细见 [发布说明](docs/releases/v1.54.0.md)。

| 项 | 结果 |
|---|---|
| 离线包 Linux 全链路（真 LLM + 浏览器） | **42/42 PASS**；大纲 13.9s → 成文 134.5s → 候选/对比 → 提案/应用/回滚；包目录运行前后指纹一致 |
| 离线包 demo 综述 | 3 篇/3 组：大纲 16.8s，成文 134.3s，0 越界，90.23；用户侧实测首轮 17s/135s、评分 89–90 |
| 用户侧全功能验收 | 文献池/阅读器/问答/综述/笔记/推荐/设置/后台任务 全按键走查；修复 10 项真实交互缺陷（见发布说明） |
| 全量 pytest（非 real_library） | **EXIT=0**（约 12 分钟；含 R1/R2 新增测试） |
| 综述 60 篇 8 组（验收开发库） | 大纲 49.3s；成文 133.5s；10 段全成功、0 问题、0 越界、86.87；旧串行 >6 分钟 |
| A2 内容（幽灵文字层） | 全库 89/18,295 页触发；样例 `2611.11238#p3` 73→22 blocks、不可读可见块 5→0；视觉 **P0=0** |
| A3 表格 | 表 8 → 整表原样 raw（列关系完整）；视觉 P1 消除 |
| DS p10 题注 | 完整题注 + `caption_anchor:caption`；视觉 P1 消除 |
| 侧车对账 | 2,108 目标：侧车 2,077 / valid 2,076 / translated 2,069 / partial 7 / no_regions 32 / empty 5 / unexplained 0 |
| 启动器 | `/api/v1/ready`；冷启 4s（ready 3.0s）、复用 1s；旧 90s 未就绪回退已消除 |
| 正常页零变化 | seeding 随机 20 页，旧缓存 vs 新代码 blocks **20/20 逐字段相同** |
| 全库 A/B（v1.52.0→v1.54.0） | 18,295 页 clean3 重算：**7 回退轴**（v1.53.11→v1.54 为 11 轴）；逐轴裁决 + **27 页视觉抽样 0 P0/P1**；P2 8 类登记；2306 10 页侧车已从真库恢复（版本漂移 −105）；**用户 2026-12-18 已验收**（[裁决报告](docs/internal/v1.54.0/2026-12-18-v1.54.0-A-B逐轴裁决与视觉抽样.md)） |
| Windows 真机全链路（`win-verify -WithLlm`） | **39 PASS / 0 FAIL / 3 SKIP**（仅 L4 浏览器：无 Playwright）；L2 成文/候选/提案/应用/回滚/删除；L3 恢复 130.2s；L5 未改包 |
| 严格 A/B 逐轴 + 用户签字 | 逐轴裁决/27 页视觉已完成（0 P0/P1；P2 8 类；2306 侧车已恢复、版本漂移 −105 登记）；**用户 2026-12-18 确认 v1.54.0 可发布**（P2 列 v1.54.1 打磨） |

**已知残余（不藏）**：
- 图内侧车 32 页无图区/7 页 partial/5 条空 target 未全量重跑（只读对账已登记；不伪造侧车）。
- A2 页冷读约 9–12s（既有图区检测热点；热缓存毫秒级）；A3 兜底只覆盖强证据表带；更隐蔽残表仍靠旧逻辑。
- 综述：intro/outlook 高思考 110s 超时后走 off 回退（`problems` 记录，内容可完整）；全量 828 篇未端到端实测；候选/提案/回滚已验证但未做"每次 2 候选"的全量性能评估。
- 视觉复验只做抽样（P0=0）；未做全库视觉。
- 公开边界：内部规划/过程文档与旧版归档不随公开树发布；公开仓库保留用户文档、发布说明与 v1.54.0 验收证据（`docs/internal/v1.54.0/`）；历史版本见 [CHANGELOG](CHANGELOG.md) 与 Releases。

## 设计与架构

```
PDF 原件（只读） ──入库──►  library/papers + notes + 侧车/图卡/版本（文件真源）
                                   │
                     SQLite（可重建索引/块/侧车/作业/审核）
                                   │
        ┌───────────────┬──────────┴───────────┬────────────────┐
     阅读器          检索/问答/笔记          综述            分类/推荐
  版面/译文/图卡    FTS/重排/引用自检    范围/大纲/成文/版本   规则/LLM/标准
```

- 架构与数据流图解：[docs/user/architecture.html](docs/user/architecture.html)；操作手册：[docs/user/manual.html](docs/user/manual.html)；子包与源码结构：[docs/user/features.md](docs/user/features.md)。
- 设计原则：**文件是真源，索引可丢弃；引用要能核验，就必须有坐标；综述=版本化切片；成本与失败可见；换模型会"变差"，而且能量出来**。

## 数据隐私与本地优先

- 数据默认只在本机：`library/`（论文、笔记、侧车、版本、分类）与 `data/`（索引、日志、图卡缓存）。
- 只有你主动触发 LLM 功能（翻译/问答/综述/图译等）时，相关文本、问题或图区会发送给你配置的模型来源；提供商由你选择与承担。
- 未经你触发，不上传文件；离线包的安装/启动/自检/demo 不联网。Key 只存本机，不进入离线包、日志或截图。
- 安全报告：见 [SECURITY.md](SECURITY.md)。

## 许可与第三方

- **原创代码**：MIT（`LICENSE`）。
- **阅读器/离线组合分发**：随 **PyMuPDF（AGPL-3.0-or-later）**，按 AGPL-3.0-or-later 分发（`LICENSE-AGPL-3.0-or-later.txt`、`NOTICE`、`SOURCE-OFFER.md`）。
- 第三方组件清单与许可见 `THIRD-PARTY-NOTICES.md`、`licenses/`（onnxruntime、RapidOCR、PDF.js、FastAPI、SQLite、PyMuPDF 等；unknown 项已逐项核实并在发布前复核）。
- 商业/闭源分发请向 Artifex 获取 PyMuPDF 商业许可；正式公开发布前请法务复核。

## 支持范围与已知限制

- **平台**：Linux / WSL / Windows 已验证；macOS 未验证、暂不支持。
- **规模**：验收库为 1,524 篇 / 18,295 页；更大库未验证；综述切片 >60 篇默认抽样，全量 828 篇级未实测。
- **模型依赖**：LLM 功能需自备 OpenAI 兼容来源；无 Key 仅 demo 与本地功能；不同模型质量不同（软绑定，可用 A/B 量出来）。
- **内容边界**：表格/公式/代码按设计不译；图内侧车有少量 no_regions/partial；特殊 PDF（扫描件、非标准字体、图内矢量文字层）可能仍需人工核对；碎片区域以原图回源为先。
- **UI**：桌面浏览器为主；移动端仅基础响应式；图卡悬停依赖鼠标（触屏按点按/长按，体验有限）。
- **未做**：多用户/权限、云同步、macOS 打包、全库视觉逐页验收。

## 常见问题

见 [FAQ](docs/user/faq.md) 与 [排障](docs/user/troubleshooting.md)。最短版：

- **没有 Key 能做什么？** 读 demo、检索、笔记、分类、阅读器与综述页面；新翻译/问答/综述/图译需 Key。
- **图卡里没有中文？** 悬停图内热区；不是静态图。
- **综述为什么默认不是 828 篇？** v1.54.0 默认上次使用/我的分类最大切片；大切片默认抽样 60；全量需显式选。
- **大纲失效/过期怎么办？** 服务端先修复/重生成/兜底；无效不覆盖；过期先解释；点「打开大纲修复」。
- **macOS 能用吗？** 暂不支持。

## 参与贡献

欢迎 Issue / PR / 复现报告。请先读 [CONTRIBUTING.md](CONTRIBUTING.md)、[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)、[SUPPORT.md](SUPPORT.md)；安全问题按 [SECURITY.md](SECURITY.md) 私下报告。提交前跑相关测试与 `scripts/probe-full.py`（无 Key 自检）；不要提交 Key/个人库/真实论文数据。

## 引用

如果你在论文/报告中使用了 zjnote，可按 [CITATION.cff](CITATION.cff) 引用；版本号与发布日期以 release 为准。

## 文档与发布

- [文档索引](docs/README.md)：用户文档、发布说明、历史归档、内部验收。
- [v1.54.0 发布说明](docs/releases/v1.54.0.md) · [CHANGELOG](CHANGELOG.md)
- 历史版本：[CHANGELOG.md](CHANGELOG.md) 与 GitHub Releases 页
- 内部规划/验收/证据：`docs/internal/v1.54.0/` 与 `docs/2026-*`。

## 后续方向

- 全库 A/B 与 Windows 真机复验完成 → 严格验收/用户批准 → 正式 v1.54.0 发布（tag/包/验收报告/手动清单）。
- 侧车全量重跑与缺口收敛（32 no_regions/7 partial/5 empty target）；A2 冷读性能；A3 更隐蔽残表；全量 828 篇综述。
- 文档站/截图/GIF 维护；macOS 评估；移动端体验。

---

<p align="center"><sub>zjnote · 本地优先的科研阅读与写作工作台 · 文件是真源，引用要能核验</sub></p>
