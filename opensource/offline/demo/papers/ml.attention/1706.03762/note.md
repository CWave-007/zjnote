---
id: 1706.03762
title: Attention Is All You Need
domain: ml.attention
authors: Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez
year: 2017
venue: From Human Attention to Computational Attention
bibkey: 1706.03762
doi: 10.1007/978-3-031-84300-6_13
tags: []
updated: 2026-11-23
source: zjnote.ingest
---

## TL;DR
论文提出 Transformer，一种完全基于注意力机制、去掉循环与卷积的序列转导架构；在 WMT 2014 英德与英法翻译任务上取得优于已有模型（含集成模型）的 BLEU 结果，且训练并行度更高、耗时显著更少；并成功应用于英语成分句法分析，显示一定泛化性。

## 核心贡献
- 提出 Transformer 架构，完全摒弃循环和卷积，仅依赖注意力机制建模输入输出间的全局依赖。
- 在 WMT 2014 英德翻译上达到 28.4 BLEU，超过现有最佳结果（包括集成模型）2 BLEU 以上。
- 在 WMT 2014 英法翻译上，单模型取得 41.8 BLEU 的 state-of-the-art，且在 8 块 GPU 上训练 3.5 天，训练成本远低于文献中最佳模型。
- 将 Transformer 应用于英语成分句法分析（大训练数据与有限训练数据两种设定），验证其可泛化到其他任务。
- 指出自注意力可将任意两位置依赖所需操作数降为常数（代价是有效分辨率下降，用多头注意力补偿）。

## 方法
- 整体采用编码器-解码器结构：编码器将输入符号表示序列映射为连续表示序列 z，解码器基于 z 自回归地逐元素生成输出序列。
- 编码器由 N=6 个相同层堆叠，每层含两个子层：多头自注意力、逐位置全连接前馈网络；每个子层周围使用残差连接并接层归一化，即 LayerNorm(x+Sublayer(x))。
- 解码器同样 N=6 层，在编码器两子层之外增加第三个子层，对编码器栈输出做多头注意力；并修改自注意力子层做掩码，防止位置关注后续位置，配合输出嵌入偏移一位，保证位置 i 的预测只依赖小于 i 的已知输出。
- 为便于残差连接，所有子层及嵌入层输出维度均为 d_model=512。
- 注意力函数被描述为将 query 和一组 key-value 对映射为输出，query、key、value、输出均为向量，输出为加权求和。
- 论文提到 Noam 提出 scaled dot-product attention、多头注意力与无参数位置表示（见脚注），但正文片段未给出这些机制的具体公式细节。

## 结果
- WMT 2014 英德：28.4 BLEU，比现有最佳结果（含集成）提升 2 BLEU 以上。
- WMT 2014 英法：单模型 41.8 BLEU，为新的单模型 state-of-the-art；在 8 块 GPU 上训练 3.5 天，训练成本仅为文献最佳模型的一小部分。
- 训练效率：可在 8 块 P100 GPU 上仅训练 12 小时即达到新的翻译质量 state-of-the-art（引言所述）。
- 英语成分句法分析：在大规模与有限训练数据下均成功应用，表明泛化良好。
- 与 ConvS2S、ByteNet 对比：后者关联任意两位置所需操作数随距离线性/对数增长，Transformer 降为常数。

## 与我的方向的关系
（原文片段未覆盖我的研究方向，无法判断具体关联；仅可确认本文属于序列建模/机器翻译与注意力机制方向，若研究方向涉及序列转导、自注意力或并行训练效率，可作为基础架构参考。）

## 存疑与局限
- 自注意力将任意位置关联操作数降为常数，但论文自述会因对注意力加权位置取平均而降低有效分辨率，需依赖多头注意力补偿。
- 解码器自注意力需掩码以防止看到后续位置，说明其自回归生成方式仍保留逐元素生成的顺序性（片段未讨论推理阶段并行性限制）。
- 片段仅给出英德/英法翻译与成分句法分析结果，其他任务泛化性（原文片段未覆盖）。
- 具体超参数、训练细节、消融实验与注意力可视化分析（原文片段未覆盖）。

## 可复用点
- 编码器/解码器层设计模板：多头自注意力 + 逐位置前馈网络，每子层残差连接 + 层归一化，统一 d_model 便于残差。
- 解码器掩码自注意力 + 输出嵌入偏移一位的写法，可用于任何自回归生成模型。
- 用多头注意力补偿注意力加权平均造成的分辨率损失这一设计思路。
- 以“任意两位置依赖路径长度/操作数”为指标比较架构（RNN/CNN/自注意力）的分析框架。
- 在 8 块 GPU 上报告训练时长与 BLEU 的成本-效果对比方式，可作为实验汇报模板。

## 引用块
> The dominant sequence transduction models are based on complex recurrent or convolutional neural networks that include an encoder and a decoder. ... We propose a new simple network architecture, the Transformer, based solely on attention mechanisms, dispensing with recurrence and convolutions entirely.

> Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, improving over the existing best results, including ensembles, by over 2 BLEU.

> The Transformer allows for significantly more parallelization and can reach a new state of the art in translation quality after being trained for as little as twelve hours on eight P100 GPUs.
