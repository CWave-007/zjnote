# PAPERS-NOTICE — zjnote 离线包内置 demo 论文

本目录是 zjnote 离线包随附的 **demo 数据集**：3 篇代表性论文的 PDF 原文 + 元数据/笔记/引用
+ 由**本机模型逐页生成**的中文译文。数据从用户本地库 `papers/` 与 `data/translations/`
原样复制而来（不重新生成、不从数据库抓正文）；**译文逐页 `complete=true`，未人工改写内容**。

## 1. 论文清单

| # | 标题 | 作者 | arXiv ID / 版本 | 来源 URL | 许可（arXiv 页面标注） |
|---|---|---|---|---|---|
| 1 | Attention Is All You Need | Ashish Vaswani, Noam Shazeer, Niki Parmar 等 8 个署名条目 | `1706.03762v7` | https://arxiv.org/abs/1706.03762 | [arXiv.org perpetual, non-exclusive license 1.0](http://arxiv.org/licenses/nonexclusive-distrib/1.0/) |
| 2 | Qwen Technical Report | Jinze Bai, Shuai Bai, Yunfei Chu 等 41 个署名条目 | `2309.16609v1` | https://arxiv.org/abs/2309.16609 | [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/) |
| 3 | DeepSeek-V3 Technical Report | DeepSeek-AI, Aixin Liu, Bei Feng 等 198 个署名条目 | `2412.19437v2` | https://arxiv.org/abs/2412.19437 | [arXiv.org perpetual, non-exclusive license 1.0](http://arxiv.org/licenses/nonexclusive-distrib/1.0/) |

> 作者列表以各篇 `meta.json` 的 `authors` 字段为准（demo 数据来自真库现有元数据，**未按 arXiv 页面重新校对/补全**；DeepSeek-V3 报告含 `DeepSeek-AI` 共 198 个署名条目，Qwen 报告 41 个署名条目）。

## 2. 许可归属与再分发提示

- **arXiv.org perpetual, non-exclusive license 1.0**：Attention Is All You Need；DeepSeek-V3 Technical Report
- **Creative Commons Attribution 4.0 International (CC BY 4.0)**：Qwen Technical Report

许可信息取自各论文 **arXiv abs 页面**的 `Rights to this article` 链接（2026-12-14 核对）：
- Attention Is All You Need → <http://arxiv.org/licenses/nonexclusive-distrib/1.0/>
- Qwen Technical Report → <https://creativecommons.org/licenses/by/4.0/>（CC BY 4.0，需署名）
- DeepSeek-V3 Technical Report → <http://arxiv.org/licenses/nonexclusive-distrib/1.0/>

**说明**：
1. 论文 PDF 的版权归原作者/出版方所有；本 demo 只随附 PDF **原文**，用于本地阅读、检索、
   翻译功能的离线演示。arXiv 非独占许可主要授权 arXiv 平台分发，**对外再分发前请核对原页面
   的许可条款并（如需要）取得权利人许可**；Qwen 报告为 CC BY 4.0，再分发时保留署名。
2. 中文译文由**本机模型生成**，属于原论文的衍生内容，仅随本 demo 用于功能演示；
   译文的准确性以原文为准，不作为官方译本。
3. 若本文件的许可描述与论文来源页面不一致，**以来源页面为准**；发现问题请开 issue。

## 3. 译文覆盖对账

| 论文 | PDF 页数（pypdf 实测） | 译文页数 | 完整性说明 |
|---|---|---|---|
| Attention Is All You Need | 15 | 15 | PDF 共 15 页（arXiv v7）；译文覆盖 1–15 页（第 14–15 页为注意力可视化页，已补齐逐页译文）。 |
| Qwen Technical Report | 59 | 59 | PDF 共 59 页；译文逐页覆盖 1–59 页（complete=true）。 |
| DeepSeek-V3 Technical Report | 53 | 53 | PDF 共 53 页；译文逐页覆盖 1–53 页（complete=true）。 |

逐页 sha256 见 `translation-manifest.json`；任何页缺失或 `complete!=true` 都不会进入 demo 包。
