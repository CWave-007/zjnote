# zjnote v1.54.0 · 离线安装指南（Windows / Linux / WSL）

> 适用包：`zjnote-v1.54.0-offline.zip`（单文件离线包，含本机运行时与 39 个 wheel；安装/启动/自检全程离线，不联网下载依赖）。
> 更完整的使用说明见 [快速上手](quickstart.md)、[阅读器](reader.md)、[综述](survey.md) 与 [常见问题](faq.md)。

## 1. 解压

解压到任意**可写目录**（路径避免 `!` 等 shell 特殊字符）。包内应看到：`run.bat` / `start.sh`、`VERSION`、`runtime/`、`zjnote/`、`web/`、`wheels/`、`library/`、`docs/`、`licenses/`、`LICENSE`、`NOTICE`、`THIRD-PARTY-NOTICES.md`、`MANIFEST.md`、`CHANGELOG.md`、`README.md`。

## 2. 启动

- **Windows**：双击 `run.bat`（桌面窗口模式；需后台守护时用 `--background`）。首次启动用包内 `runtime/python.exe` 离线安装 `wheels/`（约 1–3 分钟，只做一次），初始化 `library/` 与索引，然后启动服务并打开浏览器。
- **Linux / WSL**：`./start.sh`（默认前台；`./start.sh --boot` 后台并等待就绪；`./start.sh --check` 自检；`./start.sh --stop` 停止）。
- 默认端口 **8790**；被占用时自动换空闲端口并打印地址。就绪判定走轻量 `GET /api/v1/ready`（不扫库、不做预算；warm boot 约 3–4s，已有服务约 1s 复用；旧版本自动回退 `/health`）。
- 停止：`stop.bat` / `./start.sh --stop`，或前台窗口 `Ctrl+C`。

## 3. 内置 demo（无需 Key）

首次启动自带 3 篇论文（Attention / Qwen / DeepSeek-V3）：**127 页全量译文**、术语表、25 个图页/25 张图卡（1,475 条图内文字：467 条中文 + 1,008 条保留原文/数字刻度；0 未译）、页面/图卡渲染缓存。无 Key 可阅读译文、术语、**图内文字（悬停）**、检索、笔记、分类与综述页面；需要新翻译/问答/综述/图译重生成时，在「设置 → 模型来源」配置 Key。

> **图内文字**：图卡保持原图，中文在鼠标悬停时出现（原图不动 + 悬停热区）；静态截图看不到中文属正常。

## 4. 自检与全链路（不消耗额度 / 发布门禁）

```bat
:: 无 Key 自检（不消费模型额度；LLM 段 SKIP 属正常）
runtime\python.exe -X utf8 scripts\probe-full.py

:: 发布门禁（L0–L6，真 LLM + 浏览器；需自备 Key）
runtime\python.exe -X utf8 scripts\offline_full_chain.py --root . --with-llm --strict --require-browser --real-config
```

Linux/WSL 可用仓库 `python3 opensource/offline/build_offline.py --verify <zip>` 复核 MANIFEST；本次 v1.54.0 Linux 全链路为 **42/42 PASS**（大纲 13.9s → 成文 134.5s → 候选/对比 → 提案/应用 → 回滚；详见发布说明）。

## 5. 许可与源码（务必读）

- 离线包随 **PyMuPDF（AGPL-3.0-or-later）**，作为 zjnote 阅读器/组合作品按 **AGPL-3.0-or-later** 分发；zjnote 原创代码另见 `LICENSE`（MIT）。
- 随包：`LICENSE`、`LICENSE-AGPL-3.0-or-later.txt`、`NOTICE`、`SOURCE-OFFER.md`、`THIRD-PARTY-NOTICES.md`、`licenses/`。
- 源码：包内 `zjnote/`、`web/` + 仓库 <https://github.com/CWave-007/zjnote>；PyMuPDF 源码 <https://github.com/pymupdf/PyMuPDF>；AGPL §13 网络源码提供见 `SOURCE-OFFER.md`。商业/闭源分发请向 Artifex 取得 PyMuPDF 商业许可；正式公开发布前请法务复核。
- 第三方组件许可清单（含 onnxruntime / RapidOCR / PDF.js 等）见 `THIRD-PARTY-NOTICES.md` 与 `licenses/`；unknown 项已在 v1.54.0 发布预备中逐项核实（如仍见 `THIRD-PARTY-NOTICES.md` 标注，请以对应组件 LICENSE 原文为准并反馈）。

## 6. 版本与校验

- `VERSION`、`zjnote/__init__.py`、`MANIFEST.md`、`docs/facts.json` 均为 `1.54.0`；`MANIFEST.md` 记录包内文件 sha256（`certutil -hashfile <file> SHA256` 核对）。
- 包内 `docs/` 含用户文档与发布说明；`docs/facts.json` 为机器可读事实表。

## 7. 支持范围与已知限制

- **Linux / WSL / Windows** 已验证；**macOS 未验证、暂不支持**。
- 离线安装/启动不联网；LLM 功能需自备 OpenAI 兼容来源；无 Key 时 LLM 段会明确拒绝/降级，不会假装成功。
- 综述切片 >60 篇默认抽样 60 篇（可显式选全量，慢/贵）；全量 828 篇未在 v1.54.0 实测；详见 [综述](survey.md)。
- 表格/公式/代码默认不翻译（保留原图/整表原样/代码）；图内侧车存在少量无图区/空译文页，按 `no_regions`/`partial` 如实登记（见发布说明）。
- 新页/新文档的版面与图卡分析在首次打开时计算（重页可能数秒）；热缓存后毫秒级。
