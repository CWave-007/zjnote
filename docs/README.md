# 文档索引

> 面向用户的稳定文档在 **`user/`**；版本发布说明在 **`releases/`**；历史发布记录在 **`archive/releases/`**；内部规划/验收/审计在当前日期文档与 **`internal/v1.54.0/`**。

## 用户文档（先读这些）

| 文档 | 内容 |
|---|---|
| [快速上手](user/quickstart.md) | 15 分钟：启动 → demo → 导入 → 综述 → 备份 |
| [3 篇 demo 怎么玩](user/demo-tour.md) | 8 分钟看全机制与实测性能（阅读/问答/综述/推荐/任务控制） |
| [A/B 逐轴裁决与视觉抽样](internal/v1.54.0/2026-12-18-v1.54.0-A-B逐轴裁决与视觉抽样.md) | 18,295 页 clean2、7+11 回退轴逐项裁决、27 页视觉（0 P0/P1）、P2 登记与用户签字表 |
| [离线安装](user/offline-install.md) | Windows/Linux/WSL 解压、启动、自检、许可、校验、限制 |
| [阅读器](user/reader.md) | 原文/译文/图卡/公式/表格/图内文字/回源与边界 |
| [综述](user/survey.md) | 切片/范围/大纲校验与修复/预检/并行成文/版本/候选/提案/排障 |
| [分类方法与标准](user/classification.md) + [外部标签评估](user/classification-evaluation.md) | 分类依据、标准对齐、评估口径 |
| [功能模块与源码结构](user/features.md) | 包内子包、可拆分子包、许可 |
| [架构与数据流](user/architecture.html) · [使用说明](user/manual.html) | 图文版架构与操作手册 |
| [FAQ](user/faq.md) · [排障](user/troubleshooting.md) | 常见问题与排障手册 |
| [facts.json](facts.json) | 机器可读事实表（版本/规模/质量/许可） |

## 发布

- [v1.54.0 发布说明](releases/v1.54.0.md)（状态、变更、证据、残余、升级/回滚）
- [CHANGELOG](../CHANGELOG.md)（全版本用户可感知变更）
- 历史版本记录：[CHANGELOG.md](../CHANGELOG.md) 与 GitHub Releases 页（旧内部归档不随公开树发布）

## 内部/历史

- 当前版本规划、决策、R1/R2 实现与证据、最终验收：`internal/v1.54.0/`（或 `docs/2026-12-17-v1.54.0-*` 等当前日期文档）
- 历史设计/审计/验收（按日期命名）：`docs/2026-*`、`docs/RELEASE-*`（已归档到 `archive/`）
- 规范真源：`docs/2026-10-14-知识库架构规范.md`、`docs/2026-10-31-阅读器对齐契约.md` 等
- 历史脚手架/截图工具（可选）：`.work/`

## 维护规则

1. 用户文档只放 `user/`，链接固定；每次发布更新版本号/实测数据/已知限制。
2. 新版本 = 新发布说明 `releases/vX.Y.Z.md` + CHANGELOG 条目；不覆盖既有发布说明。
3. 内部报告按日期命名；归档旧 `RELEASE-*`；验收结论必须含证据/残余/回滚。
4. 事实数字只从验收报告/`facts.json` 取，不在多处各写一份。
