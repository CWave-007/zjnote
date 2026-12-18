---
id: 2412.19437
title: DeepSeek-V3 Technical Report
domain: machine_learning
authors: DeepSeek-AI
year: 2024
venue: 
bibkey: deepseekai2024deepseekv3
doi: 
tags: []
updated: 2026-11-04
source: zjnote.ingest
---

## TL;DR
DeepSeek-V3 是一个总参数 671B、每 token 激活 37B 的 MoE 语言模型，沿用 MLA 与 DeepSeekMoE 架构，并引入无辅助损失负载均衡策略和多 token 预测训练目标。模型在 14.8T token 上预训练，经 SFT 与 RL 后训练，评测表现超过其他开源模型、接近领先闭源模型。完整训练仅需 2.788M H800 GPU 小时，且训练过程稳定，无不可恢复的 loss spike 或回滚。

## 核心贡献
- 提出 DeepSeek-V3，一个 671B 总参数、37B 激活参数的 MoE 语言模型，兼顾高效推理与低成本训练。
- 采用在 DeepSeek-V2 中充分验证的 MLA 与 DeepSeekMoE 架构。
- 首创无辅助损失的负载均衡策略（auxiliary-loss-free load balancing）。
- 设置多 token 预测（multi-token prediction）训练目标以提升性能。
- 以仅 2.788M H800 GPU 小时完成全训练，且训练过程极其稳定（无不可恢复 loss spike、无回滚）。

## 方法
- 架构：Multi-head Latent Attention（MLA）+ DeepSeekMoE，含无辅助损失负载均衡的 MoE 设计。
- 训练目标：多 token 预测（Multi-Token Prediction）。
- 训练流程：14.8T 多样化高质量 token 预训练 → 监督微调（SFT）→ 强化学习（RL）。
- 基础设施：DualPipe 与计算-通信重叠、跨节点 all-to-all 通信高效实现、极小开销的显存节省、FP8 混合精度训练、推理部署（prefilling/decoding）优化。
- 后训练：SFT、奖励模型、Group Relative Policy Optimization（GRPO），并讨论从 DeepSeek-R1 蒸馏与 self-rewarding。

## 结果
- 综合评测显示 DeepSeek-V3 优于其他开源模型，性能与领先闭源模型相当。
- Figure 1 覆盖 MMLU-Pro、GPQA-Diamond、MATH 500、AIME 2024、Codeforces、SWE-bench Verified 等基准，对比 DeepSeek-V2.5、Qwen2.5-72B-Inst、Llama-3.1-405B-Inst、GPT-4o-0513、Claude-3.5-Sonnet-1022（具体数值见原文图表，片段中数字排布不完整，不逐项引用）。
- 全训练仅需 2.788M H800 GPU 小时。
- 整个训练过程未出现不可恢复的 loss spike，也未执行任何回滚。

## 与我的方向的关系
（未在本文段确认）——由于未提供用户研究方向，无法判断关系，但该工作属于大规模语言模型的性能与训练效率优化方向，可关注其架构设计与工程实现。

## 存疑与局限
- 片段仅含摘要、目录与 Figure 1，具体评测数值、消融结论与局限讨论的正文未覆盖。
- 论文标注发表年份为 2026，与 arXiv 编号 2412.19437（2024 年 12 月）存在不一致，需核实。
- 结论与局限章节（第 6 节）内容未在片段中展开（原文片段未覆盖）。

## 可复用点
- 无辅助损失负载均衡策略，可作为 MoE 训练稳定性的替代方案参考。
- 多 token 预测训练目标及其消融实验设计（第 4.5.1 节）。
- FP8 混合精度训练框架与分块量化讨论（第 3.3 节、附录 B）。
- DualPipe 计算-通信重叠与跨节点 all-to-all 通信实现（第 3.2 节）。
- GRPO 强化学习流程与奖励模型设计（第 5.2 节）。

## 引用块
> DeepSeek-AI. DeepSeek-V3 Technical Report. 2026. 模型检查点：https://github.com/deepseek-ai/DeepSeek-V3
