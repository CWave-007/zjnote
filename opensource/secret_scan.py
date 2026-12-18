#!/usr/bin/env python3
"""v1.51.0 · 发布面密钥扫描（目录 / zip / tar 同一门）。

原则：
- **只查开源/发布面**：默认按 `git ls-files` 扫受控源码，不碰开发者本地 `.env`/`secrets.json`；
- **零误报优先**：真实 key 特征（前缀 + 长度 + 字符分布）才判 FAIL；测试占位必须用 `sk-test-*`；
- **发布门**：zip/tar 内所有条目都查；发现真实 key → exit 1。

用法：
  python3 opensource/secret_scan.py --git                 # 受控源码（git ls-files）
  python3 opensource/secret_scan.py --zip /path/x.zip
  python3 opensource/secret_scan.py --tar /path/x.tar.gz
  python3 opensource/secret_scan.py --paths docs web      # 指定目录（仍会跳过 .env/secrets）
  python3 opensource/secret_scan.py --git --json
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 只匹配“前缀 + 足够长度 + 含数字/混合字符”的真实形态；纯小写英文长串（PDF 正文）
# 不算 key，避免把论文里的 "sk-ratiotemplate..." 误报。
_PATTERNS = [
    ("deepseek/openai", re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{19,}\b")),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("github", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("generic-bearer", re.compile(r"(?i)\bBearer\s+([A-Za-z0-9._~+/-]{30,})")),
]
_ENV_ASSIGN = re.compile(r"(?i)^\s*(?:export\s+)?([A-Z0-9_]*(?:API_KEY|TOKEN|SECRET)[A-Z0-9_]*)\s*=\s*(.+?)\s*$")
# 允许的占位/测试值：不是真实密钥
_PLACEHOLDER = re.compile(r"(?i)(?:^|[-_<])(?:test|example|placeholder|redacted|dummy|fake|your|xxx|change|none|empty)(?:[-_>]|$)")
_SKIP_NAMES = {".env", "secrets.json", "secrets.yaml", ".env.local"}
_SKIP_DIRS = {".git", ".pylibs", ".work", "__pycache__"}
# 注意：`--git` 只扫受控文件；`--paths <发布包>` 必须连 demo 的 papers/data/meta 一起扫，
# 否则“全量”会漏掉真正要发布的种子数据。跳过规则只保留 VCS/虚拟环境/缓存。


def _looks_real(s: str) -> bool:
    """真实 key 形态：长度够、含数字、字符分布不像纯单词。"""
    s = s.strip().strip("'\"")
    if not s or _PLACEHOLDER.search(s):
        return False
    if s.startswith("<") or s.endswith("..."):
        return False
    if len(s) < 20:
        return False
    digits = sum(ch.isdigit() for ch in s)
    if digits < 4:
        return False
    # 熵太低（例如论文长单词）不算
    freq = {}
    for ch in s:
        freq[ch] = freq.get(ch, 0) + 1
    ent = -sum((n / len(s)) * math.log2(n / len(s)) for n in freq.values())
    return ent >= 3.2


def scan_text(name: str, data: bytes, *, allow_test_placeholders: bool = True) -> list[dict]:
    hits = []
    try:
        text = data.decode("utf-8", errors="ignore")
    except Exception:
        return hits
    for i, line in enumerate(text.splitlines(), 1):
        for rule, pat in _PATTERNS:
            for m in pat.finditer(line):
                val = m.group(1) if m.lastindex else m.group(0)
                if rule == "deepseek/openai":
                    val = m.group(0)
                if _looks_real(val):
                    hits.append({"rule": rule, "file": name, "line": i,
                                 "value": val[:8] + "…"})
        m = _ENV_ASSIGN.match(line)
        if m:
            val = m.group(2)
            # 只认真实 key 前缀；源码里的 `api_key = re.compile(...)` 不是密钥
            if re.match(r"['\"]?(?:sk-|sk-ant-|gh[pousr]_|xox[baprs]-)", val):
                if _looks_real(val.strip("'\"")):
                    hits.append({"rule": "env-assignment", "file": name, "line": i,
                                 "value": val[:8] + "…"})
    if allow_test_placeholders:
        # 只保留真实形态；占位值已由 _looks_real 排除
        pass
    return hits


def _iter_files(paths: list[Path]):
    for p in paths:
        if p.is_file():
            yield p, p.name
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
            for fn in filenames:
                f = Path(dirpath) / fn
                if fn in _SKIP_NAMES or fn.startswith(".env."):
                    continue
                yield f, str(f.relative_to(ROOT)) if str(f).startswith(str(ROOT)) else str(f)


def scan_paths(paths: list[Path]) -> list[dict]:
    hits = []
    for f, name in _iter_files(paths):
        try:
            if f.stat().st_size > 8_000_000:
                continue
            hits += scan_text(name, f.read_bytes())
        except Exception:
            continue
    return hits


def scan_zip(path: Path) -> list[dict]:
    hits = []
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if n.endswith("/") or Path(n).name in _SKIP_NAMES:
                continue
            try:
                hits += scan_text(f"zip:{n}", z.read(n))
            except Exception:
                continue
    return hits


def scan_tar(path: Path) -> list[dict]:
    hits = []
    with tarfile.open(path, "r:*") as t:
        for m in t.getmembers():
            if not m.isfile() or Path(m.name).name in _SKIP_NAMES:
                continue
            try:
                fh = t.extractfile(m)
                if fh is not None:
                    hits += scan_text(f"tar:{m.name}", fh.read())
            except Exception:
                continue
    return hits


def scan_git() -> list[dict]:
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=str(ROOT))
    names = [x.decode("utf-8", "replace") for x in out.split(b"\0") if x]
    hits = []
    for n in names:
        p = ROOT / n
        if not p.is_file() or p.name in _SKIP_NAMES:
            continue
        try:
            if p.stat().st_size > 8_000_000:
                continue
            hits += scan_text(n, p.read_bytes())
        except Exception:
            continue
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--git", action="store_true", help="扫描 git 受控源码（默认）")
    ap.add_argument("--paths", nargs="*", default=[], help="额外扫描目录/文件")
    ap.add_argument("--zip", action="append", default=[])
    ap.add_argument("--tar", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    hits = []
    if a.git or (not a.paths and not a.zip and not a.tar):
        hits += scan_git()
    if a.paths:
        hits += scan_paths([Path(x) for x in a.paths])
    for z in a.zip:
        hits += scan_zip(Path(z))
    for t in a.tar:
        hits += scan_tar(Path(t))
    # 去重（同一文件/行/规则只报一次）
    uniq = []
    seen = set()
    for h in hits:
        k = (h["rule"], h["file"], h["line"], h["value"])
        if k not in seen:
            seen.add(k)
            uniq.append(h)
    out = {"gate": "G-SECRET", "ok": not uniq, "hits": uniq,
           "count": len(uniq), "note": "只报真实 key 形态；sk-test-*/占位值不算"}
    print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else
          (f"✓ secret_scan: 0 real keys" if out["ok"]
           else "\n".join([f"✗ {h['rule']}: {h['file']}:{h['line']} ({h['value']})" for h in uniq])))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
