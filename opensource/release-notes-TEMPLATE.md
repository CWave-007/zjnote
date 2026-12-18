# GitHub Release 正文模板（zjnote）

> **用法**：复制本文件到 `.work/r48/release-notes-v<版本>.md`，替换所有 `<...>` 占位符，
> 删掉本段引用块与"模板自检"一节，正文即 GitHub Release 的可粘贴内容。
> 一次发布只写一份；内容来源限 `CHANGELOG.md` 的该版本条目 + `opensource/release-notes-v<版本>` 素材 +
> `audit/findings.md`（已知限制）。**不许写没验证过的能力**（宁可少写一条亮点）。

---

# zjnote v<版本>

> 本地优先的科研阅读与问答工作台：带页码锚定的 RAG 问答 + 章节级增量提案式综述维护。
> 纯本地运行、数据不出机器；模型可选（无密钥时浏览/检索/笔记可用，AI 功能显式报"未配置"）。

- 发布日期：<YYYY-MM-DD>
- 主仓 tag：[`v<版本>`](https://github.com/zjnote/zjnote/releases/tag/v<版本>)（commit `<12 位 sha>`）
- 许可证：MIT
- 运行环境：Python ≥ 3.11；Windows 离线包内自带嵌入式 Python（无需安装）

## 1. 本次亮点

> 分组按"用户能感知到什么"写，不按内部模块写。每组 2–5 条，一条一句话说清"改了什么 + 对用户意味着什么"。
> 数字要有出处（测试数、快照页数、包大小都以本次验收证据为准）。

**阅读与问答**
- <例：问答答案现在带页码锚点，点证据直接跳到原文对应页>
- <...>

**综述维护**
- <例：章节级增量提案，接受/拒绝单条提案不再重写整篇>

**打包与部署**
- <例：`pip install zjnote` 后前端资源随包可达（不再假定仓库根）>
- <例：Windows 离线包逐步自检，解压即用（无 Python / 无 WSL）>

**稳定性与可观测**
- <例：静默失败不许新增（AST 棘轮基线）>
- <例：可复现门（快照双跑 + 行为指纹 + 环境指纹）固化为一条命令>

## 2. 升级说明

**从 v<上一版本> 升级到 v<版本>**：

```bash
pip install -U zjnote            # 源码/包安装
# 或：git fetch --tags && git checkout v<版本> && pip install -e .
```

| 项 | 是否变化 | 说明 |
|---|---|---|
| 数据格式 / SQLite schema | <否 / 是（自动迁移 m00xx）> | <迁移在启动时自动执行，旧库可直接打开> |
| 配置项 | <否 / 新增 `xxx`（默认值保持旧行为）> | <新增开关默认关闭，不改旧行为> |
| 依赖 | <否 / 新增 `xxx`（宽松许可）> | <第三方许可见 NOTICE；AGPL 不随包> |
| 子仓版本 | **是**（9 个子仓同号 `v<版本>`） | 精确依赖 `labs-*==<版本>`，跨版本混装不被支持 |
| 破坏性变更 | <无 / 列出> | <若有：写清影响面 + 迁移动作> |

**行为变化（可能影响既有习惯）**：
- <例：`zjnote version` 输出格式改为 x.y.z；脚本里若解析旧格式需调整>
- <无则写"本轮无用户可感知的行为回退">

## 3. 下载与安装

| 形态 | 地址 | 适用 |
|---|---|---|
| 主仓源码 | `https://github.com/zjnote/zjnote`（tag `v<版本>`） | 开发者 / 想读代码 |
| Python 包 | `pip install zjnote==<版本>` | 已有 Python ≥3.11 |
| 9 个可复用子仓 | `https://github.com/zjnote/zjnote-labs-<name>`（各 tag `v<版本>`） | 只想用某一层能力 |
| Windows 离线包 | Release 附件 `zjnote-v<版本>-offline.zip`（<大小> MB，<N> 个文件） | 没装 Python 的 Windows |

离线包使用：解压 → 双击 `run.bat`（首次约 1–3 分钟准备环境）→ 自动开浏览器；
自检：`scripts\win-verify.bat`；全功能探针：`runtime\python.exe -X utf8 scripts\probe-full.py`。

子仓安装示例（注意按依赖顺序装，或用 pip 自动解析）：

```bash
pip install "git+https://github.com/zjnote/zjnote-labs-core@v<版本>"
pip install "git+https://github.com/zjnote/zjnote-labs-reading@v<版本>"
```

## 4. 已知限制

> 只写**本次实测确认**的限制（来源：`opensource/audit/findings.md`、各子仓 `contracts/<name>.md` 的
> "独立使用边界 / 已知退化"、离线包 `--verify` 与 `probe-full` 的实测结论）。不写猜测。

- **无模型密钥时**：AI 功能（翻译 / 图内文字 / 问答 / 笔记 / 综述大纲）返回明确"缺少密钥"提示，
  浏览、检索、笔记管理可用。
- **OCR**：离线包内置 OCR；源码安装默认不带，需要时装 `zjnote[ocr]` 类 extra。
- **PyMuPDF(AGPL)**：不随任何包分发；仅在用户显式安装后作为兜底使用。
- **子仓独立使用**：<例：`labs-reading` 缺 `labs-rag` 时页面自愈重排回落 `lv=1`（功能不崩，效果退化）>
- **Linux/macOS**：<本轮验证范围：本机 Linux 等价流程 + 真 Windows 离线包；macOS 未实测>
- 其它：<逐条列 findings 里"本轮不改"的条目中用户可感知的部分，如迁移回滚面、分类质量边界等>

## 5. 校验值

> GitHub Release 附件同时上传 `SHA256SUMS`；本段与附件必须一致。

```
# Windows 离线包
<64 位 sha256>  zjnote-v<版本>-offline.zip

# 主仓 commit / tag
主仓 v<版本> @ <40 位 commit sha>
```

子仓 tag 一览（9 个，均 `v<版本>`）：

| 子仓 | 仓库 | tag |
|---|---|---|
| labs-core | zjnote/zjnote-labs-core | v<版本> |
| labs-llm | zjnote/zjnote-labs-llm | v<版本> |
| labs-taxonomy | zjnote/zjnote-labs-taxonomy | v<版本> |
| labs-bibverify | zjnote/zjnote-labs-bibverify | v<版本> |
| labs-reading | zjnote/zjnote-labs-reading | v<版本> |
| labs-survey | zjnote/zjnote-labs-survey | v<版本> |
| labs-rag | zjnote/zjnote-labs-rag | v<版本> |
| labs-ingest | zjnote/zjnote-labs-ingest | v<版本> |
| labs-recommend | zjnote/zjnote-labs-recommend | v<版本> |

离线包内置 `MANIFEST.md`（逐文件 sha256）与 `VERSION`，可离线自证完整性：
`python3 opensource/offline/build_offline.py --verify <zip>`。

## 6. 许可证与致谢

- 本项目 MIT；第三方依赖的许可与版权声明见仓库 `NOTICE`，AGPL 组件（PyMuPDF）不随包分发。
- 感谢 <外部数据源/上游项目/贡献者>（如 arXiv / OpenAlex / pdf.js / pdfplumber 等，按实际使用列）。

---

## 模板自检（发布前逐条确认，确认完删掉本节）

- [ ] 标题 = `zjnote v<版本>`，与 tag 完全一致
- [ ] 所有 `<...>` 占位符已替换（`grep -n '<[a-z]' release-notes-*.md` 无残留）
- [ ] 亮点与 `CHANGELOG.md` 该版本条目一一对应（不多写、不漏写）
- [ ] 数字（文件数 / 包大小 / 测试数 / 快照页数）都能指到本次验收证据
- [ ] 已知限制来自实测记录，无"应该/可能"式推测
- [ ] sha256 与 `SHA256SUMS`、与实际 zip 三者一致
- [ ] 无内部任务编号（`R48-P1-x`）、无"本轮/待定/内部"字样、无本机绝对路径
- [ ] 子仓 tag 表 9 行齐全，URL 指向 `zjnote` org（不是 `<org>` 占位）
