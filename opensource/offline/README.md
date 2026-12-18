# 离线包（Windows 解压即用）构建与验收

本目录是离线包的**构建器 + 探针 + demo 种子数据 + 全链路发布门禁**的源码。
产物是 `zjnote-<ver>-offline.zip`（约 200 MB：嵌入式 CPython + 39 个轮子 + 应用代码 + demo 库）。

## 文件

| 路径 | 作用 |
|---|---|
| `build_offline.py` | 构建器：下载/复用 runtime 与轮子 → 白名单拷代码 → 铺种子库（demo 3 篇 + 127 页译文 + 术语表/图内文字/渲染缓存 + 种子分类）→ 生成 `win-verify`/探针/全链路脚本 → 写 MANIFEST → 打 zip；`--verify` 只读校验 |
| `demo/` | 随包 demo 数据（3 篇代表论文 + 全量译文 + sidecar + `seed-collections.json`）；来源与许可见 `demo/PAPERS-NOTICE.md`、说明见 `demo/README.md` |
| `probes/probe-full.py` | 全功能复现探针（随包）：无 Key 段 + `--with-llm` 真 LLM 段（含 `llm.survey-chain` 综述真实链路）；`--strict` 下 SKIP 计失败 |
| `../../scripts/offline_full_chain.py` | **v1.53.9 全链路发布门禁**（随包为 `scripts/offline_full_chain.py`）：L0 包完整性 / L1 无 Key 全视图 / L2 有 Key 综述全链路 / L3 故障注入 / L4 浏览器 E2E / L5 包未被污染 / L6 JSON+Markdown 证据 |
| `requirements-offline.txt` | 离线依赖锁定清单（与 `wheels/` 对齐） |

## 种子分类（v1.53.9，机制非特例）

3 篇 demo 低于 taxonomy 切片阈值（≥6 篇），旧包 `survey_slices=0` → 综述页空场。
现在 `demo/seed-collections.json`（schema `zjnote-seed-collections/1`）随包为
`library/seed-collections.json`，读侧 `zjnote/ingest/seed_collections.py` 在
**DB `collections` 为空 + 库根有该文件** 时导入一次（`index build` / server 启动 /
`zjnote survey slices` 同一入口；幂等、只收库内真实存在的论文）。真实库无此文件 → 零影响。
首次启动后 `survey_slices` 出现 `col--demo`（3 篇，`演示综述 · 3 篇`），大纲/成文/版本/
对比/候选/提案/回滚/删除全链路即可在包内验证。

## 构建与校验

```bash
python3 opensource/offline/build_offline.py                 # 全流程（需网络/缓存）
python3 opensource/offline/build_offline.py --skip-download # 只用 .cache/ 已有轮子/runtime
python3 opensource/offline/build_offline.py --verify <zip|dir>  # 只读校验（含种子分类）
```

`--verify` 关键门：必备文件 / 轮子（≥20，win_amd64|any）/ 卫生（J-06：无 `.bak*`/`.pyc`/`.env`/
`secrets.json`/`*.sqlite`）/ 白名单两向 / 版本三方一致 / 法务件（LICENSE、AGPL、NOTICE、
SOURCE-OFFER、THIRD-PARTY-NOTICES、licenses/）/ 明文 `sk-` 扫描 / demo 种子（3 篇 + 127 页
译文 sha256+complete）/ **种子分类 `library/seed-collections.json`**（schema、slug、成员 doc_id
在包内真实存在）/ MANIFEST 逐文件 sha256。

## 用户自检与发布门禁

- 用户双击 `scripts/win-verify.bat` → `win-verify.ps1`（默认：无 Key 自检 + `probe-full.py` 无 Key 段）。
- 发布/真机全链路：`scripts/win-full-chain.bat` 或
  `powershell -ExecutionPolicy Bypass -File scripts\win-verify.ps1 -WithLlm`
  → `probe-full.py --with-llm --strict` + `offline_full_chain.py --with-llm --strict`。
- Linux 复核（仓库代码 + 解压包根，库复制到临时目录不污染包）：

```bash
python3 scripts/offline_full_chain.py --root <解压包目录> --with-llm --strict \
    --key-file <repo>/secrets.json \
    --json-out .work/v153/releases/v1.53.9/report.json \
    --md-out   .work/v153/releases/v1.53.9/report.md
```

LLM 项缺失/失败在 `--strict` 下**计 FAIL**（不得 SKIP 冒充通过）；浏览器在无
Playwright/`r53_browser` 时显式 SKIP 并点名（`--require-browser` 下计 FAIL）。
