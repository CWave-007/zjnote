"""发布就绪检查：上架 GitHub / 打包客户端之前的硬门。

检查项（任一 fatal 即退出码 2）：
  1. 明文密钥（sk-*）
  2. AGPL/GPL 依赖（会传染客户端分发）
  3. 绝对个人路径（/mnt/c/Users/<name>/、/home/<other>/）
  4. 超大文件（>2MB 进产品面）
  5. 必需件齐备（LICENSE/.gitignore/.gitattributes/CONTRIBUTING/README/docs/repo）
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from zjnote.config import Settings

ROOT = Path(__file__).resolve().parent.parent.parent

# v1.27.0：`sk-` 前面不能紧跟字母数字。实测 `gold/grounding.json` 里一句正常英文
# "…task-specific data required and…" 去掉空格后正好拼出 "…sk-" + 20 多个字母，
# 旧的裸前缀正则把它当成 API key（release 门 rc=2 假红）。
RE_SECRET = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,}")
RE_PERSONAL = re.compile(r"/mnt/[a-z]/Users/[A-Za-z0-9_.\-]+|/home/(?!cbw)[A-Za-z0-9_.\-]+/")
AGPL_PKGS = ("pymupdf", "fitz", "pdf2zh", "babeldoc", "mupdf", "ghostscript", "pypdfium2-agpl")
RE_IMPORT_AGPL = re.compile(
    r"^\s*(?:import|from)\s+(fitz|pymupdf|pdf2zh|babeldoc|mupdf)\b", re.M)
RE_DEP_AGPL = re.compile(r"^\s*[\"']?(pymupdf|pdf2zh|babeldoc)\b", re.I | re.M)
LEGACY_DIRS = ("scripts/",)     # v0.1 冻结面：不进入 v1.0 运行时，仅告警
# v1.53.0（L1-B）：**许可策略变更**——PyMuPDF 是阅读器核心依赖，随 zjnote 组合分发按 AGPL-3.0-or-later；
# 因此 `zjnote/reading/` 内的 fitz 导入与 requirements/pyproject 中的 PyMuPDF 均为**预期**，不再判红。
# 但必须同时满足：AGPL 文本随仓/随包、NOTICE/README 说明组合许可、离线包 license/源码提供；
# 组合边界之外（非 reading 目录）直接 import fitz 仍判红；顶层导入允许（包内必然安装）。
AGPL_ALLOW = ("zjnote/reading/pdfsrc.py",)
AGPL_ALLOW_DIRS = ("zjnote/reading/",)
AGPL_EXPECTED_DEP = ("pymupdf",)
SCAN_DIRS = ("zjnote", "web", "tests", "docs", "scripts")
SCAN_FILES = ("README.md", "CONTRIBUTING.md", "LICENSE", "pyproject.toml", "requirements.txt",
              "Makefile", "AGENTS.md")
MAX_BYTES = 2 * 1024 * 1024


def _walk() -> list[Path]:
    out: list[Path] = []
    for f in SCAN_FILES:
        p = ROOT / f
        if p.exists():
            out.append(p)
    for d in SCAN_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            parts = set(p.parts)
            if parts & {"__pycache__", "vendor", "node_modules", ".pytest_cache"}:
                continue
            out.append(p)
    return out


def check(settings: Settings) -> dict:
    files = _walk()
    secrets, personal, big, agpl_hits, legacy, optional_agpl = [], [], [], [], [], []
    agpl_expected = []
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > MAX_BYTES:
            big.append({"path": rel, "mb": round(size / 1024 / 1024, 2)})
        if p.suffix.lower() in (".png", ".jpg", ".pdf", ".zip", ".woff", ".woff2"):
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if RE_SECRET.search(txt):
            secrets.append(rel)
        for m in RE_PERSONAL.finditer(txt):
            personal.append({"path": rel, "hint": m.group(0)[:60]})
            break
        # 只认真实依赖声明 / import，不把注释里"不用 PyMuPDF"这句话当依赖
        if p.suffix == ".py":
            m = RE_IMPORT_AGPL.search(txt)
            if m:
                if rel.startswith(LEGACY_DIRS):
                    legacy.append({"path": rel, "hint": m.group(1), "line": m.group(0).strip()})
                elif rel in AGPL_ALLOW or rel.startswith(AGPL_ALLOW_DIRS):
                    # L1-B：阅读器内 fitz 导入是预期（包内随 PyMuPDF 分发）；记录但不判红。
                    top = re.search(r"^(?:import|from)\s+(fitz|pymupdf)\b",
                                    txt, re.M)
                    rec = {"path": rel, "hint": m.group(1), "line": m.group(0).strip(),
                           "top_level": bool(top),
                           "why": "L1-B：阅读器核心依赖（组合分发按 AGPL-3.0-or-later）"}
                    agpl_expected.append(rec)
                else:
                    agpl_hits.append({"path": rel, "hint": m.group(1),
                                      "line": m.group(0).strip()})
        elif p.name in ("requirements.txt", "pyproject.toml"):
            for mm in RE_DEP_AGPL.finditer(txt):
                line = txt[:mm.start()].splitlines()[-1] if mm.start() else ""
                if line.strip().startswith("#"):
                    continue
                agpl_expected.append({"path": rel, "hint": mm.group(1).strip()})

    # 依赖许可（从 requirements/pyproject 读，不在 import 层面猜）
    deps = []
    for name in ("requirements.txt", "pyproject.toml"):
        p = ROOT / name
        if p.exists():
            deps.append(p.relative_to(ROOT).as_posix())

    must = ["LICENSE", "LICENSE-AGPL-3.0-or-later.txt", ".gitignore", ".gitattributes",
            "CONTRIBUTING.md", "README.md", "docs/repo/github-readiness.md",
            "requirements.txt", "pyproject.toml"]
    missing = [m for m in must if not (ROOT / m).exists()]
    fatal = bool(secrets or agpl_hits or missing)
    payload = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "pass": not fatal,
        "files_scanned": len(files),
        "fatal": {"secrets": secrets, "agpl": agpl_hits, "missing": missing},
        "expected_agpl": {
            "hits": agpl_expected,
            "note": "v1.53.0 L1-B：PyMuPDF(AGPL-3.0-or-later) 是阅读器核心依赖；"
                    "zjnote/reading 内导入与 requirements/pyproject 声明均为预期。"
                    "组合分发（含离线 zip）按 AGPL-3.0-or-later；必须随附 AGPL 文本/源码提供，"
                    "不得再宣称 MIT-only。"},
        "optional_agpl": {
            "hits": optional_agpl,
            "note": "历史字段保留；L1-B 下阅读器内导入已归入 expected_agpl。"},
        "legacy_warn": {"agpl_in_legacy_scripts": legacy[:10],
                        "count": len(legacy),
                        "note": "scripts/ 是 v0.1 冻结面（不在 v1.0 运行时链路上）；"
                                "正式开源前可整体移入 archive/"},
        "warn": {"personal_paths": personal[:20], "personal_count": len(personal),
                 "oversized": big},
        "deps_files": deps,
    }
    # 报告落盘（便于留证）
    d = settings.library_root / "notes" / "reports"
    d.mkdir(parents=True, exist_ok=True)
    (d / "release_check.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    return payload
