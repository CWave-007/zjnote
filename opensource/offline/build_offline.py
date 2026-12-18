#!/usr/bin/env python3
"""组装 **无 Python / 无 WSL** 的 Windows 离线包（解压即用 + 自检 + 种子库）。

设计约束（第四十六轮，用户口径）
--------------------------------
· 目标机只有 Windows：不装 Python、不装 WSL、不联网；
· **全功能**：检索/阅读/翻译/综述/推荐/笔记/OCR 都要在（OCR 内置，用户已定）；
· 自带自检：`win-verify.ps1` 一次跑完 12 项检查并落 `data/diag-offline-*.txt`；
· 种子语料随包（v1.52.0）：`opensource/offline/demo/` 的 **3 篇代表论文**（Attention /
  Qwen / DeepSeek-V3 的 PDF 原文 + meta/note/ref）与 **127 页全量逐页中文译文**，
  解压打开就有东西可读；来源/许可见包内 `library/PAPERS-NOTICE.md`；
  v1.53.0（L1-B）：离线包随 PyMuPDF（AGPL-3.0-or-later）；组合分发按 AGPL，含
  LICENSE-AGPL-3.0-or-later.txt / NOTICE / THIRD-PARTY-NOTICES.md / licenses/。
  `SEEDS`（合成 PDF）只作 demo 缺失时的 fallback；
· 种子配置 `library/zjnote.json` 带 `demo: true`，模型来源**只含 DeepSeek 官方**且
  **不含任何密钥/密钥引用**（用户自己填 Key）；
· 数据在包内 `library/`（便携），可用 `ZJNOTE_HOME` 覆盖。

产物结构
--------
    zjnote-<ver>-offline/
      VERSION  MANIFEST.md  README-安装向导.txt  requirements-offline.txt
      run.bat  停止系统.bat  stop.bat
      runtime/python.exe + python312.zip …（嵌入式 CPython，官方 embed zip）
      wheels/*.whl                        （cp312 win_amd64，离线依赖）
      zjnote/  web/                       （应用代码，与主仓同源；**白名单打包**）
      library/                            （便携库根：3 篇 demo 论文 + 127 页译文 + 种子分类 + 数据目录）
      scripts/{pick_port.py,wait_ready.py,serve-hidden.vbs,win-verify.ps1,win-verify.bat,
               win-full-chain.bat, probe-full.py, offline_full_chain.py}
                                          （probe-full = 全功能复现探针；offline_full_chain = L0–L6
                                            全链路发布门禁，`win-verify.ps1 -WithLlm` / `win-full-chain.bat` 调用）
      deps/                               （首次运行由 run.bat 建；pip 装到 --target）

用法
----
    python3 opensource/offline/build_offline.py                 # 全流程（约 200 MB，需网络）
    python3 opensource/offline/build_offline.py --skip-download  # 不联网：只复用 .cache/ 缓存
    python3 opensource/offline/build_offline.py --no-zip         # 只留目录（不打 zip）
    python3 opensource/offline/build_offline.py --allow-synthetic-seed   # 仅开发包：demo 缺失时允许合成 fallback
    python3 opensource/offline/build_offline.py --verify <zip|dir>   # 只读校验（见下）

打包与校验（R48-P5，P0-5 J-06 的根治）
--------------------------------------
· **白名单打包**：`zjnote/`、`web/` 只收显式允许的扩展名/文件名（`ALLOWED_SUFFIXES`），
  并用 `EXCLUDED_NAME_RE` 显式排除 `*.bak*` `*.tmp` `*.orig` `*~` `*.pyc` `__pycache__/**`
  `.pytest_cache/**` `.env` `secrets.json` `*.sqlite` `*.pem`。旧实现是黑名单式 copytree，
  于是未跟踪的 `zjnote/data/taxonomy.yaml.bak-p2b` 被打进 v1.45.1 的 zip（J-06 FAIL）。
· **组装后自检**：包内出现上述杂物 → 构建直接失败（`assert_package_clean`）。
· **`--verify` 断言**：必备文件 / 轮子（≥20 且 win_amd64|any）/ 卫生（J-06）/
  白名单两向 / 版本三方一致（VERSION == 主仓 `__version__` == 包内 `zjnote/__init__.py`）/
  README 不滞后、CHANGELOG 有该版本条目（随包才查）/ 种子 `library/zjnote.json`
  （普通种子 providers+routes 为空；demo 种子只含 deepseek-official 且无任何密钥）/
  demo 种子数据（3 篇论文 + 逐页译文 sha256/页数/complete，对 `translation-manifest.json`）/
  无 `.env` `secrets.json` `*.sqlite` `*.pem` / 无明文 `sk-` / MANIFEST 逐文件 sha256。
· **真机全功能复现**：包内 `scripts/probe-full.py`（无 Key 段 + `--with-llm` 真 LLM 段，
  输出 PASS/FAIL/SKIP 与 `data/diag-offline-<ts>.json`；`--strict` 时 SKIP 也失败 → 发布门）。
  v1.53.9 起：LLM 段新增 `llm.survey-chain`（真实 col--demo 切片 / 大纲落盘 / 编辑保存 /
  成文 / 版本校验），`meta.import-template-pdf` 在种子无模板 PDF 时现场合成等价模板（不再 SKIP）。
· **全链路发布门禁（v1.53.9）**：`scripts/offline_full_chain.py --root <解压包> --with-llm --strict`
  逐层验收 L0 包完整性 / L1 无 Key 全视图（含 127 页 layout 全量、模板 PDF 导入、坏 PDF 拒绝、
  重启持久化、col--demo 切片）/ L2 有 Key 全链路（translate/figure/ask/notes + 综述大纲→编辑→
  成文→版本→diff→候选→提案/应用→回滚/删除）/ L3 故障注入（坏 Key、空正文、500+熔断、断连；
  不落假版本、可恢复）/ L4 浏览器 E2E（r53_browser）/ L5 包目录未被污染 / L6 JSON+Markdown 证据；
  `--strict` 下 LLM 项未执行或失败一律 FAIL（不得 SKIP 冒充通过）。
· **种子分类（v1.53.9）**：`demo/seed-collections.json` 随包 → `library/seed-collections.json`；
  读侧在 collections 为空时导入成 `col--demo`（3 篇，低于 tax 切片阈值也能综述）；`--verify`
  逐 doc_id 校验成员都在 demo 论文清单里（`library/seed-collections.json` 缺失/非法/引用不存在 → FAIL）。

为什么 pip 装到 `--target deps` 而不是 venv：嵌入式 CPython 是 zip 发行版，没有
`venv`/`ensurepip`。把 `pip` 的 wheel 解到 `deps/`、再把 `deps/` 放进 `PYTHONPATH`，
就等于"自带 pip 的独立环境"，且不需要管理员权限、不写注册表。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent          # 主仓根
OS_DIR = ROOT / "opensource"
OFF_DIR = OS_DIR / "offline"
CACHE = OFF_DIR / ".cache"
REQ_FILE = OFF_DIR / "requirements-offline.txt"
PY_VER = "3.12.10"
PY_URL = f"https://www.python.org/ftp/python/{PY_VER}/python-{PY_VER}-embed-amd64.zip"
PORT_DEFAULT = 8790
# VC++ 2015-2022 运行库（x64）：onnxruntime 的 pyd 硬依赖 msvcp140*.dll，
# 而干净的 Windows 只自带极老的 2015 版 msvcp140（实测这台机器 System32 里是 2015/07/31 的，
# 且缺 msvcp140_1.dll）→ `import onnxruntime` 直接 DLL load failed，内置 OCR 全废。
# 来源：conda-forge 的 `vc14_runtime`（对微软 VC++ 可再发行组件的合规再打包，允许随应用分发）。
VC_RUNTIME_VER = "14.52.37029"
VC_RUNTIME_URL = (f"https://conda.anaconda.org/conda-forge/win-64/"
                  f"vc14_runtime-{VC_RUNTIME_VER}-hfcedb63_45.conda")
VC_RUNTIME_DLLS = ["msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll",
                   "msvcp140_codecvt_ids.dll", "vcruntime140.dll", "vcruntime140_1.dll",
                   "vcruntime140_threads.dll", "concrt140.dll"]
APP_NAME = "zjnote"


# ---------------------------------------------------------------------------
# 0) 打包白名单 + 包内一致性断言（纯函数；R48-P5 · J-06 / N-15）
# ---------------------------------------------------------------------------
# 背景（P0-5 J-06）：离线包是**交付物**，工作树里的备份/临时/字节码文件不该随包。
# 旧实现是"黑名单"——`shutil.copytree(src, ignore=("__pycache__", "*.pyc", "gold"))`，
# 只挡了自以为了解的杂物；于是未跟踪的 `zjnote/data/taxonomy.yaml.bak-p2b`
# 被打进 v1.45.1 的 zip（发布审计 J-06 FAIL：`git ls-files` 干净 ≠ 发布物干净）。
# 现在改成**白名单**：只有显式允许的扩展名/文件名才进包，名称与目录再挡一层黑名单；
# 组装后与 `--verify` 用**同一组判据**再自检一遍（违反即构建失败）。
# 判据全部是纯函数，单测见 `tests/test_round48_offline_build.py`。

PAYLOAD_ROOTS = ("zjnote", "web")          # 按白名单收集的目录（包内顶层同名）

ALLOWED_SUFFIXES = frozenset({
    ".py", ".sql",                                    # 代码 + 迁移 SQL（zjnote/core/migrations）
    ".json", ".yaml", ".yml", ".bin",                 # 配置/数据（taxonomy.yaml、glossary、figure_vocab）
    ".html", ".htm", ".js", ".mjs", ".css", ".map", ".svg",   # 前端（web/vendor/pdfjs 是 .mjs）
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp",
    ".woff", ".woff2", ".ttf", ".otf",
    ".md", ".txt",                                    # 包内文档
})
ALLOWED_BARE_NAMES = frozenset({"LICENSE", "NOTICE", "COPYING", "README"})   # 无扩展名的法务件

EXCLUDED_DIRS = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints",
    ".git", ".hg", ".svn", "node_modules", ".cache", ".tox", ".eggs",
})

# 名称黑名单：备份 / 临时 / 编辑器残留 / 字节码 / 密钥 / 本地库。
# `\.bak(?:$|[-._])` 覆盖 `.bak`、`.bak-p2b`、`.bak.1`、`.bak_old`（J-06 的原案就是 `.bak-p2b`）。
EXCLUDED_NAME_RE = re.compile(
    r"(?:\.bak(?:$|[-._])"
    r"|\.orig$|\.rej$|\.tmp$|\.temp$|~$"
    r"|\.pyc$|\.pyo$|\.swp$|\.swo$"
    r"|^\.env(?:$|\.)|^secrets\.json$"
    r"|\.sqlite3?$|\.db$"
    r"|\.pem$|\.key$|\.p12$|\.pfx$"
    r")", re.I)

# 白名单内仍要排除的子树（与旧行为一致：gold 是开发期评测夹具，qa 门禁不随包）
EXCLUDED_REL_PREFIXES = ("zjnote/gold/",)

VERSION_INIT_REL = "zjnote/__init__.py"
VERSION_BLOCK_RE = re.compile(r"""__version__\s*=\s*["']([^"']+)["']""")

# 明文密钥特征：sk- 开头的供应商 key（DeepSeek/OpenAI 风格）。
SECRET_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")
# 配置里"密钥字段被填了值"（api_key / token / password…）；`env:`/`secret:`/`file:` 引用不算泄露。
SECRET_FIELD_RE = re.compile(
    r"""["'](?:api_key|apikey|api-key|token|secret|password|authorization)["']\s*[:=]\s*["']([^"']{8,})["']""",
    re.I)
SECRET_REF_PREFIXES = ("env:", "secret:", "file:", "keyring:", "$", "%", "<", "{{")

# ---- v1.50.0（F09）离线包许可面：包根必须有的法务件 ------------------------
#
# 离线包 = **二进制再分发**（L1-B：AGPL-3.0-or-later 组合分发；主程序原代码 MIT + 39 个轮子含 PyMuPDF + PDF.js + 嵌入式 CPython + VC++ 运行库），
# 之前这些一个都没进包：只有零散的 `VC-RUNTIME-NOTICE.txt`。任何一段许可都要求"随分发物
# 附许可文本与来源声明"，所以现在是构建门：
#   ① 仓库根 `LICENSE` / `NOTICE` **原样**复制到包根（不重新生成，避免与主仓漂移）；
#   ② `THIRD-PARTY-NOTICES.md` 由本文件生成：逐组件 名称/版本/许可/许可文本路径，
#      信息**全部取自随包的 wheel METADATA 与轮内许可文件**（不联网、不猜）；
#   ③ `licenses/<组件>/` 放轮内许可文本原文（原样字节复制）。
# 取不到的信息一律写 `unknown` 并出 WARN（`build_log["warnings"]`），**不许编**。
LEGAL_FILES = ("LICENSE", "LICENSE-AGPL-3.0-or-later.txt", "NOTICE", "SOURCE-OFFER.md")
THIRD_PARTY_NOTICES = "THIRD-PARTY-NOTICES.md"
LICENSE_DIR = "licenses"

# 许可文本识别：轮内 `dist-info/licenses/**` 或 `*.dist-info/{LICENSE,COPYING,NOTICE}*`。
# `README*` 只认 `dist-info/licenses/` 下的——flatbuffers / onnxruntime 把项目 README 也登记成
# License-File，`dist-info/README` 这种不是许可文本。
_LICENSE_FILE_RE = re.compile(r"(?:^|/)(?:licen[cs]es?/|.*\.dist-info/)?(?:LICEN[CS]E|COPYING|NOTICE)",
                              re.I)
_LICENSE_EXTRA_RE = re.compile(r"(?:^|/)licen[cs]es?/(?:README|NOTICE)[^/]*$", re.I)

# PDF.js 是**未入库**的 vendor 资产（见 MANIFEST.in 与 P4 许可审计）：包里若带了它，
# 许可只能如实标 unknown 并指向归档——它的 LICENSE 文件不在仓库里，不能凭"应该是 Apache-2.0"编。
PDFJS_MARK = "web/vendor/pdfjs/"

# 取不到 `License:` / `License-Expression:` / `Classifier: License` 时的兜底：
# 只对**发行名 → 已核实许可**的映射生效，且必须在报告里标明来源是 `fallback_map`。
# 键 = PEP 503 规范化发行名。
LICENSE_FALLBACK = {
    "rapidocr-onnxruntime": ("Apache-2.0", "wheels/rapidocr_onnxruntime-1.2.3-py3-none-any.whl"
                                           " 未随轮附许可文件；上游仓库声明 Apache-2.0"),
}

# `--verify` 的必备清单（torch：VERSION/MANIFEST/启动器/运行时/前端/种子库/自检脚本）
NEED_FILES = (
    "VERSION", "MANIFEST.md", "README.md", "README-安装向导.txt", "requirements-offline.txt",
    "run.bat", "停止系统.bat", "runtime/python.exe", "zjnote/__init__.py",
    "zjnote/data/taxonomy.yaml",          # P1-0 发布阻断：门类数据必须随包
    "LICENSE", "LICENSE-AGPL-3.0-or-later.txt", "NOTICE", "SOURCE-OFFER.md", THIRD_PARTY_NOTICES,   # v1.50.0 F09 + v1.53.0 L1-B：许可面（缺一即校验失败）
    "web/index.html", "library/papers", "library/zjnote.json",
    "scripts/win-verify.ps1", "scripts/wait_ready.py", "scripts/probe-full.py",
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def log(msg: str) -> None:
    print(f"[offline] {msg}", flush=True)


def version() -> str:
    return read_main_version()


def read_main_version(root: Path | None = None) -> str:
    """主仓版本号（唯一真源：`zjnote/__init__.py` 的 `__version__`）。"""
    p = (root or ROOT) / VERSION_INIT_REL
    try:
        m = VERSION_BLOCK_RE.search(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise SystemExit(f"读不到主仓版本号（{p}）：{e}") from e
    if not m:
        raise SystemExit(f"读不到主仓版本号：{p} 里没有 __version__")
    return m.group(1)


# ------------------------------- 白名单判据 -------------------------------- #

def _posix(rel: str | Path) -> str:
    return str(rel).replace("\\", "/").strip("/")


def payload_violation(rel: str) -> str:
    """判断一个路径是否允许进包：空串=允许，否则返回拒绝原因（构建日志/单测直接用它）。

    `rel` 是**相对主仓根**的 posix 路径（首段必须是 `zjnote` / `web`）。
    """
    rel = _posix(rel)
    parts = rel.split("/")
    if not parts or parts[0] not in PAYLOAD_ROOTS:
        return f"不在白名单根 {PAYLOAD_ROOTS}"
    if any(p in EXCLUDED_DIRS for p in parts[:-1]):
        return "排除目录"
    name = parts[-1]
    if EXCLUDED_NAME_RE.search(name):
        return "备份/临时/字节码/密钥类文件名"
    if any(rel.startswith(pref) for pref in EXCLUDED_REL_PREFIXES):
        return "排除子树"
    if name in ALLOWED_BARE_NAMES or Path(name).suffix.lower() in ALLOWED_SUFFIXES:
        return ""
    return f"扩展名不在白名单（{Path(name).suffix or '无扩展名'}）"


def is_payload_path(rel: str) -> bool:
    return payload_violation(rel) == ""


def iter_payload_files(src_root: Path) -> tuple[list[Path], list[tuple[str, str]]]:
    """遍历 `PAYLOAD_ROOTS` → （允许的绝对路径, [(被剔除的相对路径, 原因)]）。"""
    keep: list[Path] = []
    dropped: list[tuple[str, str]] = []
    for top in PAYLOAD_ROOTS:
        base = src_root / top
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src_root).as_posix()
            why = payload_violation(rel)
            if why:
                dropped.append((rel, why))
            else:
                keep.append(f)
    return keep, dropped


def hygiene_violations(names: list[str]) -> list[str]:
    """包内路径清单 → 违规项（备份/临时/字节码/密钥/本地库）。zip 与目录两种形态共用。

    这是 J-06 的正向检查：**不管文件怎么来的**（copytree / 用户手放 / 旧脚本残留），
    只要包内出现 `.bak*`、`.pyc`、`__pycache__/`、`.env`、`*.sqlite` 就报出来。
    """
    out: list[str] = []
    for raw in names:
        rel = _posix(raw)
        if not rel or str(raw).endswith("/"):
            continue                                  # 目录条目（zip 里以 / 结尾）
        parts = rel.split("/")
        if any(p in EXCLUDED_DIRS for p in parts[:-1]):
            out.append(rel)
            continue
        if EXCLUDED_NAME_RE.search(parts[-1]):
            out.append(rel)
    return sorted(set(out))


def non_whitelisted_payload(names: list[str]) -> list[str]:
    """包内 `zjnote/` `web/` 下不在白名单里的文件。

    两个方向都要查：白名单**漏了真资产**会被静默丢件（发布包缺功能），
    **多收了杂物**则是 J-06。构建侧靠这个函数打印剔除清单，verify 侧靠它兜底。
    """
    out: list[str] = []
    for raw in names:
        if str(raw).endswith("/"):
            continue
        rel = _posix(raw)
        if rel.split("/")[0] not in PAYLOAD_ROOTS:
            continue
        if not is_payload_path(rel):
            out.append(rel)
    return sorted(set(out))


# ------------------------------- 版本一致判据 ------------------------------ #

def init_version_of(text: str) -> str:
    m = VERSION_BLOCK_RE.search(text or "")
    return m.group(1) if m else ""


def parse_version_block(text: str) -> dict[str, str]:
    """解析包内 `VERSION` 文件。

    格式（`assemble()` 生成）：
        首行  `v1.45.1`
        次行  `zjnote 1.45.1`
        第三 `python 3.12.10 (embedded, win_amd64)`
        第四 `built 2026-12-02T20:29:55`
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    out: dict[str, str] = {"version": "", "package_version": "", "built": ""}
    if lines:
        m = re.match(r"^v?(\d+\.\d+\.\d+)$", lines[0])
        out["version"] = m.group(1) if m else ""
    for ln in lines[1:6]:
        m = re.match(r"^zjnote\s+(\d+\.\d+\.\d+)", ln)
        if m:
            out["package_version"] = m.group(1)
        m = re.match(r"^built\s+(.+)$", ln)
        if m:
            out["built"] = m.group(1)
    return out


def version_problems(version_text: str, init_text: str, *,
                     main_version: str | None = None,
                     version_rel: str = "VERSION") -> list[str]:
    """包内三方版本一致性：`VERSION` == 主仓 `__version__` == 包内 `zjnote/__init__.py`。"""
    info = parse_version_block(version_text)
    ver = info["version"]
    probs: list[str] = []
    if not ver:
        probs.append(f"{version_rel} 首行不是 vX.Y.Z")
    if main_version and ver and ver != main_version:
        probs.append(f"{version_rel}={ver} 与主仓 __version__={main_version} 不一致")
    if ver and info["package_version"] and info["package_version"] != ver:
        probs.append(f"{version_rel} 内部不一致：首行 {ver} / zjnote 行 {info['package_version']}")
    iv = init_version_of(init_text)
    if not iv:
        probs.append("包内 zjnote/__init__.py 读不到 __version__")
    elif ver and iv != ver:
        probs.append(f"包内 zjnote/__init__.py 版本 {iv} != VERSION {ver}")
    return probs


def _ver_tuple(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", v or "")[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def doc_version_issues(rel: str, text: str, package_version: str, *,
                       kind: str = "readme") -> tuple[list[str], list[str]]:
    """README / CHANGELOG 的版本一致性 →（problems, warnings）。

    分级取舍（都是发布审计 V-03 / V-04 的现场口径）：
      · README 的版本块是**对外第一屏**，写明**低于**包版本 = 陈旧 ⇒ FAIL；
        写"当前开发线 vX.Y.x"（高于包版本）只是开发线注记 ⇒ WARN；
      · CHANGELOG 的硬门是"包版本必须有条目"，最新条目落后只算 WARN（可能发布时还没回填）。
    """
    problems: list[str] = []
    warnings: list[str] = []
    if kind == "readme":
        head = "\n".join((text or "").splitlines()[:30])
        found = re.findall(r"v(\d+\.\d+\.\d+)", head)
        if not found:
            warnings.append(f"{rel}: 前 30 行没有 vX.Y.Z 版本块，无法核对（对外首页建议写清版本）")
            return problems, warnings
        if package_version in found:
            return problems, warnings
        older = sorted({v for v in found if _ver_tuple(v) < _ver_tuple(package_version)})
        if older:
            problems.append(
                f"{rel}: 版本块滞后（{', '.join('v' + v for v in older)} < v{package_version}，发布审计 V-04 类）")
        else:
            warnings.append(
                f"{rel}: 版本块 {sorted({'v' + v for v in found})} 高于包版本 v{package_version}（开发线注记？）")
        return problems, warnings
    heads = re.findall(r"(?m)^##\s+v(\d+\.\d+\.\d+)", text or "")
    if not heads:
        problems.append(f"{rel}: 没有 `## vX.Y.Z` 版本条目（发布留痕缺失，V-03 类）")
        return problems, warnings
    if package_version not in heads:
        problems.append(f"{rel}: 缺 v{package_version} 条目（发布留痕缺失，V-03 类）")
    elif heads[0] != package_version:
        warnings.append(f"{rel}: 最新条目 v{heads[0]} 不是包版本 v{package_version}（发布时回填？）")
    return problems, warnings


# ------------------------------- 配置/密钥判据 ----------------------------- #

def seed_config_problems(rel: str, obj: object) -> list[str]:
    """种子配置（`library/zjnote.json`）校验：普通种子不带密钥引用，demo 种子只含官方来源。

    两套语义（v1.52.0 · P2）：
      · **普通种子**（老口径，未变）：`providers` / `routes` 必须为空 —— 防密钥引用随包；
      · **demo 种子**（`"demo": true`）：允许 `providers` 只有 `deepseek-official`（内置模型来源
        仅 DeepSeek 官方），但**仍不得出现任何密钥/密钥引用**，且不得出现南湖等其它来源。
        这条放宽是构建器内的 demo 语义，不改变普通 seed 的旧判据。
    """
    if not isinstance(obj, dict):
        return [f"{rel}: 顶层不是 JSON 对象"]
    if obj.get("demo") is True:
        return _demo_seed_config_problems(rel, obj)
    probs: list[str] = []
    for key in ("providers", "routes"):
        val = obj.get(key)
        if val:
            probs.append(f"{rel}: {key} 非空（种子配置不得带 provider/route，防密钥引用随包）")
    return probs


# demo 内置模型来源（v1.52.0）：只允许这一个 profile，其余来源一律视为违规。
DEMO_SEED_PROVIDER = "deepseek-official"
# 密钥字段/引用的名字特征：种子配置里一旦出现就是违规（值本身由 secret_hits 负责）。
_KEY_FIELD_RE = re.compile(r"api[_-]?key|secret|password|authorization|token", re.I)


def _walk_keys(obj, path: str = "") -> list[tuple[str, object]]:
    """递归收集 (键路径, 值)，用于 demo 种子配置的密钥字段扫描。"""
    out: list[tuple[str, object]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            out.append((p, v))
            out.extend(_walk_keys(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(_walk_keys(v, f"{path}[{i}]"))
    return out


def _demo_seed_config_problems(rel: str, obj: dict) -> list[str]:
    """`demo: true` 种子配置的判据（构建器内放宽后的 demo 语义）。"""
    probs: list[str] = []
    providers = obj.get("providers")
    if not isinstance(providers, dict) or not providers:
        probs.append(f"{rel}: demo 种子必须有 providers（只能含 {DEMO_SEED_PROVIDER}）")
        providers = {}
    else:
        extra = sorted(set(map(str, providers)) - {DEMO_SEED_PROVIDER})
        if extra:
            probs.append(f"{rel}: demo 种子只允许 {DEMO_SEED_PROVIDER} 来源，多出：{', '.join(extra)}")
        p = providers.get(DEMO_SEED_PROVIDER)
        if not isinstance(p, dict):
            probs.append(f"{rel}: demo 种子的 providers.{DEMO_SEED_PROVIDER} 不是对象")
        else:
            if not str(p.get("label") or "").strip():
                probs.append(f"{rel}: demo 种子的 {DEMO_SEED_PROVIDER}.label 为空")
            if not str(p.get("base_url") or "").strip():
                probs.append(f"{rel}: demo 种子的 {DEMO_SEED_PROVIDER}.base_url 为空")
            if not p.get("models"):
                probs.append(f"{rel}: demo 种子的 {DEMO_SEED_PROVIDER}.models 为空")
            if p.get("enabled") is not True:
                probs.append(f"{rel}: demo 种子的 {DEMO_SEED_PROVIDER}.enabled 必须为 true")
    routes = obj.get("routes")
    if routes:
        probs.append(f"{rel}: demo 种子的 routes 必须为空（默认路由由产品内置，不放密钥/来源引用）")
    # 密钥面：任何键名含 api_key/secret/password/authorization/token 的**非空值**都算违规；
    # `api_key_ref` 即使指向 env: 也不允许出现在随包种子配置里（用户自己填 Key 后才写）。
    for path, val in _walk_keys(obj):
        leaf = path.rsplit(".", 1)[-1]
        if not _KEY_FIELD_RE.search(leaf):
            continue
        if isinstance(val, str) and val.strip():
            probs.append(f"{rel}: demo 种子不得带密钥字段值（{path}）")
        elif isinstance(val, (int, float)) and val:
            probs.append(f"{rel}: demo 种子不得带密钥字段值（{path}）")
    text = json.dumps(obj, ensure_ascii=False)
    if "nanhuinfer" in text or "南湖" in text:
        probs.append(f"{rel}: demo 种子不得出现南湖（nanhuinfer）来源")
    return probs


def secret_hits(rel: str, text: str) -> list[str]:
    """文本里的明文密钥特征 → 命中说明（`sk-…` 与"密钥字段有值"）。"""
    hits: list[str] = []
    m = SECRET_TOKEN_RE.search(text or "")
    if m:
        hits.append(f"{rel}: 疑似明文 API Key（{m.group(0)[:6]}…）")
    for mm in SECRET_FIELD_RE.finditer(text or ""):
        val = mm.group(1).strip()
        if not val or val.lower() in {"none", "null", "true", "false"}:
            continue
        if val.startswith(SECRET_REF_PREFIXES):
            continue
        hits.append(f"{rel}: 密钥字段被填了值（{mm.group(0)[:32]}…）")
    return hits


def secret_scan_targets(names: list[str]) -> list[str]:
    """哪些包内文件要扫内容（密钥）。

    只扫**配置/种子数据**：`library/**`、任何 `zjnote.json` / `zjnote.yaml` / `.env*`。
    `zjnote/` `web/` 的应用代码与包内 README **不扫**——它们会合法地写 `sk-xxx` 这类格式示例，
    扫了只会制造假阳性（文件名层面的 `.env`/`secrets.json` 拦截由 `hygiene_violations` 负责）。
    """
    out: list[str] = []
    for raw in names:
        if str(raw).endswith("/"):
            continue
        rel = _posix(raw)
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith("library/"):
            out.append(rel)
        elif name.startswith(".env") or name in {"secrets.json", "zjnote.json", "zjnote.yaml"}:
            out.append(rel)
    return sorted(set(out))


# ------------------------------- 轮子判据 ---------------------------------- #

def wheel_problems(names: list[str], *, minimum: int = 20) -> list[str]:
    """`wheels/` 的数量与平台：≥20 个且都是 win_amd64 / any（纯 Python 轮）。"""
    whls = [_posix(n).rsplit("/", 1)[-1] for n in names if _posix(n).lower().endswith(".whl")]
    probs: list[str] = []
    if len(whls) < minimum:
        probs.append(f"wheels/ 轮子数量异常：{len(whls)}（要求 ≥{minimum}）")
    for w in whls:
        if "win_amd64" not in w and "-any.whl" not in w:
            probs.append(f"轮子平台不对：{w}")
    return probs


def package_rel_paths(pkg: Path) -> list[str]:
    """包内所有文件（posix 相对路径，已排序）。

    zip 形态不需要先解压：`zipfile.namelist()` 直接喂给 `hygiene_violations()` /
    `non_whitelisted_payload()` 即可（它们只认路径字符串）。
    """
    return sorted(f.relative_to(pkg).as_posix() for f in pkg.rglob("*") if f.is_file())


def license_face_problems(pkg: Path, rels: list[str]) -> tuple[list[str], list[str]]:
    """许可面校验（v1.50.0 · F09，纯读盘）。返回 (problems, warnings)。

    problems（FAIL）：
      · 包根缺 `LICENSE` / `NOTICE` / `THIRD-PARTY-NOTICES.md`；
      · 包内 `wheels/*.whl` 有没被 `THIRD-PARTY-NOTICES.md` 覆盖的（GPL 类型的漏登是发布事故）；
      · `THIRD-PARTY-NOTICES.md` 没提"构建过程不联网"/信息源声明（防止被当成完整法律意见）。
    warnings（WARN，不阻断）：
      · NOTICE 里有 `unknown` 许可项 → 发布前必须核实；
      · `licenses/` 目录缺失（轮子都没带许可文本）。
    """
    problems: list[str] = []
    warnings: list[str] = []
    for name in LEGAL_FILES + (THIRD_PARTY_NOTICES,):
        if not (pkg / name).is_file():
            problems.append(f"许可面缺 {name}（F09：二进制再分发必须随包附许可与来源声明）")
    notice = pkg / THIRD_PARTY_NOTICES
    if not notice.is_file():
        return problems, warnings
    text = notice.read_text(encoding="utf-8", errors="replace")
    # 每个随包轮子都必须出现在清单里（发行名匹配，大小写/下划线不敏感）
    flat = _norm_dist(text)
    for rel in rels:
        if rel.startswith("wheels/") and rel.lower().endswith(".whl"):
            stem = rel.rsplit("/", 1)[-1].split("-")
            if len(stem) < 2:
                continue
            # `null` 是 str.translate 的默认表，会被 _norm_dist 当 dict 用 → 这里分开做规范化
            dist = re.sub(r"[-_.]+", "-", stem[0]).lower()
            if dist not in flat:
                problems.append(f"THIRD-PARTY-NOTICES.md 没覆盖随包轮子：{rel}")
    if "不联网" not in text:
        problems.append("THIRD-PARTY-NOTICES.md 缺「构建过程不联网」的信息源声明")
    if "`unknown`" in text or "**unknown**" in text:
        warnings.append(f"{THIRD_PARTY_NOTICES} 里有许可 unknown 项 → 发布前逐项核实（见 §4）")
    if LICENSE_DIR + "/" not in text and not any(r.startswith(LICENSE_DIR + "/") for r in rels):
        warnings.append(f"包内没有 {LICENSE_DIR}/（轮子未随许可文本）")
    return problems, warnings


def assert_package_clean(pkg: Path, *, where: str = "构建自检") -> None:
    """组装后自检：包内不得有备份/临时/字节码/密钥/本地库文件（违反即构建失败）。"""
    rels = package_rel_paths(pkg)
    bad = hygiene_violations(rels)
    if bad:
        shown = "\n".join(f"   - {x}" for x in bad[:20])
        raise SystemExit(
            f"✗ {where}失败：包内出现「备份/临时/字节码/密钥类」文件（J-06）。\n"
            f"   这些文件不该随交付物发布，请清掉源码树里的同名文件后重跑：\n{shown}"
            + (f"\n   …共 {len(bad)} 个" if len(bad) > 20 else ""))


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    log("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run(cmd, text=True, capture_output=True, **kw)


def human(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


# ---------------------------------------------------------------------------
# 1) 依赖轮子（离线）
# ---------------------------------------------------------------------------

def download_wheels(force: bool) -> list[Path]:
    dest = CACHE / "wheels"
    dest.mkdir(parents=True, exist_ok=True)
    stamps = dest / ".pip-download-ok"
    if stamps.exists() and not force:
        log(f"复用已下载轮子：{len(list(dest.glob('*.whl')))} 个（{human(sum(f.stat().st_size for f in dest.glob('*.whl')))}）")
    else:
        r = run([sys.executable, "-m", "pip", "download", "--only-binary=:all:",
                 "--platform", "win_amd64", "--python-version", "312", "--implementation", "cp",
                 "--abi", "cp312", "--dest", str(dest), "-r", str(REQ_FILE)])
        if r.returncode != 0:
            raise SystemExit(f"轮子下载失败：\n{(r.stderr or r.stdout)[-2000:]}")
        stamps.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
    # pip 自己的轮子：**运行期不需要**，但首次引导需要（嵌入版没有 pip，也没有 ensurepip）。
    # 少了它，run.bat 的"把 pip 解进 deps"就会落空 → `No module named pip`（实测踩过）。
    if not list(dest.glob("pip-*.whl")):
        r = run([sys.executable, "-m", "pip", "download", "--only-binary=:all:", "--no-deps",
                 "--dest", str(dest), "pip"])
        if r.returncode != 0:
            raise SystemExit(f"pip 轮子下载失败：\n{(r.stderr or r.stdout)[-1000:]}")
        log("补下 pip 引导轮子：pip")
    got = sorted(dest.glob("*.whl"))
    log(f"轮子就绪：{len(got)} 个（{human(sum(f.stat().st_size for f in got))}）")
    return got


def download_runtime(force: bool) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / f"python-{PY_VER}-embed-amd64.zip"
    if out.exists() and not force and out.stat().st_size > 8_000_000:
        log(f"复用嵌入式 Python：{out.name}（{human(out.stat().st_size)}）")
        return out
    r = run(["curl", "-fsSL", "-o", str(out), PY_URL])
    if r.returncode != 0 or not out.exists():
        raise SystemExit(f"嵌入式 Python 下载失败：{PY_URL}\n{(r.stderr or '')[-500:]}")
    log(f"嵌入式 Python 就绪：{out.name}（{human(out.stat().st_size)}）")
    return out


def ensure_vcruntime(force: bool = False, *, allow_download: bool = True) -> Path:
    """取一份 VC++ 14.x 运行库（只需要里面的 9 个 dll），缓存在 .cache/vc14_runtime。"""
    dest = CACHE / "vc14_runtime"
    if dest.is_dir() and (dest / "msvcp140.dll").exists() and not force:
        return dest
    if not allow_download:
        raise SystemExit(
            f"--skip-download：缓存里没有 VC++ 运行库（{dest}）。"
            "先联网完整跑一次 `build_offline.py`（不用 --skip-download），或去掉该参数。")
    dest.mkdir(parents=True, exist_ok=True)
    pkg = CACHE / f"vc14_runtime-{VC_RUNTIME_VER}.conda"
    if not pkg.exists() or force:
        r = run(["curl", "-LfsS", "-o", str(pkg), VC_RUNTIME_URL])
        if r.returncode != 0 or not pkg.exists():
            raise SystemExit(f"VC++ 运行库下载失败：{VC_RUNTIME_URL}\n{(r.stderr or '')[-300:]}")
    import io
    import tarfile
    import zipfile
    z = zipfile.ZipFile(pkg)
    inner = [n for n in z.namelist() if n.endswith(".tar.zst")][0]
    raw = z.read(inner)
    got = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:zst") as tf:
        for m in tf.getmembers():
            if m.isfile() and Path(m.name).name in VC_RUNTIME_DLLS and not m.name.startswith("info"):
                (dest / Path(m.name).name).write_bytes(tf.extractfile(m).read())
                got += 1
    log(f"VC++ 运行库就绪：{got} 个 dll（{VC_RUNTIME_VER}，来自 conda-forge vc14_runtime）")
    return dest


def wheel_names(wheels: list[Path]) -> dict[str, str]:
    """发行名 → 精确版本（写进 MANIFEST，便于以后复现这一包）。"""
    out: dict[str, str] = {}
    for w in wheels:
        parts = w.name.split("-")
        if len(parts) >= 2:
            out[parts[0].lower().replace("_", "-")] = parts[1]
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# 3b) 许可面（v1.50.0 · F09）：LICENSE / NOTICE / THIRD-PARTY-NOTICES.md
#
# 设计约束（用户口径）：
#   · **不联网**：许可信息只从随包的 wheel METADATA 与轮内许可文本取；
#   · **不许编**：取不到就写 `unknown` 并把 WARN 记进 build_log / 构建日志；
#   · 仓库根 LICENSE/NOTICE 原样复制，**不重新生成**（避免与主仓漂移）。
# 纯函数（`collect_wheel_license` / `render_third_party_notices`）单测见
# `tests/test_v150_install.py`；副作用函数 `write_license_bundle` 真复制文件。
# ---------------------------------------------------------------------------

def _norm_dist(name: str) -> str:
    """PEP 503 名称规范化（`PyYAML` → `pyyaml`，`pdfminer.six` → `pdfminer-six`）。"""
    return re.sub(r"[-_.]+", "-", (name or "").strip()).lower()


def wheel_stem(name: str) -> str:
    """轮子文件名 → `licenses/` 下的目录名（`PyYAML-6.0.3-…` → `pyyaml-6.0.3`）。"""
    parts = Path(name).name.split("-")
    if len(parts) < 2:
        return Path(name).stem
    ver = re.sub(r"\+.*$", "", parts[1])         # 本地版本号（+cu121）不进目录名
    return re.sub(r"[^A-Za-z0-9._-]", "", parts[0].replace("_", "-").lower() + "-" + ver)


def _parse_metadata(text: str) -> dict:
    """解析 PEP 566 METADATA 里我们关心的字段（多值字段保留列表）。"""
    meta: dict = {"license_files": [], "classifiers": [], "project_urls": {}}
    for line in text.splitlines():
        if not line.strip():
            break                                  # 头部到空行为止（正文是长描述）
        key, sep, val = line.partition(":")
        if not sep:
            continue
        key, val = key.strip(), val.strip()
        if key == "License-File":
            meta["license_files"].append(val)
        elif key == "Classifier":
            meta["classifiers"].append(val)
        elif key == "Project-URL":
            url_name, _, url = val.partition(",")
            meta["project_urls"][url_name.strip()] = url.strip()
        elif key in ("Name", "Version", "License", "License-Expression", "Home-page",
                     "Requires-Python", "Summary", "Author", "Author-email", "Maintainer"):
            meta[key] = val
    return meta


def collect_wheel_license(whl: Path) -> dict:
    """从一个 wheel 里取**许可相关事实**（只读 zip，不联网）。

    返回：name / version / license / license_source / license_files / license_dirs /
          known（False → 许可 unknown）/ homepage
    """
    out: dict = {"wheel": Path(whl).name, "name": "", "version": "", "license": "unknown",
                 "license_source": "unknown", "license_files": [], "license_dirs": [],
                 "known": False, "homepage": ""}
    try:
        z = zipfile.ZipFile(Path(whl))
    except (OSError, zipfile.BadZipFile) as e:                    # 损坏的轮子 → 如实记 unknown
        out["error"] = f"打开轮子失败：{e}"
        return out
    with z:
        names = z.namelist()
        metas = [n for n in names if re.fullmatch(r"[^/]+\.dist-info/METADATA", n)]
        meta: dict = {}
        if metas:
            try:
                meta = _parse_metadata(z.read(metas[0]).decode("utf-8", "replace"))
            except (OSError, KeyError) as e:
                out["error"] = f"读 METADATA 失败：{e}"
        out["name"] = meta.get("Name", "") or Path(whl).name.split("-")[0]
        out["version"] = meta.get("Version", "") or (
            Path(whl).name.split("-")[1] if len(Path(whl).name.split("-")) > 1 else "")
        out["homepage"] = (meta.get("Home-page", "")
                           or meta["project_urls"].get("Homepage", "")
                           or meta["project_urls"].get("Source", "")
                           or meta["project_urls"].get("Repository", ""))

        # 许可标识：License-Expression（PEP 639）优先，其次 License 字段，再次 License 分类器
        lic = meta.get("License-Expression")
        src = "License-Expression"
        if not lic:
            raw = (meta.get("License") or "").strip()
            # 有些项目把**整段许可正文**塞进 License 字段（onnxruntime / protobuf）→ 只留首行摘要
            if raw and len(raw) <= 120 and "\n" not in raw:
                lic, src = raw, "License"
            elif raw:
                lic, src = "unknown", "License（字段里是正文，不是 SPDX 标识，见许可文本）"
        if not lic:
            cls = [c.split("::")[-1].strip() for c in meta["classifiers"]
                   if c.startswith("License ::")]
            # "License :: OSI Approved" 这种只有一层的分类器不带具体许可，不算数
            cls = [c for c in cls if c not in ("", "OSI Approved")]
            if cls:
                lic, src = " OR ".join(sorted(set(cls))), "Classifier: License"
        if not lic or lic.lower() == "unknown":
            fb = LICENSE_FALLBACK.get(_norm_dist(out["name"]))
            if fb:
                lic, src = fb[0], f"fallback_map（{fb[1]}）"
            elif src.startswith("License（"):
                pass                                           # 保留"正文非 SPDX"的说明
            else:
                lic, src = "unknown", "unknown"

        # 轮内许可文本：只认 dist-info 下的 LICENSE/COPYING/NOTICE（排除包内**代码**子模块）
        # 只取**文件**：numpy 这类轮子在 `dist-info/licenses/` 下塞了 `*.d/` 目录项，
        # 让 `mkdir` 先被目录占位（ENOTDIR / FileExists）
        in_dist = [n for n in names if not n.endswith("/")
                   and re.search(r"\.dist-info/", n)
                   and (_LICENSE_FILE_RE.search(n) or _LICENSE_EXTRA_RE.search(n))]
        out["license_files"] = sorted(in_dist)
        out["license_dirs"] = sorted({"/".join(n.split("/")[:-1]) for n in in_dist})
        if src.startswith("License（") and in_dist:
            out["license"] = "unknown"                         # 正文在 licenses/ 里，标识不猜
            out["license_source"] = src
        else:
            out["license"] = lic or "unknown"
            out["license_source"] = src
        out["known"] = out["license"] != "unknown"
        # 标了许可但**一个许可文本都没有** → 也记 WARN（"声明了但没附文本"）
        if out["known"] and not in_dist and not src.startswith("fallback_map"):
            out["license_files"] = []
    return out


def collect_vendor_licenses(pkg: Path) -> list[dict]:
    """包内非轮子组件的许可面（PDF.js / VC++ 运行库 / 嵌入式 CPython）。

    只做**取证**，不做推断：PDF.js 的 LICENSE 若不在包内就写 unknown 并指向归档要求。
    """
    out: list[dict] = []
    # · PDF.js：vendor 资产未入库（MANIFEST.in 注释与 P4 许可审计），包里带了才登记
    pdfjs = sorted(p for p in pkg.rglob("pdf*.mjs") if PDFJS_MARK in p.as_posix())
    if pdfjs:
        lic = [p for p in (pkg / "web" / "vendor" / "pdfjs").rglob("*")
               if p.is_file() and _LICENSE_FILE_RE.search(p.name)]
        _pjv = "unknown"
        try:
            _pj = json.loads((pkg / "web" / "vendor" / "pdfjs" / "package.json").read_text(encoding="utf-8"))
            _pjv = str(_pj.get("version") or "unknown")
        except Exception:
            pass
        out.append({
            "name": "PDF.js (pdfjs-dist, vendored under web/vendor/pdfjs)",
            "version": _pjv,
            "license": "Apache-2.0" if lic else "unknown",
            "license_source": "包内许可文件" if lic else "unknown（vendor 目录无 LICENSE，见归档）",
            "license_dirs": sorted({p.parent.as_posix() for p in lic}),
            "required_by": "web/ 阅读器 PDF 渲染（可选降级：缺 vendor 也能起服务）",
        })
    # · VC++ 运行库：包根 VC-RUNTIME-NOTICE.txt 是唯一事实源（构建时生成）
    vc_note = pkg / "VC-RUNTIME-NOTICE.txt"
    # 只数**我们放进去的** VC++ 运行库（runtime/ 下还有 CPython 自带的 libssl/sqlite3 等 dll，
    # 那是 PSF 发行版的一部分，混进来会把"随包原因"写错）
    rt_dir = pkg / "runtime"
    dlls = sorted(p.name for p in rt_dir.glob("*.dll")
                  if p.name.lower() in {d.lower() for d in VC_RUNTIME_DLLS}) \
        if rt_dir.is_dir() else []
    if vc_note.is_file() or dlls:
        out.append({
            "name": "Microsoft Visual C++ 2015-2022 x64 Redistributable（conda-forge vc14_runtime 再打包）",
            "version": VC_RUNTIME_VER,
            "license": "Microsoft Visual C++ Redistributable（允许随应用分发）",
            "license_source": "VC-RUNTIME-NOTICE.txt" if vc_note.is_file() else "unknown（缺 VC-RUNTIME-NOTICE.txt）",
            "license_dirs": [],
            "required_by": "内置 OCR：onnxruntime 的 msvcp140*.dll 硬依赖；runtime/ 下 "
                           + (f"{len(dlls)} 个 dll" if dlls else "dll 清单读不到"),
        })
    # · 嵌入式 CPython：python.org 官方 embed zip（PSF-2.0）
    rt = pkg / "runtime"
    if (rt / "python.exe").is_file() or (rt / "python312.zip").is_file():
        # embed zip 里带的许可是 `runtime/LICENSE.txt`（**不是** LICENCE 拼写——按实际文件取）
        cpy_lic = sorted(p for p in rt.glob("LICEN[CS]E*"))
        out.append({
            "name": "CPython（python.org embed-amd64 发行版）",
            "version": PY_VER,
            "license": "PSF-2.0" if cpy_lic else "unknown",
            "license_source": "/".join([rt.name, cpy_lic[0].name]) if cpy_lic
            else "unknown（embed zip 里没有 LICENSE.txt）",
            "license_dirs": [f"{rt.name}/{p.name}" for p in cpy_lic],
            "required_by": "包内解释器（run.bat 直接调用 runtime/python.exe）",
        })
    return out


def render_third_party_notices(components: list[dict], *, version_tag: str = "",
                               main_version: str = "", vendor: list[dict] | None = None,
                               site_packages: str = "deps/") -> tuple[str, list[str]]:
    """渲染 `THIRD-PARTY-NOTICES.md`。返回 (正文, warnings)。

    只有**事实**：标识与版本来自轮子 METADATA，路径是**文件真正落在包里的位置**
    （`components[i]["license_dirs"]` 由 `write_license_bundle` 填，指向 `licenses/<名>-<版本>/`）；
    取不到的许可写 `unknown` 并出 WARN —— 构建日志与测试都能看到。
    """
    vendor = vendor or []
    # 两类都算"待核实"：① 许可标识取不到（unknown）；② 标了许可但轮里没附许可文本
    # （声明与文本不匹配 —— 发布前必须要么补文本、要么在归档里注明来源）
    unknown = [c for c in components
               if not c.get("known", c.get("license") != "unknown")
               or not c.get("license_files")]
    unknown += [v for v in vendor if v.get("license") == "unknown"]
    lines = [
        "# THIRD-PARTY-NOTICES — zjnote 离线包",
        "",
        f"- 生成时间：{time.strftime('%Y-%m-%dT%H:%M:%S')}",
        f"- 离线包版本：{version_tag or 'unknown'}　主程序版本：{main_version or 'unknown'}",
        f"- 覆盖内容：{len(components)} 个随包 Python 轮子 + {len(vendor)} 个非轮子组件"
        "（PDF.js / VC++ 运行库 / 嵌入式 CPython）",
        "- 信息来源：随包轮子的 `dist-info/METADATA`（PEP 566）与轮内许可文件。"
        "**构建过程不联网**：许可标识与文本都从随包的轮子字节里取；取不到的如实标为未知（见 §4），"
        "不按上游惯例推断。",
        f"- 许可文本：本文件同级的 `{LICENSE_DIR}/<发行名>-<版本>/`（轮内许可文件**原样字节**复制）；"
        f"`{site_packages}` 下是安装后的同一批文件。",
        "- 组合分发许可：**AGPL-3.0-or-later**（v1.53.0 L1-B；主程序原创代码另见 MIT `LICENSE`；"
        "阅读器/PyMuPDF 组合按 AGPL；见包根 `LICENSE-AGPL-3.0-or-later.txt` / `NOTICE`）。",
        "",
        "## 1. Python 轮子",
        "",
        "| 发行名 | 版本 | 许可 | 许可文本路径 | 许可标识来源 |",
        "|---|---|---|---|---|",
    ]
    for c in sorted(components, key=lambda x: _norm_dist(x.get("name", ""))):
        lic = c.get("license", "unknown")
        if c.get("license_dirs"):
            paths = ", ".join(f"`{d}/`" for d in c["license_dirs"])
        elif c.get("license_files"):
            paths = "**unknown**（复制失败，轮内原位置："
            paths += f"`{c['license_files'][0]}`）"
        else:
            paths = "**unknown**（轮内无许可文件）"
        mark = "" if lic != "unknown" else " ⚠"
        lines.append(f"| {c.get('name') or 'unknown'} | {c.get('version') or 'unknown'} "
                     f"| {lic}{mark} | {paths} | {c.get('license_source', 'unknown')} |")
    lines += [
        "",
        "## 2. 非轮子组件",
        "",
        "| 组件 | 版本 | 许可 | 许可文本路径 | 随包原因 |",
        "|---|---|---|---|---|",
    ]
    for v in vendor:
        dirs = v.get("license_dirs") or []
        if dirs and all(d.lower().endswith((".txt", ".md", ".rst")) for d in dirs):
            paths = ", ".join(f"`{d}`" for d in dirs)            # 具体文件（runtime/LICENSE.txt）
        elif dirs:
            paths = ", ".join(f"`{d}/`" for d in dirs)           # 目录
        else:
            paths = f"`{v.get('license_source')}`"
        mark = "" if v.get("license") != "unknown" else " ⚠"
        lines.append(f"| {v.get('name')} | {v.get('version')} | {v.get('license')}{mark} "
                     f"| {paths} | {v.get('required_by', '')} |")
    lines += [
        "",
        "## 3. 未随包组件（对等说明）",
        "",
        "- **PyMuPDF（`fitz`）AGPL-3.0-or-later（v1.53.0 L1-B 已随包）**：见第 1 节 `PyMuPDF` 行；"
        "组合分发按 AGPL；源码提供：https://github.com/pymupdf/PyMuPDF 与包内/主仓源码。",
        "- **playwright / pywebview / keyring**：质量门与可选桌面壳，不随包发布。",
        "",
        "## 4. 已知 unknown 项",
        "",
    ]
    if unknown:
        for u in unknown:
            name = u.get("name") or u.get("wheel")
            if not u.get("known", u.get("license") != "unknown"):
                why = u.get("license_source") or u.get("error") or "来源缺失"
                lines.append(f"- `{name}`：许可 = `unknown`（{why}）")
            else:
                lines.append(f"- `{name}`：许可标识可取（{u.get('license')}，"
                             f"来源 {u.get('license_source')}），但**轮内无许可文本**→ 文本路径 `unknown`")
        lines += ["", "> ⚠ 发布前必须逐项核实：要么补许可文本、要么补 `LICENSE_FALLBACK` 并注明来源。"]
    else:
        lines.append("无。全部组件的许可标识都从随包文件取到；缺许可文本的组件已在第 1 节标出。")
    lines.append("")
    return "\n".join(lines), [c.get("name") or c.get("wheel") or "?" for c in unknown]


def write_license_bundle(pkg: Path, wheels: list[Path], *, version_tag: str = "") -> dict:
    """把 LICENSE / NOTICE / THIRD-PARTY-NOTICES.md / licenses/ 写进包根。

    返回 build_log（warnings 供构建日志与 `--verify` 报告使用）。
    许可文本**原样字节复制**（不转码、不改写）；取不到就打 WARN，不填假值。
    """
    log_ = {"legal_files": [], "third_party": THIRD_PARTY_NOTICES, "components": 0,
            "unknown": [], "warnings": []}
    # ① 仓库根法务件原样进包根（缺一个都不构建）
    for name in LEGAL_FILES:
        src = ROOT / name
        if not src.is_file():
            raise SystemExit(f"✗ 仓库根缺 {name}：离线包是二进制再分发，必须随包附法务件（F09）")
        shutil.copy2(src, pkg / name)
        log_["legal_files"].append(name)
    # ② 轮内许可文本 → licenses/<发行名>-<版本>/
    lic_root = pkg / LICENSE_DIR
    lic_root.mkdir(exist_ok=True)
    comps: list[dict] = []
    for w in sorted(wheels):
        c = collect_wheel_license(w)
        c["license_dirs"] = []
        _from_repo = False
        # v1.54.0 许可 unknown 清零：轮内确实没有许可文本的 3 个轮子（flatbuffers / onnxruntime /
        # rapidocr-onnxruntime），从仓库 third_party_licenses/<wheel-stem>/ 归档的**上游 LICENSE 原文**
        # 原样复制进 licenses/；来源写明，不猜、不编。轮内自带文本的仍以轮内字节为准。
        _ov = ROOT / "third_party_licenses" / wheel_stem(w.name)
        if _ov.is_dir() and not c.get("license_files"):
            dest = lic_root / wheel_stem(w.name)
            ov_files = sorted(x for x in _ov.iterdir() if x.is_file())
            if ov_files:
                dest.mkdir(parents=True, exist_ok=True)
                for x in ov_files:
                    (dest / x.name).write_bytes(x.read_bytes())
                c["license_files"] = [f"third_party_licenses/{wheel_stem(w.name)}/{x.name}" for x in ov_files]
                c["license_dirs"] = [f"{LICENSE_DIR}/{dest.name}"]
                c["license_source"] = "仓库归档（上游 LICENSE 原文；轮内无许可文本）"
                _from_repo = True
        if c.get("license_files") and not _from_repo:
            dest = lic_root / wheel_stem(w.name)
            try:
                with zipfile.ZipFile(w) as z:
                    for member in c["license_files"]:
                        # dist-info/licenses/ 下的保留子目录（numpy 的 48 份第三方许可），
                        # 其余（LICENSE/COPYING/NOTICE/README）平铺到组件目录根
                        rel = member.split("licenses/", 1)[-1] if "licenses/" in member \
                            else member.split("/")[-1]
                        target = dest / rel
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if target.exists():                      # 多份许可同名（LICENSE 与 LICENSE.txt）
                            target = dest / (member.split("/")[-1])   # 用原文件名区分
                        target.write_bytes(z.read(member))          # 原样字节
                c["license_dirs"] = [f"{LICENSE_DIR}/{dest.name}"]
            except (OSError, zipfile.BadZipFile, KeyError) as e:
                c["license_dirs"] = []
                log_["warnings"].append(f"{w.name}：复制许可文本失败（{e}）")
        if not c["known"]:
            log_["unknown"].append(c.get("name") or w.name)
            log_["warnings"].append(
                f"{w.name}：许可 unknown（来源 {c.get('license_source') or c.get('error')}）")
        elif not c.get("license_files"):
            log_["warnings"].append(
                f"{w.name}：声明 {c['license']}（{c['license_source']}）但轮内无许可文本")
        comps.append(c)
    # ③ 非轮子组件 + 渲染 NOTICE
    vendor = collect_vendor_licenses(pkg)
    for v in vendor:
        if v.get("license") == "unknown":
            log_["warnings"].append(f"{v['name']}：许可 unknown（{v['license_source']}）")
    text, _ = render_third_party_notices(comps, version_tag=version_tag,
                                         main_version=version(), vendor=vendor)
    (pkg / THIRD_PARTY_NOTICES).write_text(text, encoding="utf-8")
    log_["components"] = len(comps)
    log_["license_dirs"] = len([d for d in lic_root.iterdir() if d.is_dir()]) if lic_root.is_dir() else 0
    if log_["unknown"]:
        log(f"⚠ 许可面 WARN：{len(log_['unknown'])} 个组件许可 unknown → 见 {THIRD_PARTY_NOTICES} §4")
    for w in log_["warnings"]:
        log(f"⚠ 许可面 WARN：{w}")
    log(f"许可面：LICENSE / NOTICE / {THIRD_PARTY_NOTICES}（{len(comps)} 个轮子 + "
        f"{len(vendor)} 个非轮子组件，licenses/ 下 {log_['license_dirs']} 组文本）")
    return log_


# ---------------------------------------------------------------------------
# 2) 种子语料（v1.52.0：默认 = demo/ 里 3 篇代表论文 + 127 页全量译文；
#    仅当 demo 数据缺失时才退回合成 PDF，保证构建器在部分检出上仍能工作）
# ---------------------------------------------------------------------------
#
# 设计（用户口径，v1.52.0 第 P2 项）：
#   · 离线包内置 **demo 数据集**：3 篇代表论文（Attention / Qwen / DeepSeek-V3）的 PDF 原文、
#     meta/note/ref，以及真库里已有的 125 页逐页中文译文（15/59/53）；
#   · demo 数据是**受控发布数据**：从主仓 `opensource/offline/demo/` 复制，构建时逐页校验
#     sha256 / 页数 / `complete=true`，任一不符 → 构建失败（**不补造**）。构建过程不联网、
#     不调用模型、不生成任何新内容；
#   · 种子库 `library/zjnote.json` 带 `demo: true`，providers 只含 `deepseek-official` 且
#     **不含任何密钥/密钥引用**（用户自己填 Key 后才能用 AI 功能）；不得出现南湖来源；
#   · `SEEDS`（合成 PDF）只作 fallback：demo 目录缺失（例如只检出部分文件）时才用，并在
#     构建日志里显式 WARN —— 正式发布包必须走 demo 分支。
DEMO_DIR = OFF_DIR / "demo"
DEMO_PAPERS = (                      # (domain, paper_id)；顺序即包内论文顺序
    ("ml.attention", "1706.03762"),
    ("ml.agent", "2309.16609"),
    ("machine_learning", "2412.19437"),
)
DEMO_PAPER_FILES = ("paper.pdf", "meta.json", "note.md", "ref.bib")
DEMO_TRANSLATION_MANIFEST = "translation-manifest.json"
# v1.52.0：demo 阅读器完整能力 sidecar（术语表/图内文字/页面渲染缓存）
DEMO_SIDECAR_DIRS = ("glossary", "figures", "render")
DEMO_SIDECAR_MANIFEST = "sidecar-manifest.json"
DEMO_GLOSSARY_FILES = (
    "ml.attention__1706.03762.json",
    "ml.agent__2309.16609.json",
    "machine_learning__2412.19437.json",
)
DEMO_FIGURE_TEXT_PAGES = (              # 有真实图内文字译文的图卡页（v1.52.0 实跑产物）
    "ml.attention__1706.03762:p3,p4,p13,p14,p15",
    "ml.agent__2309.16609:p3,p5,p6,p13,p59",
    "machine_learning__2412.19437:p1,p10,p13,p16",
)
DEMO_RENDER_DIRS = (
    "ml.attention__1706.03762",
    "ml.agent__2309.16609",
    "machine_learning__2412.19437",
)
# v1.53.9：种子分类（离线 demo 库的可综述演示分类；读侧由 `zjnote/ingest/seed_collections.py`
# 在 collections 为空时导入，形成 `col--demo` 切片，3 篇 demo 论文即可写综述）。
DEMO_SEED_COLLECTIONS = "seed-collections.json"
SEED_COLLECTIONS_SCHEMA = "zjnote-seed-collections/1"
SEED_COLLECTIONS_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def seed_collections_obj_problems(obj: object, *, known_doc_ids: set[str] | None = None,
                                  rel: str = f"library/{DEMO_SEED_COLLECTIONS}") -> list[str]:
    """校验种子分类 manifest（与 `zjnote/ingest/seed_collections.py` 同判据的独立实现）。

    构建器要能脱离 `zjnote` 包独立运行，所以这里不 import 产品代码；两边判据保持一致，
    单测 `tests/test_v1539_offline_full_chain.py` 交叉校验。
    """
    probs: list[str] = []
    if not isinstance(obj, dict):
        return [f"{rel}: 顶层必须是 JSON 对象"]
    if str(obj.get("schema") or "") != SEED_COLLECTIONS_SCHEMA:
        probs.append(f"{rel}: schema 应为 {SEED_COLLECTIONS_SCHEMA!r}，实际 {obj.get('schema')!r}")
    cols = obj.get("collections")
    if not isinstance(cols, list) or not cols:
        probs.append(f"{rel}: collections 必须是非空数组")
        return probs
    seen_slugs: set[str] = set()
    for i, c in enumerate(cols):
        if not isinstance(c, dict):
            probs.append(f"{rel}: collections[{i}] 不是对象")
            continue
        slug = str(c.get("slug") or "")
        if not SEED_COLLECTIONS_SLUG_RE.match(slug):
            probs.append(f"{rel}: collections[{i}].slug 非法：{slug!r}")
        if slug in seen_slugs:
            probs.append(f"{rel}: slug 重复：{slug}")
        seen_slugs.add(slug)
        if not str(c.get("name") or "").strip():
            probs.append(f"{rel}: collections[{i}].name 不能为空")
        for k in ("note", "prompt"):
            if c.get(k) is not None and not isinstance(c.get(k), str):
                probs.append(f"{rel}: collections[{i}].{k} 必须是字符串")
        dids = c.get("doc_ids")
        if not isinstance(dids, list) or not dids:
            probs.append(f"{rel}: collections[{i}].doc_ids 必须是非空数组")
            continue
        if len(set(map(str, dids))) != len(dids):
            probs.append(f"{rel}: collections[{i}].doc_ids 有重复")
        for d in dids:
            if not isinstance(d, str) or "/" not in d:
                probs.append(f"{rel}: collections[{i}].doc_ids 含非法 doc_id：{d!r}")
                continue
            if known_doc_ids is not None and d not in known_doc_ids:
                probs.append(f"{rel}: {slug} 的论文不在库内：{d}")
    return probs


def seed_collections_problems(seed_path: Path, *, known_doc_ids: set[str] | None = None,
                              rel: str = f"library/{DEMO_SEED_COLLECTIONS}") -> list[str]:
    """读取并校验种子分类文件；文件不存在/不可读/不合法 → 问题清单。"""
    p = Path(seed_path)
    if not p.is_file():
        return [f"缺 {rel}（离线 demo 库没有可综述的种子分类）"]
    try:
        obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as e:
        return [f"{rel}: JSON 解析失败（{type(e).__name__}: {e}）"]
    return seed_collections_obj_problems(obj, known_doc_ids=known_doc_ids, rel=rel)


def _pkg_doc_ids(pkg: Path) -> set[str]:
    """包内 `library/papers/<domain>/<paper_id>/` 的 doc_id 集合（verify 用）。"""
    root = pkg / "library" / "papers"
    out: set[str] = set()
    if root.is_dir():
        for p in root.glob("*/*"):
            if p.is_dir():
                out.add(f"{p.parent.name}/{p.name}")
    return out


def demo_dataset_problems(demo_dir: Path | None = None) -> list[str]:
    """demo 数据集是否齐全（缺文件才退回合成种子；**存在但不合法**由复制阶段直接失败）。"""
    d = demo_dir or DEMO_DIR
    probs: list[str] = []
    if not d.is_dir():
        return [f"demo 目录不存在：{d}"]
    for domain, pid in DEMO_PAPERS:
        pdir = d / "papers" / domain / pid
        for fn in DEMO_PAPER_FILES:
            if not (pdir / fn).is_file():
                probs.append(f"缺 demo 论文文件：papers/{domain}/{pid}/{fn}")
        tdir = d / "data" / "translations" / f"{domain}__{pid}"
        if not tdir.is_dir():
            probs.append(f"缺 demo 译文目录：data/translations/{domain}__{pid}")
    if not (d / DEMO_TRANSLATION_MANIFEST).is_file():
        probs.append(f"缺 {DEMO_TRANSLATION_MANIFEST}")
    # v1.52.0：阅读器完整能力随包（术语表/图内文字/渲染缓存）
    for name in DEMO_GLOSSARY_FILES:
        if not (d / "data" / "glossary" / name).is_file():
            probs.append(f"缺 demo 术语表：data/glossary/{name}")
    for safe in DEMO_RENDER_DIRS:
        fdir = d / "data" / "figures" / safe
        if not fdir.is_dir() or not list(fdir.glob("p*.zh.json")):
            probs.append(f"缺 demo 图内文字 sidecar：data/figures/{safe}/p*.zh.json")
        rdir = d / "data" / "render" / safe
        if not rdir.is_dir() or not list(rdir.glob("*.png")):
            probs.append(f"缺 demo 渲染缓存：data/render/{safe}/*.png")
    if not (d / DEMO_SIDECAR_MANIFEST).is_file():
        probs.append(f"缺 {DEMO_SIDECAR_MANIFEST}")
    # v1.53.9：种子分类（col--demo 的来源）必须随 demo 数据一起提供
    if not (d / DEMO_SEED_COLLECTIONS).is_file():
        probs.append(f"缺 {DEMO_SEED_COLLECTIONS}（离线 demo 库没有可综述的种子分类）")
    return probs


def demo_translation_manifest(demo_dir: Path | None = None) -> dict:
    """读取并校验 `translation-manifest.json`（页数/逐页 sha256/complete 的唯一事实源）。"""
    d = demo_dir or DEMO_DIR
    p = d / DEMO_TRANSLATION_MANIFEST
    try:
        man = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise SystemExit(f"✗ demo 译文清单不可读（{p}）：{e}") from e
    if not isinstance(man, dict) or not isinstance(man.get("papers"), list) or not man["papers"]:
        raise SystemExit(f"✗ {p}：缺 papers 清单（demo 数据格式不对）")
    return man


# 合成种子（**仅 fallback**）：自造 PDF、无第三方版权。默认构建不会用到。
SEEDS = [
    {
        "doc_id": "ml.serving/demo-paged-attention",
        "title": "PagedAttention: Efficient KV Cache Management for LLM Serving",
        "authors": ["Wei Zhang", "Ana Silva", "Kenji Mori"],
        "year": "2024", "venue": "Proceedings of the ACM Symposium on Cloud Computing",
        "doi": "10.1145/3620001.3620042", "arxiv": "2401.10001",
        "bibkey": "zhang2024pagedattention", "status": "read",
        "pages": [[
            "PagedAttention: Efficient KV Cache Management for LLM Serving",
            "Wei Zhang, Ana Silva, Kenji Mori",
            "Abstract",
            "We present a serving system that manages the KV cache in non-contiguous blocks,",
            "reducing memory fragmentation while keeping throughput high for long contexts.",
            "1 Introduction",
            "Large language model serving is limited by KV cache memory. Existing systems",
            "store the cache contiguously and waste a large fraction of the budget.",
            "2 Method",
            "A block table maps logical blocks to physical slots, so sequences can share",
            "prefix blocks and reclaim memory as soon as generation finishes.",
            "Table 1: Throughput comparison (tokens per second).",
            "ours 2200 baseline 1200",
            "Figure 1: Paged KV cache layout used by the runtime.",
            "Blocks are indexed by a block table mapping logical to physical slots.",
        ]],
        "note": "## 一句话\n用分页块管理 KV cache，把显存碎片压到最低。\n\n## 方法\n块表把逻辑块映射到物理槽位，前缀可共享。\n",
    },
    {
        "doc_id": "optics.cpo/demo-co-packaged-optics",
        "title": "Co-Packaged Optics for 1.6T Optical Interconnects",
        "authors": ["Lin Chen", "Marco Rossi"],
        "year": "2025", "venue": "Journal of Lightwave Technology",
        "doi": "10.1109/JLT.2025.3300123", "arxiv": "2501.01234",
        "bibkey": "chen2025copackaged", "status": "skim",
        "pages": [[
            "Co-Packaged Optics for 1.6T Optical Interconnects",
            "Lin Chen, Marco Rossi",
            "Abstract",
            "Co-packaged optics moves the optical engine next to the switch ASIC,",
            "cutting electrical trace loss for 1.6T per-port interconnects.",
            "1 Introduction",
            "Pluggable optics hit a power and density wall beyond 800G per port.",
            "2 Architecture",
            "The photonic interposer carries eight silicon photonic lanes per port,",
            "with an external laser source and a detachable fiber array unit.",
            "Figure 2: CPO package cross-section.",
            "The optical engine sits within 2 mm of the ASIC die.",
        ]],
        "note": "## 一句话\nCPO 把光引擎搬到 ASIC 旁边，1.6T 每口的电损耗显著下降。\n",
    },
    {
        "doc_id": "net.collective/demo-collective-comm",
        "title": "Scheduling Collective Communication for Mixture-of-Experts Training",
        "authors": ["Priya Nair"],
        "year": "2023", "venue": "IEEE INFOCOM",
        "doi": "10.1109/INFOCOM.2023.1020001", "arxiv": "2305.07777",
        "bibkey": "nair2023collective", "status": "read",
        "pages": [[
            "Scheduling Collective Communication for Mixture-of-Experts Training",
            "Priya Nair",
            "Abstract",
            "MoE training spends most of its interconnect time on all-to-all exchanges",
            "whose volume depends on routing entropy, not on batch size alone.",
            "1 Introduction",
            "Expert parallelism turns every layer into an all-to-all problem.",
            "3 Scheduler",
            "We co-schedule all-to-all with compute by splitting exchanges into chunks",
            "and overlapping them with the expert FFN compute of the previous layer.",
        ]],
        "note": "## 一句话\n把 all-to-all 切块与专家 FFN 计算重叠，MoE 训练不再被交换卡住。\n",
    },
]


def _mini_pdf(path: Path, lines: list[str]) -> None:
    """极简 PDF（Helvetica 10pt，逐行下排）。种子语料必须自造：不引第三方版权。"""
    ops = ["BT", "/F1 10 Tf"]
    y = 760.0
    for i, ln in enumerate(lines):
        if i:
            y -= 14.0
        ops.append(f"1 0 0 1 72 {y:.1f} Tm")
        esc = ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        ops.append(f"({esc}) Tj")
    ops.append("ET")
    body = "\n".join(ops).encode("latin-1")
    objs: list[bytes] = []

    def add(b: bytes) -> int:
        objs.append(b)
        return len(objs)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"PLACEHOLDER")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    c = add(b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream")
    p = add(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
             "/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % c).encode())
    objs[1] = ("<< /Type /Pages /Kids [%d 0 R] /Count 1 >>" % p).encode()
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for i, b in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + b + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets[1:]:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))


def demo_seed_config() -> dict:
    """demo 种子配置：`demo: true` + 只含 DeepSeek 官方来源，**无任何密钥/密钥引用**。

    为什么不放 `api_key_ref`：随包配置是公开物；`api_key_ref` 是"密钥引用"（env:/secret:），
    哪怕只是引用也等于把密钥来源写死。用户首次打开后在设置页填 Key → 产品自己写 secrets.json。
    `routes` 留空：默认路由由产品内置（同样指向本来源），种子文件不重复声明。
    """
    return {
        "version": 1,
        "demo": True,
        "note": "离线 demo 种子配置：内置模型来源只有 DeepSeek 官方；AI 功能需在设置页填入你自己的 API Key",
        "providers": {
            DEMO_SEED_PROVIDER: {
                "label": "DeepSeek 官方",
                "base_url": "https://api.deepseek.com",
                "models": ["deepseek-flash", "deepseek-v4-pro"],
                "enabled": True,
            }
        },
        "routes": {},
        # v1.52.0：demo 阅读器显式开满术语表/图内文字（数据已随包；无 Key 也可读）
        "translate": {
            "doc_terms": True,
            "doc_terms_wait": True,
            "figure_enabled": True,
        },
    }


def _write_seed_config(lib: Path, cfg: dict) -> None:
    text = json.dumps(cfg, ensure_ascii=False, indent=1)
    problems = seed_config_problems("library/zjnote.json", cfg)
    if problems:
        raise SystemExit("✗ 种子配置自检失败（构建器与 verify 用同一组判据）：\n"
                         + "\n".join(f"   - {p}" for p in problems))
    (lib / "zjnote.json").write_text(text, encoding="utf-8")


SEED_README_DEMO = """这是随包附带的 demo 库（v1.52.0）：3 篇代表性论文 + 全量逐页中文译文 +
文档术语表 + 图内文字译文 + 页面渲染缓存。

· 论文：Attention Is All You Need（arXiv 1706.03762，译文 15 页，术语 38 条）
        Qwen Technical Report（arXiv 2309.16609，译文 59 页，术语 37 条）
        DeepSeek-V3 Technical Report（arXiv 2412.19437，译文 53 页，术语 39 条）
  PDF 原文、meta.json、note.md、ref.bib、逐页译文、术语表、图内文字（14 页真实图卡；1 页无文字）
  与渲染缓存都在本库里，解压即可阅读/检索/对照翻译/看术语/看图内文字。
· 综述演示：内置种子分类「演示综述 · 3 篇」（切片 `col--demo`，`seed-collections.json`），
  打开「综述」页即可看到；配好 Key 后可走「生成大纲 → 按大纲成文 → 版本/对比 → 候选/提案」全链路。
· 模型来源：只内置 DeepSeek 官方（需你自己在「设置」里填 API Key；不填也能检索/阅读/看已有译文/术语/图内文字）。
· 来源、作者与许可归属见 PAPERS-NOTICE.md；逐页译文与 sidecar 的 sha256 见 translation-manifest.json /
  sidecar-manifest.json。
· 想换成自己的库：把 papers/ 换掉，或设 ZJNOTE_HOME 指向别处；data/ 是派生数据（可重建）。
"""

SEED_README_SYNTHETIC = """这是随包附带的示例库（3 篇合成论文，无第三方版权；demo 数据缺失时的 fallback）。

可以直接读、检索、做综述；要换成自己的库，把 papers/ 换掉，或设 ZJNOTE_HOME 指向别处。
"""


def _copy_demo_seeds(lib: Path, demo_dir: Path, manifest: dict) -> dict:
    """把 demo/ 的 3 篇论文 + 全量译文复制进包内 `library/`，并逐页校验。

    校验口径（用户口径）：sha256 / 页数 / `complete=true` 三者必须与
    `translation-manifest.json` 一致；任何一项不符 → **构建失败**（缺页不补造）。
    """
    pages_total = 0
    copied: list[dict] = []
    for entry in manifest["papers"]:
        doc_id = str((entry or {}).get("doc_id") or "")
        domain, _, pid = doc_id.partition("/")
        if not domain or not pid:
            raise SystemExit(f"✗ demo 译文清单里 doc_id 非法：{doc_id!r}")
        spdir = demo_dir / "papers" / domain / pid
        dpdir = lib / "papers" / domain / pid
        dpdir.mkdir(parents=True, exist_ok=True)
        for fn in DEMO_PAPER_FILES:
            src = spdir / fn
            if not src.is_file():
                raise SystemExit(f"✗ demo 数据缺论文文件：{src}")
            shutil.copy2(src, dpdir / fn)
        files = entry.get("files") or []
        if not files:
            raise SystemExit(f"✗ demo 译文清单里 {doc_id} 没有逐页 files")
        expect_pages = entry.get("pages")
        if isinstance(expect_pages, int) and expect_pages != len(files):
            raise SystemExit(f"✗ demo 译文清单里 {doc_id}: pages={expect_pages} 与 files={len(files)} 不一致")
        stdir = demo_dir / "data" / "translations" / f"{domain}__{pid}"
        dtdir = lib / "data" / "translations" / f"{domain}__{pid}"
        dtdir.mkdir(parents=True, exist_ok=True)
        for f in files:
            name = str((f or {}).get("file") or "")
            page = (f or {}).get("page")
            digest = str((f or {}).get("sha256") or "")
            if not name or not isinstance(page, int) or not digest:
                raise SystemExit(f"✗ demo 译文清单里 {doc_id} 的页条目缺 file/page/sha256：{f!r}")
            src = stdir / name
            if not src.is_file():
                raise SystemExit(f"✗ demo 数据缺译文页：{src}（缺页不补造）")
            dst = dtdir / name
            shutil.copy2(src, dst)
            if sha256(dst) != digest:
                raise SystemExit(f"✗ demo 译文页 sha256 与清单不一致：{doc_id}/{name}")
            try:
                obj = json.loads(dst.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                raise SystemExit(f"✗ demo 译文页 JSON 损坏：{doc_id}/{name}：{e}") from e
            if obj.get("complete") is not True:
                raise SystemExit(f"✗ demo 译文页 complete!=true：{doc_id}/{name}（不补造，停止构建）")
            if str(obj.get("doc_id") or "") != doc_id:
                raise SystemExit(f"✗ demo 译文页 doc_id 不匹配：{doc_id}/{name} -> {obj.get('doc_id')!r}")
        actual = len([p for p in dtdir.glob("p*.json") if p.stem[1:].isdigit()])
        if isinstance(expect_pages, int) and actual != expect_pages:
            raise SystemExit(f"✗ demo 译文页数对不上：{doc_id} 包内 {actual} != 清单 {expect_pages}")
        pages_total += len(files)
        copied.append({"doc_id": doc_id, "pages": len(files)})
    # v1.52.0：术语表/图内文字/渲染缓存原样随包；逐文件 sha 按 sidecar-manifest 校验
    side_man_p = demo_dir / DEMO_SIDECAR_MANIFEST
    if not side_man_p.is_file():
        raise SystemExit(f"✗ demo 缺 {DEMO_SIDECAR_MANIFEST}（阅读器能力不完整，不构建）")
    try:
        side_man = json.loads(side_man_p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise SystemExit(f"✗ {DEMO_SIDECAR_MANIFEST} 不可读：{e}") from e
    side_files = side_man.get("files") if isinstance(side_man, dict) else None
    if not isinstance(side_files, list) or not side_files:
        raise SystemExit(f"✗ {DEMO_SIDECAR_MANIFEST} 缺 files")
    side_n = 0
    for rec in side_files:
        rel = str((rec or {}).get("path") or "")
        digest = str((rec or {}).get("sha256") or "")
        if not rel or not digest or ".." in Path(rel).parts or Path(rel).is_absolute():
            raise SystemExit(f"✗ sidecar-manifest 非法条目：{rec!r}")
        if not (rel.startswith("data/glossary/") or rel.startswith("data/figures/")
                or rel.startswith("data/render/")):
            raise SystemExit(f"✗ sidecar-manifest 路径不在允许目录：{rel}")
        src = demo_dir / rel
        if not src.is_file():
            raise SystemExit(f"✗ demo 缺 sidecar 文件：{rel}（不补造）")
        dst = lib / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        if sha256(dst) != digest:
            raise SystemExit(f"✗ demo sidecar sha256 与清单不一致：{rel}")
        side_n += 1
    # 硬校验三篇术语表与图内文字/渲染目录均已随包
    for name in DEMO_GLOSSARY_FILES:
        if not (lib / "data" / "glossary" / name).is_file():
            raise SystemExit(f"✗ demo 缺术语表：data/glossary/{name}")
    for safe in DEMO_RENDER_DIRS:
        if not list((lib / "data" / "figures" / safe).glob("p*.zh.json")):
            raise SystemExit(f"✗ demo 缺图内文字 sidecar：data/figures/{safe}")
        if not list((lib / "data" / "render" / safe).glob("*.png")):
            raise SystemExit(f"✗ demo 缺渲染缓存：data/render/{safe}")
    shutil.copy2(side_man_p, lib / DEMO_SIDECAR_MANIFEST)
    # 归属/来源声明与逐页清单随包（二进制再分发必须能追溯论文来源与许可）
    shutil.copy2(demo_dir / DEMO_TRANSLATION_MANIFEST, lib / DEMO_TRANSLATION_MANIFEST)
    notice = demo_dir / "PAPERS-NOTICE.md"
    if notice.is_file():
        shutil.copy2(notice, lib / "PAPERS-NOTICE.md")
    # v1.53.9：种子分类（col--demo）随包。逐 doc_id 校验都在 demo 论文清单里；
    # 缺文件/非法/引用不存在的论文 → 构建失败（不补造）。
    seed_src = demo_dir / DEMO_SEED_COLLECTIONS
    known = {str((e or {}).get("doc_id") or "") for e in manifest["papers"]}
    seed_probs = seed_collections_problems(seed_src, known_doc_ids=known)
    if seed_probs:
        raise SystemExit("✗ 种子分类校验失败（不补造，停止构建）：\n"
                         + "\n".join(f"   - {p}" for p in seed_probs))
    shutil.copy2(seed_src, lib / DEMO_SEED_COLLECTIONS)
    seed_obj = json.loads(seed_src.read_text(encoding="utf-8"))
    seed_slugs = [str(c.get("slug") or "") for c in seed_obj.get("collections") or []]
    return {"mode": "demo", "papers": len(copied), "translation_pages": pages_total,
            "sidecar_files": side_n, "seed_collections": seed_slugs, "detail": copied}


def _build_synthetic_seeds(lib: Path) -> dict:
    """合成种子（**fallback**，默认不触发）：自造 PDF，无第三方版权。"""
    n = 0
    for s in SEEDS:
        domain, pid = s["doc_id"].split("/", 1)
        pdir = lib / "papers" / domain / pid
        pdir.mkdir(parents=True, exist_ok=True)
        _mini_pdf(pdir / "paper.pdf", s["pages"][0])
        meta = {k: s[k] for k in ("title", "authors", "year", "venue", "doi", "arxiv", "bibkey", "status")}
        meta.update({"id": pid, "domain": domain, "type": "paper", "pdf": "paper.pdf",
                     "added": "2026-01-01", "source": "offline-seed"})
        (pdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        (pdir / "note.md").write_text(
            f"# {s['title']}\n\n**作者**：{', '.join(s['authors'])}（{s['year']}，{s['venue']}）\n\n{s['note']}",
            encoding="utf-8")
        n += 1
    # v1.53.9：合成种子同样给一个可综述分类（同一通用机制：col--<slug> 无最小篇数阈值）
    seed_obj = {
        "schema": SEED_COLLECTIONS_SCHEMA,
        "note": "合成 fallback 种子的示例分类（demo 数据缺失时的开发包）。",
        "collections": [{
            "slug": "demo",
            "name": "示例综述 · 3 篇",
            "note": "合成种子 3 篇示例论文（自造内容，无第三方版权），用于验证综述链路可跑。",
            "prompt": "请对三篇示例论文做横向比较，引用必须使用大纲给出的引用键（ckey）。",
            "doc_ids": [s["doc_id"] for s in SEEDS],
        }],
    }
    seed_probs = seed_collections_obj_problems(
        seed_obj, known_doc_ids={s["doc_id"] for s in SEEDS})
    if seed_probs:
        raise SystemExit("✗ 合成种子分类自检失败：\n" + "\n".join(f"   - {p}" for p in seed_probs))
    (lib / DEMO_SEED_COLLECTIONS).write_text(
        json.dumps(seed_obj, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"mode": "synthetic", "papers": n, "translation_pages": 0,
            "seed_collections": ["demo"], "detail": []}


def build_seeds(pkg: Path, *, demo_dir: Path | None = None, strict: bool = False) -> dict:
    """写包内种子库：默认 demo（3 篇代表论文 + 全量译文），demo 缺失时退回合成种子。

    `strict=True`（`assemble()` 默认）时 demo 缺失 → **构建直接失败**：正式发布包必须内置
    demo 数据，"安静地退回合成种子"会让发布物悄悄丢掉 demo 内容（这也是 .gitignore 漏放行
    demo/papers 时的防线）。只有显式 `--allow-synthetic-seed` 才允许 fallback。

    返回 `{"mode": "demo"|"synthetic", "papers": n, "translation_pages": m, "detail": [...]}`
    （`assemble()` 用它写构建日志；单测也直接调它验证种子配置/数据）。
    """
    lib = pkg / "library"
    for d in ("papers", "notes", "data"):
        (lib / d).mkdir(parents=True, exist_ok=True)
    src = demo_dir or DEMO_DIR
    missing = demo_dataset_problems(src)
    if missing:
        detail = "\n".join(f"   - {m}" for m in missing[:10]) + ("\n   …" if len(missing) > 10 else "")
        if strict:
            raise SystemExit(
                "✗ demo 数据不完整 → 拒绝构建（正式发布包必须内置 demo 种子）：\n"
                f"{detail}\n"
                "   修复：确认 opensource/offline/demo/ 完整（3 篇论文 + 127 页译文 + manifest），"
                "并在 .gitignore 放行 demo/papers/** 与 demo/**/*.pdf。\n"
                "   仅当确实要一个不带 demo 数据的开发包时，才加 --allow-synthetic-seed 走合成 fallback。")
        log("⚠ demo 数据不完整 → 退回合成种子（--allow-synthetic-seed；**正式发布包不应出现**）：")
        for m in missing[:8]:
            log(f"   - {m}" + (" …" if len(missing) > 8 else ""))
        result = _build_synthetic_seeds(lib)
        _write_seed_config(lib, {
            "version": 1,
            "note": "离线种子配置：模型密钥留空，AI 功能在设置页填 key 后可用",
            "providers": {}, "routes": {}})
        (lib / "README-种子库.txt").write_text(SEED_README_SYNTHETIC, encoding="utf-8")
        return result
    manifest = demo_translation_manifest(src)
    result = _copy_demo_seeds(lib, src, manifest)
    _write_seed_config(lib, demo_seed_config())
    (lib / "README-种子库.txt").write_text(SEED_README_DEMO, encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# 3) 启动脚本（GBK 编码；文件名保持中文，B&C 同样做法）
# ---------------------------------------------------------------------------

RUN_BAT = r"""@echo off
chcp 936 >nul
setlocal EnableExtensions EnableDelayedExpansion
title zjnote 本地科研知识库
set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
set "PY=%ROOT%\runtime\python.exe"
set "DEPS=%ROOT%\deps"
set "WHEELS=%ROOT%\wheels"
set "LIB=%ROOT%\library"
if not defined ZJNOTE_HOME set "ZJNOTE_HOME=%LIB%"
set "PYTHONPATH=%ROOT%;%DEPS%"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"

if not exist "%PY%" (
  echo [错误] 找不到 runtime\python.exe —— 请完整解压压缩包（不要只解一部分）。
  pause & exit /b 1
)

echo ============================================
echo  zjnote 本地科研知识库  __VERSION__
echo  库根：%ZJNOTE_HOME%
echo ============================================

rem ---------- 首次运行：把 pip 装进 deps/，再离线装依赖 ----------
if not exist "%DEPS%\fastapi" goto :bootstrap
goto :after_bootstrap
:bootstrap
echo [1/4] 首次运行，正在准备运行环境（只做一次，约 1-3 分钟）...
if not exist "%DEPS%" mkdir "%DEPS%"
"%PY%" -c "import sys; sys.exit(0)" || (echo [错误] 嵌入式 Python 无法运行 & pause & exit /b 1)
"%PY%" -m pip --version >nul 2>&1
if errorlevel 1 (
  echo       安装 pip...
  for %%w in ("%WHEELS%\pip-*.whl") do "%PY%" -c "import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "%%~w" "%DEPS%"
)
echo       安装离线依赖（不联网）...
"%PY%" -m pip install --no-index --find-links "%WHEELS%" --target "%DEPS%" --disable-pip-version-check -q -r "%ROOT%\requirements-offline.txt"
if errorlevel 1 (
  echo [错误] 依赖安装失败。请把窗口里的报错截图给维护者。
  pause & exit /b 1
)
echo       建索引（让种子论文可检索）...
"%PY%" -m zjnote index build >nul 2>&1
:after_bootstrap

rem ---------- 选端口 ----------
rem ---------- 若已有实例在跑，直接开浏览器 ----------
for /f "delims=" %%p in ('""%PY%" "%ROOT%\scripts\pick_port.py" __PORT__"') do set "PORT=%%p"
if "%PORT%"=="" set "PORT=__PORT__"
if exist "%ROOT%\data\port.txt" (
  set /p OLD=<"%ROOT%\data\port.txt"
  "%PY%" "%ROOT%\scripts\wait_ready.py" !OLD! 2 >nul
  if not errorlevel 1 (
    echo [2/4] 检测到已在运行（端口 !OLD!），直接打开页面。
    start "" "http://127.0.0.1:!OLD!/"
    goto :eof
  )
)

echo [2/4] 启动服务（端口 %PORT%，隐藏窗口）...
if not exist "%ROOT%\data" mkdir "%ROOT%\data"
>"%ROOT%\data\port.txt" echo %PORT%
wscript //nologo "%ROOT%\scripts\serve-hidden.vbs" "%PY%" "%ROOT%" "%DEPS%" "%ZJNOTE_HOME%" "%PORT%"

echo [3/4] 等待服务就绪（最多 90 秒）...
"%PY%" "%ROOT%\scripts\wait_ready.py" %PORT% 90
if errorlevel 1 (
  echo [错误] 服务没有起来。请运行 scripts\win-verify.bat 生成诊断文件 data\diag-offline-*.txt
  pause & exit /b 1
)

echo [4/4] 打开页面：http://127.0.0.1:%PORT%/
start "" "http://127.0.0.1:%PORT%/"
echo.
echo 已就绪。关闭本窗口不会停止服务；要停止请双击 停止系统.bat。
ping -n 4 127.0.0.1 >nul 2>&1
endlocal
exit /b 0
"""

STOP_BAT = r"""@echo off
chcp 936 >nul
setlocal EnableExtensions
set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
set "PORT=__PORT__"
if exist "%ROOT%\data\port.txt" set /p PORT=<"%ROOT%\data\port.txt"
echo 正在停止 zjnote（端口 %PORT%）...
set "KILLED="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /R /C:"LISTENING" ^| findstr /C:":%PORT% "') do (
  taskkill /F /PID %%a >nul 2>&1 && set "KILLED=1"
)
if defined KILLED (
  echo 已停止。
) else (
  echo 没有找到监听 %PORT% 的进程（可能已经停了）。
)
if exist "%ROOT%\data\port.txt" del "%ROOT%\data\port.txt" >nul 2>&1
ping -n 3 127.0.0.1 >nul 2>&1
endlocal
exit /b 0
"""

PICK_PORT = '''"""选一个空闲端口：优先推荐值，占用则让系统分配。"""
import socket
import sys

want = int(sys.argv[1]) if len(sys.argv) > 1 else 8790
for cand in (want, 0):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", cand))
        print(s.getsockname()[1])
        s.close()
        break
    except OSError:
        s.close()
else:
    print(want)
'''

WAIT_READY = '''"""等 /api/v1/health 通（同时给出可读诊断），成功打印 READY。"""
import json
import sys
import time
import urllib.error
import urllib.request

port = sys.argv[1] if len(sys.argv) > 1 else "8790"
timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 90.0
url = f"http://127.0.0.1:{port}/api/v1/health"
t0 = time.time()
last = ""
while time.time() - t0 < timeout:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            body = json.loads(r.read().decode("utf-8"))
        if r.status == 200:
            counts = body.get("counts") or {}
            docs = counts.get("documents", counts.get("docs", ""))
            print(f"READY version={body.get('version')}" + (f" docs={docs}" if docs != "" else ""))
            sys.exit(0)
    except Exception as e:
        last = f"{type(e).__name__}: {e}"
    time.sleep(1.0)
print(f"TIMEOUT 等待 {timeout:.0f}s 仍未就绪：{last}")
sys.exit(1)
'''

SERVE_VBS = r'''Set sh = CreateObject("WScript.Shell")
py = WScript.Arguments(0)
root = WScript.Arguments(1)
deps = WScript.Arguments(2)
home_ = WScript.Arguments(3)
port = WScript.Arguments(4)
sh.Environment("PROCESS")("PYTHONPATH") = root & ";" & deps
sh.Environment("PROCESS")("ZJNOTE_HOME") = home_
sh.Environment("PROCESS")("PYTHONIOENCODING") = "utf-8"
sh.Environment("PROCESS")("PYTHONDONTWRITEBYTECODE") = "1"
sh.CurrentDirectory = root
sh.Run """" & py & """" & " -m zjnote serve --port " & port, 0, False
'''

WIN_VERIFY_PS1 = r"""# zjnote 离线包全链路自检（只读 + 临时目录，不动你的库）
# 用法：右键「使用 PowerShell 运行」，或  powershell -ExecutionPolicy Bypass -File scripts\win-verify.ps1
# 发布/真机全链路：powershell -ExecutionPolicy Bypass -File scripts\win-verify.ps1 -WithLlm
#   （-WithLlm 会跑 probe-full.py --with-llm --strict + offline_full_chain.py 全链路；默认无 Key 自检不变）
param([switch]$WithLlm)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$py = Join-Path $root "runtime\python.exe"
$deps = Join-Path $root "deps"
$lib = Join-Path $root "library"
$diag = Join-Path $root ("data\diag-offline-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".txt")
New-Item -ItemType Directory -Force -Path (Join-Path $root "data") | Out-Null
$env:PYTHONPATH = "$root;$deps"
# v1.54.0：自检不得污染包（不写 __pycache__；在临时副本 library 上做 index/版面检查）
$env:PYTHONDONTWRITEBYTECODE = "1"
$libSrc = Join-Path $root "library"
$lib = Join-Path $env:TEMP ("zjnote-win-verify-" + (Get-Date -Format "yyyyMMdd-HHmmss") + "\library")
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $lib) | Out-Null
if (Test-Path $libSrc) { Copy-Item -Recurse -Force $libSrc $lib }
$env:ZJNOTE_HOME = $lib
$env:PYTHONIOENCODING = "utf-8"
$fail = 0
function Say($ok, $name, $detail) {
  $tag = if ($ok) { "PASS" } else { "FAIL" }
  if (-not $ok) { $script:fail++ }
  $line = "[$tag] $name : $detail"
  Write-Host $line
  Add-Content -Path $diag -Value $line -Encoding UTF8
}
Say (Test-Path $py) "runtime/python.exe" $py
Say (Test-Path (Join-Path $root "zjnote")) "app/zjnote" (Join-Path $root "zjnote")
Say (Test-Path (Join-Path $root "web")) "app/web" (Join-Path $root "web")
$ver = & $py -c "import sys;print(sys.version)" 2>&1
Say ($LASTEXITCODE -eq 0) "python 可运行" ($ver -join " ")
$mods = "fastapi","uvicorn","pdfplumber","pypdfium2","pypdf","numpy","PIL","cv2","yaml","requests","onnxruntime","rapidocr_onnxruntime"
foreach ($m in $mods) {
  $o = & $py -c "import $m;print('ok')" 2>&1
  Say (($o -join "") -match "ok") "import $m" (($o -join " ") -replace "`r?`n", " ")
}
$z = & $py -m zjnote version 2>&1
Say ($LASTEXITCODE -eq 0) "zjnote version" (($z -join " ") -replace "`r?`n", " ")
$idx = & $py -m zjnote index build 2>&1
Say ($LASTEXITCODE -eq 0) "index build" (($idx | Select-Object -Last 2) -join " ")
$s = & $py -m zjnote index stats 2>&1
Say ($LASTEXITCODE -eq 0) "index stats" (($s -join " ") -replace "`r?`n", " ")
# 种子数据（v1.52.0：demo = 3 篇代表论文 + 全量译文）。论文 doc_id 动态发现，
# 这样 demo 包与「demo 缺失时的合成 fallback 包」都能自检（不再写死 ml.serving/...）。
$seedPdf = Get-ChildItem (Join-Path $lib "papers") -Recurse -Filter "paper.pdf" -ErrorAction SilentlyContinue | Select-Object -First 1
$seedPath = if ($seedPdf) { $seedPdf.FullName } else { "缺 library\papers\<domain>\<paper_id>\paper.pdf" }
Say ($null -ne $seedPdf) "种子 PDF" $seedPath
if ($null -ne $seedPdf) {
  $papersRoot = (Join-Path $lib "papers")
  $rel = $seedPdf.FullName.Substring($papersRoot.Length).TrimStart('\')
  $parts = $rel.Split('\')
  if ($parts.Length -ge 3) {
    $docId = "$($parts[0])/$($parts[1])"
    $read = & $py -m zjnote reading layout --doc $docId --page 1 2>&1
    Say ($LASTEXITCODE -eq 0) "版面解析" (($read | Select-Object -Last 1) -join " ")
  } else {
    Say $false "版面解析" "种子论文目录结构不对：$rel"
  }
}
$trFiles = @(Get-ChildItem (Join-Path $lib "data\translations") -Recurse -Filter "p*.json" -ErrorAction SilentlyContinue)
Say ($trFiles.Count -ge 3) "种子译文" ("$($trFiles.Count) 页译文 sidecar（v1.52.0 demo 应为 127）")
$ocr = & $py -c "from rapidocr_onnxruntime import RapidOCR;print('ocr-ok')" 2>&1
Say (($ocr -join "") -match "ocr-ok") "内置 OCR" (($ocr -join " ") -replace "`r?`n", " ")
# 全功能复现探针（R48-P5）：逐项 PASS/FAIL/SKIP，机读报告落 data\diag-offline-*.json。
# 这里不带 --strict：有 Key 段要花钱/联网，用户自检默认不跑；发布验收请单独跑 --with-llm --strict。
$probe = Join-Path $root "scripts\probe-full.py"
if (Test-Path $probe) {
  $probeArgs = @("-X", "utf8", $probe)
  if ($WithLlm) { $probeArgs += @("--with-llm", "--strict") }
  & $py @probeArgs
  $probe_rc = $LASTEXITCODE
  $probeLabel = if ($WithLlm) { "全功能探针 probe-full.py --with-llm --strict" } else { "全功能探针 probe-full.py" }
  Say ($probe_rc -eq 0) $probeLabel ("rc=" + $probe_rc + "，报告 data\diag-offline-*.json")
} else {
  Say $false "全功能探针 probe-full.py" "缺 scripts\probe-full.py（包不完整）"
}
# 全链路门禁（v1.53.9）：-WithLlm 时跑 offline_full_chain.py（L0 包完整性 + L1 无 Key 全视图
# + L2 真 LLM 综述全链路 + L3 故障注入 + L4 浏览器 + L5 包未被污染 + L6 证据）。默认不跑。
if ($WithLlm) {
  $full = Join-Path $root "scripts\offline_full_chain.py"
  if (Test-Path $full) {
    $fcOut = Join-Path $root ("data\diag-offline-fullchain-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    & $py -X utf8 $full --root $root --with-llm --strict --thinking high --json-out (Join-Path $fcOut "report.json") --md-out (Join-Path $fcOut "report.md")
    $fc_rc = $LASTEXITCODE
    Say ($fc_rc -eq 0) "全链路门禁 offline_full_chain.py" ("rc=" + $fc_rc + "，报告 " + $fcOut + "\report.json")
  } else {
    Say $false "全链路门禁 offline_full_chain.py" "缺 scripts\offline_full_chain.py（包不完整）"
  }
}
Write-Host ""
Write-Host ("自检完成：失败 " + $fail + " 项。诊断文件：" + $diag)
Write-Host "（把该文件发给维护者即可定位问题）"
if ($fail -gt 0) { exit 1 } else { exit 0 }
"""

WIN_VERIFY_BAT = r"""@echo off
chcp 936 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0win-verify.ps1"
pause
"""

# v1.53.9：发布/真机全链路入口（-WithLlm：probe-full --with-llm --strict + offline_full_chain）
WIN_FULL_CHAIN_BAT = r"""@echo off
chcp 936 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0win-verify.ps1" -WithLlm
pause
"""

README_TXT = """zjnote 本地科研知识库 · Windows 离线包 v__VERSION__
=========================================================

【这是什么】
  一个完全离线的本地科研知识库：论文入库、深度阅读（版面/图卡/对照翻译）、
  全文检索、带引用问答、文献综述、每日推荐、笔记。所有数据只存在你自己的磁盘上。

【怎么用】（三步）
  1) 把整个压缩包解压到一个**不含空格也可以、但路径别太深**的目录，
     例如 D:\\zjnote  （解压后应能直接看到 run.bat）
  2) 双击 run.bat
     · 首次运行会自动准备环境（1-3 分钟，只做一次，全程不联网）
     · 之后就绪大约需要几秒
  3) 浏览器会自动打开 http://127.0.0.1:__PORT__/
     停止服务：双击 停止系统.bat

【第一次进来先做什么】
  · 左侧能看到 3 篇代表性论文（Attention / Qwen / DeepSeek-V3，含 PDF 原文与
    中文全量逐页译文）：点开就能读、检索、对照翻译
  · 想用自己的文献：把 PDF 拖进「导入」，或放进 library\\papers\\<方向>\\<paper_id>\\paper.pdf
  · AI 功能（摘要/新翻译/问答/综述）需要在「设置」里填一个模型 API Key；
    内置模型来源只有 DeepSeek 官方（https://platform.deepseek.com 申请），Key 由你自己填；
    填之前，检索、阅读、版面、已有译文、笔记、导出功能都能正常用

【数据和备份】
  · 库根默认是包内 library\\（便携）。想换位置：设环境变量 ZJNOTE_HOME 指向别处
  · 备份 = 复制整个 library\\；删库重建不会丢用户笔记（笔记同时落 .md 文件）
  · library\\ 内置 demo 论文的来源、作者与许可见 library\\PAPERS-NOTICE.md；
    逐页译文的页数/sha256 见 library\\translation-manifest.json

【出问题了怎么办】
  1) 双击 scripts\\win-verify.bat 做一次全链路自检，会生成 data\\diag-offline-*.txt
  2) 常见原因：
     · 杀毒软件拦截 runtime\\python.exe → 加白名单
     · 端口被占用 → run.bat 会自动换端口，看窗口里打印的地址
     · 解压不完整 → 重新解压（必须有 runtime\\、wheels\\、zjnote\\、web\\）
  3) 把诊断文件和窗口截图一起反馈

【内容清单】
  runtime\\  嵌入式 Python（无需安装 Python）
  wheels\\   离线依赖轮子（Windows x64 / CPython 3.12）
  zjnote\\   应用代码（与主仓同源）      web\\  前端资源
  library\\  便携库根 + demo 论文（3 篇代表论文 + 全量中文译文）
  scripts\\  启动辅助与自检脚本
  deps\\     首次运行时由 run.bat 生成（可随时删掉重建）
"""


DOCS_FOR_PACKAGE = [
    "docs/README.md",
    "docs/user/quickstart.md",
    "docs/user/offline-install.md",
    "docs/user/reader.md",
    "docs/user/survey.md",
    "docs/user/demo-tour.md",
    "docs/user/classification.md",
    "docs/user/classification-evaluation.md",
    "docs/user/features.md",
    "docs/user/faq.md",
    "docs/user/troubleshooting.md",
    "docs/user/architecture.html",
    "docs/user/manual.html",
    "docs/facts.json",
    "docs/releases/v1.54.0.md",
    "docs/internal/v1.54.0/2026-12-18-v1.54.0-严格验收报告.md",
    "docs/internal/v1.54.0/2026-12-18-v1.54.0-A-B逐轴裁决与视觉抽样.md",
    "docs/internal/v1.54.0/2026-12-18-v1.54.0-用户手动验收清单.md",
]


def build_docs(pkg: Path) -> None:
    """随包用户文档：README 中链接的 docs/ 必须真实存在（离线可读、可验收、可溯源）。"""
    dst = pkg / "docs"
    dst.mkdir(parents=True, exist_ok=True)
    missing = []
    for rel in DOCS_FOR_PACKAGE:
        src = ROOT / rel
        if not src.is_file():
            missing.append(rel); continue
        out = dst / Path(rel).name
        shutil.copy2(src, out)
    if missing:
        raise SystemExit(f"[offline] 随包文档缺失：{missing}")
    # v1.54.0：README 引用的 docs/assets（demo 截图/GIF/OG）必须随包，否则离线打开 README 图全裂；
    # GitHub 元文件（CONTRIBUTING/COC/SUPPORT/SECURITY/CITATION）也随包，用户文档里的链接离线可用。
    _assets = ROOT / "docs" / "assets"
    if _assets.is_dir():
        shutil.copytree(_assets, dst / "assets", dirs_exist_ok=True)
    for _name in ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "SUPPORT.md", "SECURITY.md", "CITATION.cff"):
        _src = ROOT / _name
        if _src.is_file():
            shutil.copy2(_src, pkg / _name)
    log(f"用户文档：{len(DOCS_FOR_PACKAGE)} 份 + docs/assets/ + GitHub 元文件 → docs/（README/快速上手/安装/阅读器/综述/demo 导览/分类/facts/发布说明/验收报告/手动清单）")


def build_scripts(pkg: Path) -> None:
    sc = pkg / "scripts"
    sc.mkdir(parents=True, exist_ok=True)
    (sc / "pick_port.py").write_text(PICK_PORT, encoding="utf-8")
    (sc / "wait_ready.py").write_text(WAIT_READY, encoding="utf-8")
    (sc / "serve-hidden.vbs").write_text(SERVE_VBS.replace("\n", "\r\n"), encoding="ascii")
    (sc / "win-verify.ps1").write_text(WIN_VERIFY_PS1.replace("\n", "\r\n"), encoding="utf-8-sig")
    (sc / "win-verify.bat").write_text(WIN_VERIFY_BAT.replace("\n", "\r\n"), encoding="gbk")
    (sc / "win-full-chain.bat").write_text(WIN_FULL_CHAIN_BAT.replace("\n", "\r\n"), encoding="gbk")
    # 全功能复现探针（R48-P5）：随包发布，`win-verify.ps1` 会调用，也可单独跑。
    # 不随包就没法在真机上复现"全功能"——而真机验证正是离线包唯一有意义的验收。
    probe = OFF_DIR / "probes" / "probe-full.py"
    if probe.is_file():
        shutil.copy2(probe, sc / "probe-full.py")
    else:
        log(f"⚠ 缺探针源文件 {probe}（包内将没有 probe-full.py，--verify 会拦下）")
    # v1.53.9：全链路发布门禁（L0–L6；`win-verify.ps1 -WithLlm` / `win-full-chain.bat` 会调用）
    full_chain = ROOT / "scripts" / "offline_full_chain.py"
    if full_chain.is_file():
        shutil.copy2(full_chain, sc / "offline_full_chain.py")
    else:
        log(f"⚠ 缺全链路门禁源文件 {full_chain}（包内将没有 offline_full_chain.py）")


# ---------------------------------------------------------------------------
# 4) 组装
# ---------------------------------------------------------------------------

def copy_code(pkg: Path) -> dict[str, int]:
    """按**白名单**把应用代码拷进包（`zjnote/` + `web/` + 包级文档），并剔除备份/临时件。

    白名单判据见 `payload_violation()`（P0-5 J-06 的根治：黑名单式 copytree 会把
    未跟踪的 `zjnote/data/taxonomy.yaml.bak-p2b` 一起打进去）。
    被剔除的条目会打印出来——**静默丢件**同样是发布事故（白名单漏了真资产）。
    """
    keep, dropped = iter_payload_files(ROOT)
    for f in keep:
        dst = pkg / f.relative_to(ROOT)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
    counts = {
        "zjnote": sum(1 for f in keep if f.relative_to(ROOT).parts[0] == "zjnote"),
        "web": sum(1 for f in keep if f.relative_to(ROOT).parts[0] == "web"),
        "dropped": len(dropped),
    }
    if dropped:
        shown = "；".join(f"{rel}（{why}）" for rel, why in dropped[:6])
        log(f"⚠ 白名单剔除 {len(dropped)} 个文件（不进包）：{shown}"
            + (" …" if len(dropped) > 6 else ""))
    for name in ("requirements.txt", "pyproject.toml", "README.md", "CHANGELOG.md", "AGENTS.md"):
        f = ROOT / name
        if f.is_file():
            shutil.copy2(f, pkg / name)
    (pkg / "requirements-offline.txt").write_text(REQ_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    return counts


def assemble(version_tag: str, wheels: list[Path], runtime_zip: Path, out_dir: Path, *,
             allow_download: bool = True, allow_synthetic_seed: bool = False) -> Path:
    name = f"zjnote-{version_tag}-offline"
    pkg = out_dir / name
    if pkg.exists():
        try:
            shutil.rmtree(pkg)
        except OSError as e:
            raise SystemExit(
                f"清不掉旧的包目录 {pkg}（{e}）。最常见原因：包里的服务还在跑（占着 runtime/ 与 deps/），"
                "先用包内 stop.bat / 停止系统.bat 停服务，或手工删掉该目录后重跑。") from e
    pkg.mkdir(parents=True)

    counts = copy_code(pkg)
    log(f"代码：zjnote/ {counts['zjnote']} 个文件，web/ {counts['web']} 个文件"
        f"（白名单打包，剔除 {counts['dropped']} 个杂物）")

    # 嵌入式解释器
    rt = pkg / "runtime"
    rt.mkdir()
    with zipfile.ZipFile(runtime_zip) as z:
        z.extractall(rt)
    # 嵌入式 Python 只要存在 `python3xx._pth` 就**完全忽略 PYTHONPATH**（这是 embed 发行版的
    # 硬规则）。所以把包内两条路径直接写进 ._pth：`..\deps`（依赖）与 `..\`（应用代码根）。
    # 这样 run.bat 即使不设任何环境变量也能 `python -m zjnote serve`。
    pths = list(rt.glob("*._pth"))
    if not pths:
        raise SystemExit("嵌入版 Python 里没找到 ._pth，包结构不可用")
    for pth in pths:
        stdlib = pth.name.replace("._pth", ".zip")
        pth.write_text(f"{stdlib}\n.\n..\\deps\n..\\\nimport site\n", encoding="utf-8")
        log(f"sys.path 写进 {pth.name}：{stdlib} / . / ../deps / ../")
    vcr = ensure_vcruntime(allow_download=allow_download)
    for dll in sorted(vcr.glob("*.dll")):
        shutil.copy2(dll, rt / dll.name)
    (pkg / "VC-RUNTIME-NOTICE.txt").write_text(
        f"本包 runtime/ 内含 Microsoft Visual C++ 2015-2022 x64 运行库（{VC_RUNTIME_VER}），\n"
        "取自 conda-forge 的 vc14_runtime（对微软可再发行组件的合规再打包）。\n"
        "原因：内置 OCR 的 onnxruntime 依赖 msvcp140*.dll；干净的 Windows 只有极老的 2015 版本。\n"
        "许可：Microsoft Visual C++ Redistributable（允许随应用分发）。\n", encoding="utf-8")
    log(f"运行时：runtime/（{len(list(rt.iterdir()))} 个条目，含 VC++ 运行库 {len(list(vcr.glob('*.dll')))} 个 dll）")

    # 轮子
    wh = pkg / "wheels"
    wh.mkdir()
    for w in wheels:
        shutil.copy2(w, wh / w.name)
    log(f"轮子：{len(wheels)} 个（{human(sum(w.stat().st_size for w in wheels))}）")

    # 种子库（v1.52.0：默认 demo = 3 篇代表论文 + 全量逐页译文；合成 PDF 仅 fallback）
    seed = build_seeds(pkg, strict=not allow_synthetic_seed)
    if seed["mode"] == "demo":
        log(f"种子库：demo {seed['papers']} 篇代表论文 + {seed['translation_pages']} 页译文 → library/"
            f"（来源/许可见 library/PAPERS-NOTICE.md）")
    else:
        log(f"种子库：fallback 合成论文 {seed['papers']} 篇 → library/"
            f"（⚠ demo 数据缺失，此包不应作为发布物）")

    # 脚本与文档
    build_scripts(pkg)
    build_docs(pkg)
    (pkg / "run.bat").write_bytes(RUN_BAT.replace("__VERSION__", version_tag)
                                  .replace("__PORT__", str(PORT_DEFAULT)).replace("\n", "\r\n").encode("gbk"))
    for fn in ("停止系统.bat", "stop.bat"):
        (pkg / fn).write_bytes(STOP_BAT.replace("__PORT__", str(PORT_DEFAULT))
                               .replace("\n", "\r\n").encode("gbk"))
    (pkg / "README-安装向导.txt").write_bytes(
        README_TXT.replace("__VERSION__", version_tag.lstrip("v")).replace("__PORT__", str(PORT_DEFAULT))
        .replace("\n", "\r\n").encode("gbk"))
    (pkg / "VERSION").write_text(f"{version_tag}\nzjnote {version()}\n"
                                 f"python {PY_VER} (embedded, win_amd64)\n"
                                 f"built {time.strftime('%Y-%m-%dT%H:%M:%S')}\n", encoding="utf-8")
    log("脚本：run.bat / 停止系统.bat / scripts/win-verify.ps1")

    # 许可面（v1.50.0 · F09）：仓库根 LICENSE/NOTICE 原样入包 + 逐轮子许可清单。
    # 放在 write_manifest 之前 → 新文件自动进 MANIFEST 的 sha256 清单。
    legal = write_license_bundle(pkg, wheels, version_tag=version_tag)

    write_manifest(pkg, version_tag, wheels)
    # 组装后自检（J-06 的正向门）：包内出现备份/临时/字节码/密钥类文件就**构建失败**，
    # 而不是等发布审计或用户解压后才发现。
    assert_package_clean(pkg, where="组装后自检")
    log("组装后自检：包内无备份/临时/字节码/密钥类文件 ✓")
    if legal["unknown"]:
        log(f"⚠ 组装完成但许可面有 {len(legal['unknown'])} 个 unknown："
            + ", ".join(legal["unknown"][:8]))
    return pkg


def write_manifest(pkg: Path, version_tag: str, wheels: list[Path]) -> None:
    files = []
    for f in sorted(pkg.rglob("*")):
        if f.is_file() and f.name != "MANIFEST.md":
            files.append((str(f.relative_to(pkg)).replace(os.sep, "/"), f.stat().st_size, sha256(f)))
    names = wheel_names(wheels)
    lines = [f"# MANIFEST — zjnote {version_tag} offline (win_amd64)", "",
             f"- 生成时间：{time.strftime('%Y-%m-%dT%H:%M:%S')}",
             f"- 主仓版本：{version()}",
             f"- 嵌入式 Python：{PY_VER}（python.org embed-amd64）",
             f"- 文件数：{len(files)}　总大小：{human(sum(s for _, s, _ in files))}",
             "", "## 离线依赖（解析后的精确版本）", "", "| 发行名 | 版本 |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in names.items()]
    lines += ["", "## 文件清单（sha256）", "", "| 路径 | 字节 | sha256 |", "|---|---|---|"]
    lines += [f"| {p} | {s} | {h} |" for p, s, h in files]
    (pkg / "MANIFEST.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"MANIFEST.md：{len(files)} 个文件")


def make_zip(pkg: Path, out_dir: Path) -> Path:
    zpath = out_dir / f"{pkg.name}.zip"
    if zpath.exists():
        zpath.unlink()
    log(f"打包 {zpath.name} …")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(pkg.rglob("*")):
            if f.is_file():
                z.write(f, arcname=f"{pkg.name}/{f.relative_to(pkg).as_posix()}")
    log(f"完成：{zpath}（{human(zpath.stat().st_size)}）")
    return zpath


# ---------------------------------------------------------------------------
# 5) 校验（只读）
# ---------------------------------------------------------------------------

def demo_seed_payload_problems(pkg: Path) -> list[str]:
    """包内 demo 种子数据完整性（v1.52.0；只读）。

    仅对 `library/zjnote.json` 声明 `demo: true` 的包生效（合成/普通种子包直接返回 []）：
      · 3 篇论文的 paper.pdf/meta.json/note.md/ref.bib 必须在；
      · 每篇译文页数必须与包内 `translation-manifest.json` 一致，逐页 sha256 必须一致，
        每页 `complete` 必须为 true（缺页/未完成 → 校验失败，**不补造**）；
      · 清单里的 doc_id 必须能落到 `papers/<domain>/<paper_id>` 与
        `data/translations/<domain>__<paper_id>` 的真实路径。
    """
    lib = pkg / "library"
    cfg_p = lib / "zjnote.json"
    if not cfg_p.is_file():
        return []
    try:
        cfg = json.loads(cfg_p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []                       # JSON 解析失败由 seed_config 段报，不重复报
    if not (isinstance(cfg, dict) and cfg.get("demo") is True):
        return []
    man_p = lib / DEMO_TRANSLATION_MANIFEST
    if not man_p.is_file():
        return [f"demo 包缺 library/{DEMO_TRANSLATION_MANIFEST}（无法核对译文完整性）"]
    try:
        man = json.loads(man_p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return [f"library/{DEMO_TRANSLATION_MANIFEST}: JSON 解析失败"]
    entries = man.get("papers") if isinstance(man, dict) else None
    if not isinstance(entries, list) or not entries:
        return [f"library/{DEMO_TRANSLATION_MANIFEST}: 缺 papers 清单"]
    problems: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append(f"library/{DEMO_TRANSLATION_MANIFEST}: papers 条目不是对象")
            continue
        doc_id = str(entry.get("doc_id") or "")
        domain, _, pid = doc_id.partition("/")
        if not domain or not pid:
            problems.append(f"demo 清单 doc_id 非法：{doc_id!r}")
            continue
        pdir = lib / "papers" / domain / pid
        for fn in DEMO_PAPER_FILES:
            if not (pdir / fn).is_file():
                problems.append(f"demo 包缺论文文件：library/papers/{domain}/{pid}/{fn}")
        tdir = lib / "data" / "translations" / f"{domain}__{pid}"
        files = entry.get("files") or []
        if not files:
            problems.append(f"demo 包 {doc_id}: 清单没有逐页 files")
            continue
        expect = entry.get("pages")
        if isinstance(expect, int) and expect != len(files):
            problems.append(f"demo 包 {doc_id}: 清单 pages={expect} 与 files 数 {len(files)} 不一致")
        for f in files:
            if not isinstance(f, dict):
                problems.append(f"demo 包 {doc_id}: 页条目不是对象")
                continue
            name = str(f.get("file") or "")
            digest = str(f.get("sha256") or "")
            page = f.get("page")
            if not name or not isinstance(page, int) or not digest:
                problems.append(f"demo 包 {doc_id}: 页条目缺 file/page/sha256（{f!r}）")
                continue
            src = tdir / name
            if not src.is_file():
                problems.append(f"demo 包缺译文页：library/data/translations/{domain}__{pid}/{name}")
                continue
            if sha256(src) != digest:
                problems.append(f"demo 包 {doc_id} 译文页 {name}: sha256 与清单不一致")
            try:
                obj = json.loads(src.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                problems.append(f"demo 包 {doc_id} 译文页 {name}: JSON 解析失败")
                continue
            if obj.get("complete") is not True:
                problems.append(f"demo 包 {doc_id} 译文页 {name}: complete != true（未完成页不得随包）")
        actual = len([p for p in tdir.glob("p*.json") if p.stem[1:].isdigit()]) if tdir.is_dir() else 0
        if isinstance(expect, int) and actual != expect:
            problems.append(f"demo 包 {doc_id}: 包内译文页数 {actual} != 清单 {expect}")
    # v1.52.0：阅读器完整能力 sidecar 校验（术语表/图内文字/渲染缓存）
    side_man_p = lib / DEMO_SIDECAR_MANIFEST
    if not side_man_p.is_file():
        problems.append(f"demo 包缺 library/{DEMO_SIDECAR_MANIFEST}")
    else:
        try:
            sm = json.loads(side_man_p.read_text(encoding="utf-8", errors="replace"))
            sfiles = sm.get("files") if isinstance(sm, dict) else None
            if not isinstance(sfiles, list) or not sfiles:
                problems.append(f"library/{DEMO_SIDECAR_MANIFEST}: 缺 files")
            else:
                for rec in sfiles:
                    rel = str((rec or {}).get("path") or "")
                    if not rel or not (rel.startswith("data/glossary/") or rel.startswith("data/figures/")
                                       or rel.startswith("data/render/")):
                        problems.append(f"library/{DEMO_SIDECAR_MANIFEST}: 非法路径 {rel!r}")
                        continue
                    fp = lib / rel
                    if not fp.is_file():
                        problems.append(f"demo 包缺 sidecar：library/{rel}")
                    elif sha256(fp) != str((rec or {}).get("sha256") or ""):
                        problems.append(f"demo 包 sidecar sha256 不一致：library/{rel}")
        except (OSError, json.JSONDecodeError):
            problems.append(f"library/{DEMO_SIDECAR_MANIFEST}: JSON 解析失败")
    for name in DEMO_GLOSSARY_FILES:
        gp = lib / "data" / "glossary" / name
        if not gp.is_file():
            problems.append(f"demo 包缺术语表：library/data/glossary/{name}")
        else:
            try:
                gd = json.loads(gp.read_text(encoding="utf-8", errors="replace"))
                if not (isinstance(gd, dict) and gd.get("terms")):
                    problems.append(f"demo 包术语表为空：library/data/glossary/{name}")
            except (OSError, json.JSONDecodeError):
                problems.append(f"demo 包术语表不可读：library/data/glossary/{name}")
    for safe in DEMO_RENDER_DIRS:
        if not list((lib / "data" / "figures" / safe).glob("p*.zh.json")):
            problems.append(f"demo 包缺图内文字：library/data/figures/{safe}")
        if not list((lib / "data" / "render" / safe).glob("*.png")):
            problems.append(f"demo 包缺渲染缓存：library/data/render/{safe}")
    # v1.53.9：种子分类（col--demo 的来源）——缺/非法/引用不存在论文 → FAIL
    seed_p = lib / DEMO_SEED_COLLECTIONS
    known_ids = {str((e or {}).get("doc_id") or "") for e in entries if isinstance(e, dict)}
    if not seed_p.is_file():
        problems.append(f"demo 包缺 library/{DEMO_SEED_COLLECTIONS}")
    else:
        problems += seed_collections_problems(seed_p, known_doc_ids=known_ids)
    return problems

def verify(target: Path) -> int:
    """包内一致性校验（只读）。返回 0 = 通过，1 = 有问题。

    判据（R48-P5 增强，逐条对应发布审计）：
      1. 结构：必备文件 / 轮子数量与平台 / `runtime/python.exe`；
      2. 卫生：包内无 `*.bak*` `*.orig` `*~` `*.pyc` `__pycache__/` `.env` `secrets.json`
         `*.sqlite` `*.pem`（J-06 类，含 v1.45.1 混入的 `.bak-p2b`）；
      3. 白名单：`zjnote/`、`web/` 下不出现白名单外文件（防"漏收真资产/多收杂物"两向）；
      4. 版本：`VERSION` == 主仓 `__version__` == 包内 `zjnote/__init__.py`；
         README（随包则）不得滞后于包版本；CHANGELOG（随包则）必须有该版本条目；
      5. 配置与密钥：`library/zjnote.json` 的 providers/routes 必须为空（普通种子）或
         只含 deepseek-official 且无密钥（`demo: true` 种子）；无明文 `sk-`、
         包内无 `.env`/`secrets.json`/`*.sqlite`/`*.pem`；
      5b. demo 种子数据：3 篇论文文件齐全，逐页译文 sha256/页数/`complete=true`
         与包内 `translation-manifest.json` 一致（缺页不补造，直接判失败）；
      6. MANIFEST：逐文件 sha256（原有判据）。

    v1.45.1 的旧 zip 在本实现下会**失败在 J-06**（`zjnote/data/taxonomy.yaml.bak-p2b`），
    这是预期行为：修复靠 P5 阶段用新构建器重建，不靠改判据迁就旧包。
    """
    tmp: Path | None = None
    try:
        if target.is_file() and target.suffix.lower() == ".zip":
            tmp = Path(tempfile.mkdtemp(prefix="zjnote-offline-verify-"))
            with zipfile.ZipFile(target) as z:
                names = z.namelist()
                bad = [n for n in names if n.startswith("/") or ".." in n or ":" in n.split("/")[0]]
                if bad:
                    print(f"✗ 压缩包内路径非法：{bad[:5]}")
                    return 1
                z.extractall(tmp)
            roots = list(tmp.iterdir())
            pkg = roots[0] if len(roots) == 1 and roots[0].is_dir() else tmp
        else:
            pkg = target
        if not pkg.is_dir():
            print(f"✗ 目标不存在或不是目录/zip：{target}")
            return 1

        rels = package_rel_paths(pkg)
        problems: list[str] = []
        warnings: list[str] = []

        # ---- 1) 结构 ----
        for n in NEED_FILES:
            if not (pkg / n).exists():
                problems.append(f"缺 {n}")

        # ---- 2) 卫生（J-06）----
        hygiene = hygiene_violations(rels)
        problems += [f"包内有备份/临时/字节码/密钥类文件（J-06）：{x}" for x in hygiene]

        # ---- 2b) 许可面（v1.50.0 · F09）----
        # 二进制再分发必须带许可文本与来源声明：缺件 / 许可未知 / 轮子没进清单 → 报出来。
        # 许可 unknown 是 WARN 不是 FAIL（构建时已 WARN 过一次），但**必须能在校验输出里看到**。
        lic_probs, lic_warns = license_face_problems(pkg, rels)
        problems += lic_probs
        warnings += lic_warns

        # ---- 3) 白名单（两个方向）----
        for x in non_whitelisted_payload(rels):
            if x not in set(hygiene):
                problems.append(f"zjnote/web 下有白名单外文件：{x}")

        # ---- 4) 轮子 ----
        problems += wheel_problems(rels)

        # ---- 5) 版本一致（主仓 / VERSION / 包内 __init__ / README / CHANGELOG）----
        ver_file = pkg / "VERSION"
        version_text = ver_file.read_text(encoding="utf-8", errors="replace") if ver_file.is_file() else ""
        init_py = pkg / VERSION_INIT_REL
        init_text = init_py.read_text(encoding="utf-8", errors="replace") if init_py.is_file() else ""
        try:
            main_version = read_main_version()
        except SystemExit as e:          # 主仓读不到版本 → 无法做版本门，明确报出来
            main_version = None
            warnings.append(f"主仓版本号读不到，跳过「VERSION == 主仓」核对：{e}")
        if version_text:
            problems += version_problems(version_text, init_text, main_version=main_version)
            pkg_ver = parse_version_block(version_text)["version"]
            for rel, kind in (("README.md", "readme"), ("CHANGELOG.md", "changelog")):
                f = pkg / rel
                if f.is_file() and pkg_ver:
                    probs, warns = doc_version_issues(
                        rel, f.read_text(encoding="utf-8", errors="replace"), pkg_ver, kind=kind)
                    problems += probs
                    warnings += warns
        else:
            problems.append("缺 VERSION（无法做版本一致性断言）")

        # ---- 6) 种子配置 + 密钥内容 ----
        for rel in rels:
            if rel.startswith("library/") and rel.endswith(".json"):
                try:
                    obj = json.loads((pkg / rel).read_text(encoding="utf-8", errors="replace"))
                except (OSError, json.JSONDecodeError):
                    problems.append(f"{rel}: JSON 解析失败")
                    continue
                if rel.rsplit("/", 1)[-1] == "zjnote.json" or (
                        isinstance(obj, dict) and ("providers" in obj or "routes" in obj)):
                    problems += seed_config_problems(rel, obj)
        for rel in secret_scan_targets(rels):
            try:
                text = (pkg / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            problems += secret_hits(rel, text)

        # ---- 6a) 全包密钥扫描（v1.52.0 · P1）----
        # 不只扫 library/config：发布面任何文件（modules/docs/tests/代码）都过同一把尺；
        # 测试占位 sk-test-* 由 scanner 的占位规则放行；真实形态 key 直接 FAIL。
        try:
            _root = Path(__file__).resolve().parents[2]
            if str(_root) not in sys.path:
                sys.path.insert(0, str(_root))
            from opensource.secret_scan import scan_paths as _scan_pkg
            for _h in _scan_pkg([pkg]):
                problems.append(f"密钥扫描命中：{_h.get('rule')} @ {_h.get('file')}:{_h.get('line')} ({_h.get('value')})")
        except Exception as _e:                                  # noqa: BLE001
            problems.append(f"全包密钥扫描无法执行：{type(_e).__name__}: {_e}")

        # ---- 6b) demo 种子数据完整性（v1.52.0 · P2）----
        # 只对 `zjnote.json` 声明 demo:true 的包生效：3 篇论文 + 逐页译文（sha/页数/complete）
        # 必须与包内 translation-manifest.json 一致；缺页/未完成页一律校验失败（不补造）。
        problems += demo_seed_payload_problems(pkg)

        # ---- 6c) 种子分类（v1.53.9）----
        # 离线包必须带 `library/seed-collections.json`：读侧在 collections 为空时导入成
        # `col--demo` 切片——否则综述页在 zip 里空场（3 篇 demo 低于 tax 切片阈值）。
        seed_p = pkg / "library" / DEMO_SEED_COLLECTIONS
        known_ids = _pkg_doc_ids(pkg)
        if seed_p.is_file():
            problems += seed_collections_problems(seed_p, known_doc_ids=known_ids)
        elif (pkg / "library" / "zjnote.json").is_file():
            problems.append(f"缺 library/{DEMO_SEED_COLLECTIONS}（离线包必须带可综述的种子分类）")

        # ---- 7) 未打包第三方依赖（原有判据；口径见下方 optional 表）----
        optional = {
            "keyring": "api_key_ref=keyring: 时才用（config.resolve_secret 内 try/except ImportError）",
            "webview": "只有 `zjnote desktop` 桌面模式要（api/cli.py 内 import + 友好提示）",
            "playwright": "只给质量门 qa/*（门禁不随包发布）",
            # v1.53.0 L1-B：fitz 已随包（PyMuPDF wheel）；不再列为“未打包”
        }
        allow_third = {
            "zjnote", "fastapi", "uvicorn", "pdfplumber", "pdfminer", "pypdfium2", "pypdf",
            "PIL", "numpy", "cv2", "yaml", "requests", "urllib3", "charset_normalizer",
            "rapidocr_onnxruntime", "onnxruntime", "starlette", "pydantic", "anyio", "h11",
            "click", "certifi", "idna", "packaging", "flatbuffers", "sympy", "pyclipper",
            "shapely", "six", "coloredlogs", "humanfriendly", "mpmath", "protobuf", "google",
            "cryptography", "cffi", "pycparser", "typing_extensions", "annotated_types",
            "typing_inspection", "fitz",
        }
        seen: set[str] = set()
        for f in (pkg / "zjnote").rglob("*.py"):
            if "__pycache__" in f.parts:
                continue
            txt = f.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r"(?m)^\s*(?:from|import)\s+(?!zjnote\b)([a-zA-Z_][\w.]*)", txt):
                top = m.group(1).split(".")[0]
                if top in optional:
                    continue
                if top and top not in sys.stdlib_module_names and top not in allow_third:
                    seen.add(top)
        if seen:
            problems.append("可能有未打包的第三方依赖：" + ", ".join(sorted(seen)))
        log("可选/受保护依赖（不在包内，属预期）：" + ", ".join(sorted(optional)))

        # ---- 汇总 ----
        for w in warnings:
            print(f"⚠ WARN {w}")
        if problems:
            print(f"✗ 校验失败（{len(problems)} 项）：")
            for p_ in problems:
                print("   -", p_)
            return 1

        # ---- 8) MANIFEST 逐文件 sha256 ----
        man = (pkg / "MANIFEST.md").read_text(encoding="utf-8")
        rows = re.findall(r"^\| ([^|]+) \| (\d+) \| ([0-9a-f]{64}) \|$", man, flags=re.M)
        if not rows:
            print("✗ MANIFEST 校验失败：MANIFEST.md 里没有可解析的文件行")
            return 1
        bad_rows = []
        for rel, size, digest in rows:
            f = pkg / rel
            if not f.is_file():
                bad_rows.append(f"缺文件 {rel}")
            elif f.stat().st_size != int(size) or sha256(f) != digest:
                bad_rows.append(f"内容不一致 {rel}")
        if bad_rows:
            print(f"✗ MANIFEST 校验失败（{len(bad_rows)} 处）：")
            for b in bad_rows[:10]:
                print("   -", b)
            return 1
        print(f"✓ 校验通过：{pkg.name}｜{len(rows)} 个文件逐一 sha256 一致"
              f"｜轮子 {len([r for r in rels if r.startswith('wheels/') and r.endswith('.whl')])} 个"
              f"｜版本 {parse_version_block(version_text)['version']}"
              f"｜卫生/白名单/种子密钥检查全绿")
        return 0
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def cached_wheels() -> list[Path]:
    """`--skip-download`：只用 `.cache/wheels` 里已有的轮子（一个字节都不下载）。"""
    dest = CACHE / "wheels"
    got = sorted(dest.glob("*.whl")) if dest.is_dir() else []
    if len(got) < 20:
        raise SystemExit(
            f"--skip-download：缓存里轮子不足（{len(got)} 个，{dest}）。"
            "先联网完整跑一次 `build_offline.py`（不用 --skip-download）把缓存暖起来。")
    log(f"--skip-download：复用缓存轮子 {len(got)} 个（{human(sum(w.stat().st_size for w in got))}）")
    return got


def cached_runtime() -> Path:
    """`--skip-download`：只用 `.cache/` 里已有的嵌入式 Python。"""
    out = CACHE / f"python-{PY_VER}-embed-amd64.zip"
    if not out.is_file() or out.stat().st_size <= 8_000_000:
        raise SystemExit(
            f"--skip-download：缓存里没有可用的嵌入式 Python（{out}）。"
            "先联网完整跑一次 `build_offline.py`。")
    log(f"--skip-download：复用嵌入式 Python {out.name}（{human(out.stat().st_size)}）")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="组装/校验 zjnote Windows 离线包（白名单打包 + 包内一致性断言）。")
    ap.add_argument("--version-tag", default="")
    ap.add_argument("--out", default="/mnt/e")
    ap.add_argument("--verify", default="", help="只读校验已有 zip 或目录")
    ap.add_argument("--skip-download", action="store_true",
                    help="不联网：只用 .cache/ 里已有的运行时与轮子（缓存缺件直接报错）")
    ap.add_argument("--force-download", action="store_true")
    ap.add_argument("--no-zip", action="store_true", help="只留包目录，不打 zip")
    ap.add_argument("--allow-synthetic-seed", action="store_true",
                    help="demo 数据缺失时允许退回合成种子（**仅开发包**；发布包禁用）")
    args = ap.parse_args(argv)

    if args.verify:
        return verify(Path(args.verify))

    tag = args.version_tag or f"v{version()}"
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not REQ_FILE.is_file():
        raise SystemExit(f"缺 {REQ_FILE}")
    allow_download = not args.skip_download
    if args.skip_download:
        log("--skip-download：不联网，全部复用本地缓存")
        wheels = cached_wheels()
        runtime = cached_runtime()
    else:
        wheels = download_wheels(force=args.force_download)
        runtime = download_runtime(force=args.force_download)
    pkg = assemble(tag, wheels, runtime, out_dir, allow_download=allow_download,
                   allow_synthetic_seed=args.allow_synthetic_seed)
    (pkg / "data").mkdir(exist_ok=True)
    rc = verify(pkg)
    if not args.no_zip and rc == 0:
        z = make_zip(pkg, out_dir)
        log(f"产物：{z}")
    elif not args.no_zip:
        log("校验未通过 → 不打 zip（交付物必须先过一致性断言）")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
