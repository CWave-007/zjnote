---
id: 2309.16609
title: Qwen Technical Report
domain: ml.agent
authors: Jinze Bai, Shuai Bai, Yunfei Chu, Zeyu Cui, Kai Dang, Xiaodong Deng
year: 2023
venue: 
bibkey: bai2023qwentechnicalreport
doi: 
tags: []
updated: 2026-11-04
source: zjnote.ingest
---

## TL;DR
Qwen 技术报告介绍了阿里 Qwen 系列大语言模型的首个版本，包含基础预训练模型 Qwen、经 SFT 与 RLHF 对齐的 Qwen-Chat，以及面向代码和数学的专用模型。方法上采用海量数据预训练、上下文长度扩展、监督微调与人类反馈强化学习，并支持工具调用与代码解释器等 agent 能力。结论是基础模型在下游任务表现优异，Chat 模型在复杂任务上具备竞争力，专用模型优于开源模型但略逊于闭源模型。

## 核心贡献
- 提出并发布 Qwen 系列首个版本，涵盖不同参数规模的基础预训练模型 Qwen 与对齐后的 Qwen-Chat。
- 构建完整对齐流程：SFT 加 RLHF，并给出奖励模型与强化学习的训练细节。
- 赋予 Chat 模型工具使用、代码解释器与 agent 规划能力，在复杂任务上表现突出。
- 在基础模型之上派生代码专用模型 Code-Qwen、Code-Qwen-Chat 与数学专用模型 Math-Qwen-Chat。
- 提及此前已发布基于 Qwen 基础模型的多模态模型 Qwen-VL 与 Qwen-VL-Chat。

## 方法
- 预训练：使用数万亿 token 的大规模数据集，涵盖数据处理、分词、架构、训练与上下文长度扩展等环节。
- 对齐：先做监督微调（SFT），再做基于人类反馈的强化学习（RLHF），含奖励模型训练与强化学习优化。
- 评估：结合自动评估与人工评估对对齐模型进行评测。
- 专用模型：Code-Qwen 采用代码预训练加代码监督微调；Math-Qwen-Chat 在基础模型上用类似技术训练。
- 附录给出 Qwen-Chat 的数据格式、自动与人工评估细节及代码解释器分析。

## 结果
- 基础语言模型在大量下游任务上持续展现优越性能。
- Chat 模型（尤其经 RLHF 训练者）极具竞争力，在代码解释器等复杂任务上即使对比更大模型也有亮眼表现。
- Code-Qwen、Code-Qwen-Chat 与 Math-Qwen-Chat 相比开源模型性能显著提升，但略落后于闭源模型。
- 具体评测分数与对比数值（原文片段未覆盖）。

## 与我的方向的关系
- 若方向涉及大语言模型预训练、对齐（SFT/RLHF）、模型评估或 agent/工具使用能力，本报告提供了模型系列设计、训练流程及对比思路，可作为基准参考。
- 专用模型（代码/数学）的构建方式对领域微调具有方法论参考价值。
- 具体关联程度需依据自身研究课题判断，本文段未提供额外指向。

## 存疑与局限
- 片段仅为摘要与目录，缺少具体实验数据、参数规模清单与训练超参，无法核验性能声明。
- 摘要称专用模型“略落后于闭源模型”，但未给出对比对象与评测基准（原文片段未覆盖）。
- 上下文长度扩展的具体方法与其有效性证据（原文片段未覆盖）。
- 数据来源、清洗方式与潜在偏见/安全性讨论（原文片段未覆盖）。

## 可复用点
- 模型谱系组织方式：基础模型→SFT→RLHF→领域专用模型的派生结构（图 1）可作为系列模型规划模板。
- 对齐流水线设计：奖励模型加 RL 的两阶段方案，以及自动评估与人工评估结合的评测体系。
- Chat 模型数据格式规范（附录 A.1.1）可复用于对话数据构造。
- 代码解释器分析（附录 A.3）可作为 agent 工具调用评估的参考框架。

## 引用块
> “In this work, we introduce QWEN, the first installment of our large language model series.”
> “The base language models consistently demonstrate superior performance across a multitude of downstream tasks, and the chat models, particularly those trained using Reinforcement Learning from Human Feedback (RLHF), are highly competitive.”
> “These models demonstrate significantly improved performance in comparison with open-source models, and slightly fall behind the proprietary models.”
