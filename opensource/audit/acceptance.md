# 第四十六轮验收报告：开源预部署 + 启动性能

- 基线：`zjnote v1.44.28`（冻结，tag `v1.44.28`，冻结清单漂移 0）
- 本轮产出：启动链路重做（P0）、8 个可独立开源的子仓（P1–P2）、Windows 无 Python/无 WSL 离线包（P3）、全链路验收（P4）
- 结论：**P0 达标；8/8 子仓通过独立部署验收；离线包在真 Windows 上 28/28 通过；主仓 460 项测试全绿、行为指纹零漂移。**

---

## 1. P0 启动性能（用户条目①②③）

| 指标 | 优化前 | 优化后 | 依据 |
|---|---|---|---|
| 双击 → 浏览器出现（冷启） | 30–70 s（日志实测"等待 23s"+ 浏览器探测 30–40 s 推算） | **7.53 s**（wall） | `.work/os_deploy/P0-measurements.md` |
| 服务内部可用 | 23 s | **4.96 s**（其中服务就绪 4.3 s） | 同上 |
| 已有实例时再次双击 | 重新探测/可能起第二实例 | **2.97 s**（复用，不开新进程） | 同上 |
| 端口探测 `pick-port` | 3.7 s（43 次 python 进程串行） | **0.25 s**（单进程绑定探测） | 同上 |
| 启动期侧车扫描（2,094 份） | 3.9 s（阻塞首屏） | 后台线程（`ZJNOTE_BOOT_SCAN_ASYNC=1`，置 0 回到旧行为） | `zjnote/api/app.py::_boot_sidecar_scan` |

改动只落在三个文件：`start.sh`（`--trace` 毫秒打点 / `--boot` 单次调用 / 依赖戳记 / 单进程端口探测）、
`start.bat`（一次 `wsl bash -c "./start.sh --boot …"`，删掉 7 次 `tasklist` 与 40 轮轮询、保持 CRLF）、
`zjnote/api/app.py`（侧车扫描线程化）。其余代码零改动。

## 2. P1–P2 子仓（用户条目④⑤）

### 2.1 为什么是 8 个仓，不是计划里的 10 个

> **第四十七轮更新**：`bibverify ↔ import_` 的循环已解（抽出 `zjnote/ingest/arxivmeta.py`），
> 因此现在是 **9 个仓**（新增 `labs-bibverify`）。本页的"8 仓"数字是第四十六轮当时的状态。

划分不是拍脑袋，而是**实测强连通块**：`reading` 的 9 个模块互相顶层 import（`layout ↔ figures/figbind/figtruth`），
计划里的 `pdf-layout` 与 `figures` 在不改主仓代码的前提下无法分成两个可安装包；`bibverify ↔ import_` 同理；
`survey` 的 `slices/merge/runs/compare` 与 `ingest.classify/collect` 互锁。证据与逐条理由见
`opensource/README.md` §6「拆不动的边界」。`app`（api+web+qa）不做生成仓——**它就是主仓**。

### 2.2 生成与三道静态门

`opensource/build_repos.py` 从主仓生成派生快照（只读主仓、改写为 `labs_*` 绝对导入），并对每仓跑：

| 门 | 结果 |
|---|---|
| 依赖声明门（实际 import ↔ `deps:` 完全一致） | 8/8 通过（多写/少写都会 fail） |
| 上行引用门（未声明依赖必须写明理由） | 仅 `labs-reading` 2 处（`layout→rag.index`、`figures→rag.index`，均为 `try/except` 可选增强） |
| 遗留引用门（AST 里不得有 `zjnote` 导入/动态导入字符串） | 8/8 通过 |

依赖矩阵（自动生成）：`opensource/audit/dependency-matrix.md`。

### 2.3 独立部署验收（干净 venv，离线安装）

| 子仓 | 模块/行数 | 契约测试 | 独立验收 | 耗时 |
|---|---|---|---|---|
| labs-core | 7 / 1.3k | 15 个函数（17 用例） | ✓ | 4.4 s |
| labs-llm | 5 / 1.5k | 15 个函数（17 用例） | ✓ | 16.2 s |
| labs-taxonomy | 2 / 0.6k | 11 | ✓ | 6.9 s |
| labs-reading | 23 / 22.1k | 12 | ✓ | 11.1 s |
| labs-rag | 9 / 3.6k | 9 | ✓ | 13.0 s |
| labs-survey | 12 / 6.2k | 10 | ✓ | 12.1 s |
| labs-ingest | 17 / 5.6k | 9 | ✓ | 20.9 s |
| labs-recommend | 4 / 1.9k | 19 | ✓ | 15.9 s |

每仓判据（全部由 `opensource/verify_repos.py` 自动判定，结果落 `audit/verify-last.json`）：
`pip install --no-index --no-deps --no-build-isolation .` 成功 → 干净解释器 `import labs_x` 成功且
**`zjnote` 不可见** → `python -m labs_x --selftest` 返回 0 → `pytest tests -q` 全绿。
每仓另有一页独立核算：`opensource/audit/<repo>.md`（结论/证据/明细/边界/生成记录）。

### 2.4 独立核算的副产品：17 条主仓既有缺陷

拆分要求"喂真实输入、断言可判定输出"，于是把平时被系统环境掩盖的问题照出来了
（`opensource/audit/findings.md`）：其中 6 条高危——分类兜底解析会崩（F-01）、
搬移失败只回滚目录不回滚索引（F-04）、无 PDF 的库跨方向改分类必失败（F-07）、
`compile.py` 缺 `import time`（F-10）、`meta.json` 非原子写（F-12）、`delete_run` 越界 unlink（F-14）。
本轮**只登记不修**（用户口径：只动启动部分），并给出下一轮修复顺序。

## 3. P3 离线包（用户条目②b）

产物：`/mnt/e/zjnote-v1.44.28-offline.zip`（**122 MB**，275 个条目，`MANIFEST.md` 逐文件 sha256）。

| 组成 | 内容 |
|---|---|
| 运行时 | 官方嵌入式 CPython **3.12.10**（`python-3.12.10-embed-amd64.zip`），`._pth` 显式写入 `../deps` 与 `../` |
| 依赖 | **38 个 cp312-win_amd64 轮子**（含 numpy/Pillow/opencv/PyYAML/requests/pdfplumber/pypdfium2/pypdf/fastapi/uvicorn + **内置 OCR**：onnxruntime + rapidocr） |
| VC++ 运行库 | 9 个 dll（14.52.37029，conda-forge `vc14_runtime`）——干净 Windows 只有 2015 版 `msvcp140`，不补这步 `import onnxruntime` 必失败（实测踩到） |
| 种子库 | 3 篇**合成**论文（无版权问题）+ 笔记 + 最小 `zjnote.json`，解压即可读/检索/做综述 |
| 启动器 | `run.bat`（首次解 pip 轮子 → 离线装依赖 → 建索引 → 选端口 → 隐藏启动 → 健康等待 → 开浏览器）、`停止系统.bat`/`stop.bat` |
| 自检 | `scripts/win-verify.ps1`（12 类检查，落 `data/diag-offline-*.txt`）、`scripts/probe-*.py`（构建方回归探针） |

### 3.1 真机验收（关键）

在这台 **Windows** 上（**未装 Python、未用 WSL**），把包解压到 `E:\zjnote-v1.44.28-offline` 后：

| 步骤 | 结果 |
|---|---|
| `runtime\python.exe -V` | `Python 3.12.10` ✓ |
| `import zjnote` | `1.44.28`（包根在 `._pth` 里） ✓ |
| 首次环境准备（解 pip + 离线装 37 包） | **rc=0，46.9 s**，`deps/` 319 MB ✓ |
| `run.bat`（真实入口，全新解压） | 首次：解 pip → 离线装 37 包 → 建索引 → 选端口 8790 → 隐藏启动 → READY → 开浏览器 **无多余报错** ✓ |
| `stop.bat` / `停止系统.bat` | 停止成功、端口释放、`data/port.txt` 清理 ✓ |
| 冒烟探针 `scripts/probe-smoke.py` | **28/28 PASS**：12 个关键 import（含 `onnxruntime`/`rapidocr`）、建索引（3 文档/9 块）、检索命中、版面 5 块、渲染 PNG 103 KB、**OCR 真跑识别 13 个框**、HTTP 健康、文献池 3 条、前端首页 22 KB ✓ |

（`figtruth` 打印的 `No module named 'fitz'` 是**预期**：PyMuPDF 是 AGPL，按决策不进包，属可选兜底路径。）

## 4. P4 主仓零漂移（用户硬约束）

| 检查 | 结果 |
|---|---|
| 主仓 `pytest`（460 项） | **460 passed, 8 warnings in 87.32 s** ✓（与基线同数） |
| 行为指纹（127 页的块/统计/译文哈希） | 见 §4.1 |
| 主仓代码改动范围 | 仅 `start.sh` / `start.bat` / `zjnote/api/app.py`（启动链路）+ 新增 `opensource/**` |
| `build_repos.py --check` | 生成物与主仓一致（无手改） |

### 4.1 行为指纹（结果：零漂移）

- 基线（P0 提交后）：`127 页，digest = 9a9d1f61a2ae6c803520f6790f126e41`（`.work/os_deploy/fp_baseline_P0.json`）
- 本轮收尾重测：`127 页，digest = 9a9d1f61a2ae6c803520f6790f126e41`（`.work/os_deploy/fp_after_P4.json`）
- **逐页比对：0 页不一致**（127/127 相同）⇒ 版面块切分/角色/坐标/文本/栏结构在整轮改动后逐字节未变。

> 指纹覆盖 120 页固定随机样本 + 8 个定点页（双栏/单栏/有图卡/无图卡），每个页面哈希
> `[block_id, role, 圆整 rect, cont_cross, text]` + `columns`。任何块切分/角色/坐标/文本变化都会改 digest。

### 4.2 复跑命令（可审计）

```bash
cd <repo>
ZJNOTE_META_GEOM=1 PYTHONPATH=<repo>/.pylibs:<repo> \
  python3 .work/os_deploy/fingerprint.py .work/os_deploy/fp_after_P4.json
python3 - <<'PY'
import json
a=json.load(open('.work/os_deploy/fp_baseline_P0.json')); b=json.load(open('.work/os_deploy/fp_after_P4.json'))
diff=[k for k in a['items'] if a['items'][k]!=b['items'].get(k)]
print('页数', a['pages'], b['pages'], '| 不一致页', len(diff))
print('digest', a['digest'], b['digest'], '一致' if a['digest']==b['digest'] else '不一致')
PY
```

## 5. 交付物清单

| 产物 | 位置 |
|---|---|
| 8 个可独立开源子仓 | `opensource/repos/labs-{core,llm,taxonomy,reading,rag,survey,ingest,recommend}` |
| 生成器/校验器 | `opensource/build_repos.py`（`--check` 防漂移，`--print-matrix`） |
| 独立部署验收器 | `opensource/verify_repos.py` + `opensource/audit/verify-last.json` |
| 契约（人读） | `opensource/contracts/README.md`（能力/入口/开关/错误语义/边界表） |
| 契约测试 | `opensource/contracts/<repo>.test.py`（8 份）+ `_fixtures.py`（合成 PDF/库根/页行数据） |
| 独立核算 | `opensource/audit/<repo>.md`（8 页）+ `dependency-matrix.md` + `findings.md`（17 条缺陷） |
| 离线包与构建器 | `/mnt/e/zjnote-v1.44.28-offline.zip`、`opensource/offline/build_offline.py`、`requirements-offline.txt`、`probes/` |
| 发布流程 | `opensource/RELEASE-PIPELINE.md`（四道检查点 + 回滚 + 故障处置） |
| 启动性能记录 | `.work/os_deploy/P0-measurements.md` |

## 6. 残余风险（明确列出，不粉饰）

1. **离线包只在本机 Windows 验证过**：本机缺现代 VC++ 运行库（已随包补齐），换一台更干净的机器建议再跑一次 `scripts\win-verify.bat`。
2. **`labs-reading` 单独用时**：页面自愈重排依赖 `labs-rag`；未装时 `LAYOUT_VERSION` 回落 1、自愈跳过（版面抽取本身不受影响）。
3. **`labs-core` 库根默认 = cwd**：不设 `ZJNOTE_HOME` 时 `secrets.json` 也跟着 cwd（F-05）。
4. **子仓是派生快照**：代码在子仓有一份副本；靠 `.generated.json` + `--check` 防漂移，改代码必须回主仓改。
5. **`qa/*` 门禁不开源**：`labs-rag` 用逐字节内置副本 `_compat/resource.py` 替代（sha256 记录在生成物里）。
6. **17 条既有缺陷未修**（见 `audit/findings.md`），其中 F-04/F-07 会直接影响"没有 PDF 的纯文献库"改分类。
