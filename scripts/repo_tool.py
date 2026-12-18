#!/usr/bin/env python3
"""repo_tool.py —— 仓库治理工具（本地优先，git 可选；纯标准库）。

三个动词：
  freeze    生成 vX.Y 冻结清单（path/sha256/bytes/lines）+ 可复原 tar.gz 快照 + 人读摘要
  verify    用现有清单复算校验（漂移检测；退出码 1 = 有漂移）
  readiness 上 GitHub 前的就绪扫描（数据泄漏 / 密钥 / 个人绝对路径 / 超大文件 / 许可提示）

【为什么要它】本库暂不使用 git（用户尚无 GitHub 账号），但"冻结为 v0.1"需要可校验、
可复原的基线；将来上 GitHub 时，同一套清单可直接作为首个 commit 的校验依据。

【P 层定义（唯一真源）】只冻结"产品面 + 设计文档"：脚本、技能、文档、计划、记忆、
需求原文、根级契约文件。语料（papers/ new/）与产物（data/ index/ bib/ notes/surveys/
notes/reports/）一律不收 —— 与 `.gitignore` 数据防火墙同构。

用法：
  python3 scripts/repo_tool.py freeze --tag v0.1
  python3 scripts/repo_tool.py verify --tag v0.1
  python3 scripts/repo_tool.py readiness [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FREEZE_DIR = ROOT / "docs" / "freeze"
ARCHIVE_DIR = ROOT / "archive"

# ---------------------------------------------------------------------------
# P 层（产品面）定义 —— 与 .gitignore 的数据防火墙同构
# ---------------------------------------------------------------------------

INCLUDE_ROOT_FILES = [
    "AGENTS.md",
    "README.md",
    "CONTRIBUTING.md",
    "LICENSE",
    ".gitignore",
    ".gitattributes",
    ".env.example",
    # v1.34.0（P5）：以下文件已移出「产品面」（内部草稿/需求原文 → docs/design/ 或 archive/）：
    #   task-slate.md / 中期需求细化版.txt / zjnote_position.txt / zjnote_softbound_0.txt
    #   / zjnote_structure_对应中期需求细化版.txt
    # 不再列进必需件清单，避免 readiness 每次报"缺失根级文件"的噪音。
    "CHANGELOG.md",
    "SECURITY.md",
    "NOTICE",
]

INCLUDE_DIRS = [
    "zjnote",          # v1.0 产品代码
    "web",             # v1.0 前端（原生 ESM）
    "tests",           # v1.0 测试
    "scripts",         # v0.1 冻结脚本 + 仓库治理工具
    "skills",
    "docs",
    "notes/plans",
    "memory",
    ".github",
]

INCLUDE_EXTRA_FILES = [
    "zjnote/gold/retrieval.json",
    "zjnote/gold/grounding.json",
    "zjnote/gold/translate.json",
    "zjnote/gold/survey.json",
    "notes/GUI.md",
    "notes/USAGE.md",
    "domains/registry.md",
]

# 递归时跳过的目录名 / 相对路径
EXCLUDE_DIR_NAMES = {
    "__pycache__", ".pytest_cache", "node_modules", ".git", ".venv", "venv",
}
EXCLUDE_REL_PREFIXES = (
    "docs/freeze",      # 清单与摘要本身不参与自哈希（避免自我指涉）
    "archive",
    "web/vendor",       # PDF.js 等第三方构建产物（make vendor 生成，不入库）
)

# 安全/合规扫描
# R48 P3 修复假阳性：旧式 `sk-[A-Za-z0-9]{20,}` 会把金标语料里的散文
# `high-mask-ratiotemplatebyretaining…` 当成密钥（`qa release` 早在 v1.27.0 就修过同型问题）。
# 这里与 `zjnote/qa/release.py` 对齐：`sk-` 前不能紧跟字母数字；再排除语料/金标目录。
RE_SECRET = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,}")
RE_PERSONAL_PATH = re.compile(r"/mnt/[a-z]/Users/[A-Za-z0-9_.\-]+|/home/(?!cbw)[A-Za-z0-9_.\-]+/")
RE_AGPL_HINT = re.compile(r"^\s*(pymupdf|fitz|pdf2zh|babeldoc|mupdf)\b", re.I)

FORBIDDEN_PREFIXES = (
    "papers/", "new/", "data/", "index/", "bib/", "code/",
    "notes/surveys/", "notes/reports/", "zotero/", ".work/", ".jspace/",
)
FORBIDDEN_SUFFIXES = (".pdf", ".zip", ".sqlite", ".db", ".sqlite-wal", ".sqlite-shm")
MAX_FILE_BYTES = 2 * 1024 * 1024   # 2 MB


# ---------------------------------------------------------------------------
# P 层枚举
# ---------------------------------------------------------------------------

def _iter_dir(rel_dir: str):
    base = ROOT / rel_dir
    if not base.is_dir():
        return
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        if any(part in EXCLUDE_DIR_NAMES for part in p.parts):
            continue
        if any(rel.startswith(pre) for pre in EXCLUDE_REL_PREFIXES):
            continue
        yield rel


def collect_product_surface() -> list[str]:
    """返回 P 层相对路径列表（稳定排序、去重）。"""
    out: set[str] = set()
    for rel in INCLUDE_ROOT_FILES:
        if (ROOT / rel).is_file():
            out.add(rel)
        else:
            print(f"  [warn] 缺失根级文件: {rel}", file=sys.stderr)
    for rel in INCLUDE_EXTRA_FILES:
        if (ROOT / rel).is_file():
            out.add(rel)
        else:
            print(f"  [warn] 缺失文件: {rel}", file=sys.stderr)
    for d in INCLUDE_DIRS:
        out.update(_iter_dir(d))
    return sorted(out)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _lines(path: Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    if b"\x00" in data[:4096]:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)


# ---------------------------------------------------------------------------
# 守卫：冻结前的硬门
# ---------------------------------------------------------------------------

def guard(paths: list[str]) -> list[str]:
    errs: list[str] = []
    for rel in paths:
        low = rel.lower()
        if rel.startswith(FORBIDDEN_PREFIXES):
            errs.append(f"[数据泄漏] {rel} 属禁令前缀")
        if low.endswith(FORBIDDEN_SUFFIXES):
            errs.append(f"[数据泄漏] {rel} 属禁令后缀")
        p = ROOT / rel
        try:
            size = p.stat().st_size
        except OSError as e:
            errs.append(f"[读取失败] {rel}: {e}")
            continue
        if size > MAX_FILE_BYTES:
            errs.append(f"[超大文件] {rel} = {size/1024/1024:.2f} MB > 2 MB")
    return errs


# ---------------------------------------------------------------------------
# freeze / verify
# ---------------------------------------------------------------------------

def _tar_filter(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    """确定性 tar：抹掉 mtime/uid/gid，保证同内容同哈希。"""
    ti.mtime = 0
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    ti.mode = 0o644
    return ti


def cmd_freeze(args) -> int:
    tag = args.tag
    paths = collect_product_surface()
    errs = guard(paths)
    if errs:
        print("❌ 冻结守卫拦截：", file=sys.stderr)
        for e in errs:
            print("   " + e, file=sys.stderr)
        return 2

    FREEZE_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    total_bytes = total_lines = 0
    by_dir: dict[str, int] = {}
    for rel in paths:
        p = ROOT / rel
        size = p.stat().st_size
        n = _lines(p)
        rows.append((rel, _sha256(p), size, n))
        total_bytes += size
        total_lines += n
        top = rel.split("/")[0] if "/" in rel else "(root)"
        by_dir[top] = by_dir.get(top, 0) + 1

    manifest = FREEZE_DIR / f"{tag}-manifest.tsv"
    manifest.write_text(
        "# path\tsha256\tbytes\tlines\n"
        + "".join(f"{r}\t{h}\t{b}\t{l}\n" for r, h, b, l in rows),
        encoding="utf-8",
    )

    # 可复原快照（确定性 tar.gz）：先在内存打未压缩 tar，再单次压缩
    ARCHIVE_DIR.joinpath(tag).mkdir(parents=True, exist_ok=True)
    tgz = ARCHIVE_DIR / tag / f"zjnote-{tag}-src.tar.gz"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for rel, _h, _b, _l in rows:
            p = ROOT / rel
            data = p.read_bytes()
            ti = tarfile.TarInfo(name=f"zjnote-{tag}/{rel}")
            ti.size = len(data)
            tar.addfile(_tar_filter(ti), io.BytesIO(data))
    payload = raw.getvalue()
    if _has_gzip():
        st = subprocess.run(["gzip", "-9", "-n", "-c"], input=payload, capture_output=True)
        tgz.write_bytes(st.stdout if st.returncode == 0 else payload)
    else:
        import gzip
        tgz.write_bytes(gzip.compress(payload, 9, mtime=0))
    tgz_sha = _sha256(tgz)

    # 快照自检：能读回、条目数一致、首条目可解析（防"写出坏包还声称冻结成功"）
    try:
        with tarfile.open(tgz, "r:gz") as tar:
            names = tar.getnames()
        if len(names) != len(rows):
            print(f"❌ 快照自检失败：条目 {len(names)} ≠ 清单 {len(rows)}", file=sys.stderr)
            return 3
    except Exception as e:
        print(f"❌ 快照无法读回（{type(e).__name__}: {e}）", file=sys.stderr)
        return 3

    (ARCHIVE_DIR / tag / "MANIFEST.sha256").write_text(
        "".join(f"{h}  {r}\n" for r, h, _b, _l in rows), encoding="utf-8")

    summary = build_summary(tag, rows, by_dir, total_bytes, total_lines, tgz, tgz_sha)
    (FREEZE_DIR / f"{tag}-freeze.md").write_text(summary, encoding="utf-8")

    print(f"✅ 冻结完成: {tag}")
    print(f"   产品面文件 {len(rows)} 个 / {total_bytes/1024:.1f} KB / {total_lines} 行")
    print(f"   清单: {manifest.relative_to(ROOT)}")
    print(f"   快照: {tgz.relative_to(ROOT)}  sha256={tgz_sha[:16]}…")
    print(f"   摘要: {(FREEZE_DIR / f'{tag}-freeze.md').relative_to(ROOT)}")
    return 0


def _has_gzip() -> bool:
    from shutil import which
    return which("gzip") is not None


def build_summary(tag, rows, by_dir, total_bytes, total_lines, tgz, tgz_sha) -> str:
    py = [r for r in rows if r[0].endswith(".py")]
    py_lines = sum(r[3] for r in py)
    env = []
    try:
        env.append("Python " + sys.version.split()[0])
    except Exception:
        pass
    for bin_name in ("node", "git", "sqlite3"):
        from shutil import which
        w = which(bin_name)
        if w:
            try:
                v = subprocess.run([w, "--version"], capture_output=True, text=True).stdout.split()[0]
            except Exception:
                v = "?"
            env.append(f"{bin_name} {v}")
    dist = "\n".join(f"| `{k}` | {v} |" for k, v in sorted(by_dir.items(), key=lambda x: -x[1]))
    return f"""---
name: zjnote {tag} 冻结摘要
description: {tag} 架构基线快照（无 git 依赖；清单可复算、快照可复原）
metadata:
  type: reference
  updated: {datetime.now().strftime('%Y-%m-%d')}
  tag: {tag}
---

# zjnote {tag} · 冻结摘要

> 冻结对象：**当前架构的产品面**（脚本群 / 技能 / 文档 / 计划 / 记忆 / 需求原文 / 根级契约），
> **不含**语料（`papers/`、`new/`）与产物（`data/`、`index/`、`bib/`、`notes/surveys/`、`notes/reports/`）。
> 复原：`tar -xzf archive/{tag}/zjnote-{tag}-src.tar.gz -C <目标目录>`
> 校验：`python3 scripts/repo_tool.py verify --tag {tag}`

## 快照

| 项 | 值 |
|---|---|
| 文件名 | `archive/{tag}/zjnote-{tag}-src.tar.gz` |
| sha256 | `{tgz_sha}` |
| 体积 | {tgz.stat().st_size/1024:.1f} KB |
| 文件数 | {len(rows)} |
| 文本行数 | {total_lines} |
| 其中 Python | {len(py)} 个文件 / {py_lines} 行 |

## 目录分布

| 顶层目录 | 文件数 |
|---|---|
{dist}

## 生成环境

{chr(10).join('- ' + e for e in env) if env else '- （未采集）'}

## 说明

- 本摘要在其覆盖的文件集之外（`docs/freeze/` 被排除），故可自洽收录。
- 本库当前**未使用 git**；上 GitHub 后可用同一清单做首个 commit 的完整性校验。
"""


def cmd_verify(args) -> int:
    tag = args.tag
    manifest = FREEZE_DIR / f"{tag}-manifest.tsv"
    if not manifest.exists():
        print(f"❌ 清单不存在: {manifest}", file=sys.stderr)
        return 2
    drift, missing, extra = [], [], []
    expected: dict[str, tuple[str, int, int]] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            continue
        rel, sha, size, n = parts
        expected[rel] = (sha, int(size), int(n))
    current = set(collect_product_surface())
    for rel, (sha, _size, _n) in expected.items():
        p = ROOT / rel
        if not p.exists():
            missing.append(rel)
        elif _sha256(p) != sha:
            drift.append(rel)
    for rel in current - set(expected):
        extra.append(rel)
    ok = not (drift or missing or extra)
    print(f"{'✅' if ok else '⚠️'} verify {tag}: 一致 {len(expected)-len(drift)-len(missing)} / 漂移 {len(drift)} / 缺失 {len(missing)} / 新增 {len(extra)}")
    for label, items in (("漂移", drift), ("缺失", missing), ("新增", extra)):
        for i in items[:20]:
            print(f"   [{label}] {i}")
        if len(items) > 20:
            print(f"   [{label}] … 另有 {len(items)-20} 项")
    if not ok:
        print("提示：这是预期的——v1.0 开发会持续改动产品面；"
              "需要新基线时执行 freeze --tag <新版本>。")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# readiness
# ---------------------------------------------------------------------------

def _git_published_paths() -> set[str] | None:
    """**只有会被发布的文件**才算发布面（v1.34.0 / 第 33 轮·P5）。

    为什么改：就绪扫描原来扫**工作区**，于是 `memory/`、`notes/plans/` 这类
    `.gitignore` 排除掉的开发日志也会被报成"个人路径 4 处"——它们是本地笔记，
    根本不会进公开仓库。判错会让"发布前检查"这个动作失去意义。
    有 git 仓库时以 `git ls-files` 为准；没有仓库（尚未 init）则退回扫工作区。
    """
    import subprocess as _sp
    if not (ROOT / ".git").exists():
        return None
    try:
        out = _sp.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True,
                      timeout=60)
        if out.returncode != 0:
            return None
        return {x.strip() for x in out.stdout.splitlines() if x.strip()}
    except Exception:
        return None


def cmd_readiness(args) -> int:
    paths = collect_product_surface()
    published = _git_published_paths()
    if published is not None:
        # 发布面 = 工作区产品面 ∩ 会被提交的文件
        paths = [r for r in paths if r in published]
    secrets, personal, big = [], [], []
    agpl = []
    for rel in paths:
        # 语料/金标文本不是"产品面配置"，里面出现 sk- 形状的散文属正常文本（P3 实测假阳性）。
        if rel.startswith(("zjnote/gold/", "papers/", "notes/", "archive/")):
            continue
        p = ROOT / rel
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > MAX_FILE_BYTES:
            big.append((rel, size))
        if p.suffix.lower() in (".pdf", ".zip", ".png", ".jpg"):
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if RE_SECRET.search(txt):
            secrets.append(rel)
        if RE_PERSONAL_PATH.search(txt):
            personal.append(rel)
        for ln in txt.splitlines()[:4000]:
            if RE_AGPL_HINT.match(ln):
                agpl.append((rel, ln.strip()[:80]))
                break
    data_leak = [r for r in paths if r.startswith(FORBIDDEN_PREFIXES)
                 or r.lower().endswith(FORBIDDEN_SUFFIXES)]
    report = {
        "product_files": len(paths),
        "data_leak": data_leak,
        "secrets": secrets,
        "personal_paths": personal,
        "oversized": [{"path": r, "mb": round(s/1024/1024, 2)} for r, s in big],
        "agpl_hints": [{"path": r, "line": l} for r, l in agpl],
        "checks": {
            "四件套就位": all((ROOT / f).exists() for f in
                              ("LICENSE", ".gitignore", ".gitattributes", "CONTRIBUTING.md")),
            "上架文档": (ROOT / "docs/repo/github-readiness.md").exists(),
            "CI 模板": (ROOT / ".github/workflows/ci.yml").exists(),
        },
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"产品面文件: {len(paths)}")
        print(f"数据泄漏  : {'✅ 无' if not data_leak else '❌ ' + str(data_leak[:5])}")
        print(f"密钥泄漏  : {'✅ 无' if not secrets else '❌ ' + str(secrets[:5])}")
        print(f"个人路径  : {'✅ 无' if not personal else '⚠️ ' + str(personal[:5])}")
        print(f"超大文件  : {'✅ 无' if not big else '⚠️ ' + str([r for r, _ in big][:5])}")
        print(f"AGPL 提示 : {'✅ 无' if not agpl else '⚠️ ' + str([r for r, _ in agpl][:5])}")
        for k, v in report["checks"].items():
            print(f"{k:10}: {'✅' if v else '⏳ 待补'}")
    bad = bool(data_leak or secrets)
    return 2 if bad else 0


# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="zjnote 仓库治理工具（本地优先）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("freeze", help="生成冻结清单 + 可复原快照 + 摘要")
    f.add_argument("--tag", required=True, help="版本标签，如 v0.1")
    f.set_defaults(func=cmd_freeze)

    v = sub.add_parser("verify", help="用现有清单复算校验")
    v.add_argument("--tag", required=True)
    v.set_defaults(func=cmd_verify)

    r = sub.add_parser("readiness", help="上 GitHub 前的就绪扫描")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_readiness)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
