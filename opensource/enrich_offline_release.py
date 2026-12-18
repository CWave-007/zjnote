#!/usr/bin/env python3
"""v1.53.0：把离线包整理成正式发布包（**用户文档 allowlist** + 9 个独立功能模块 + 干净版本信息）。

用户包只留面向用户的信息（README / 介绍 HTML / 使用说明 / 离线安装指南 / 功能模块索引 /
许可与第三方声明 / modules README）；验收报告、用户场景矩阵、架构一页纸、主脉络、发布说明、
SECURITY/CONTRIBUTING/规范/冻结记录一律不随包（留仓库内部）。

用法：
  python3 opensource/enrich_offline_release.py --pkg /mnt/e/zjnote-v1.52.0-offline --version 1.52.0
随后重新打 zip（build_offline.py --verify 仍可通过；MANIFEST 会重新覆盖全部文件）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _update_manifest(pkg: Path, version: str) -> int:
    man = pkg / "MANIFEST.md"
    old = man.read_text(encoding="utf-8") if man.is_file() else ""
    lines = old.splitlines()
    try:
        idx = next(i for i, l in enumerate(lines) if l.strip() == "| 路径 | 字节 | sha256 |")
        head = [l for l in lines[:idx] if not l.startswith("- 文件数：") and not l.startswith("- 总大小：")]
    except StopIteration:
        head = [f"# MANIFEST — zjnote v{version} offline (win_amd64)", "",
                f"- 生成时间：{time.strftime('%Y-%m-%dT%H:%M:%S')}", "",
                f"- 主仓版本：{version}", "", "## 文件 sha256", ""]
    files = []
    for p in sorted(pkg.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.md":
            b = p.read_bytes()
            files.append((p.relative_to(pkg).as_posix(), len(b), hashlib.sha256(b).hexdigest()))
    head.insert(6, f"- 文件数：{len(files)}　总大小：{sum(x[1] for x in files) / 1024 / 1024:.1f} MB")
    out = head + ["", "| 路径 | 字节 | sha256 |", "|---|---|---|"]
    out += [f"| {r} | {n} | {h} |" for r, n, h in files]
    man.write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(files)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pkg", required=True)
    ap.add_argument("--version", required=True)
    a = ap.parse_args(argv)
    pkg = Path(a.pkg)
    if not pkg.is_dir():
        raise SystemExit(f"包目录不存在：{pkg}")
    ver = a.version
    # 1) 清理不适合发布包的开发/内部文件（用户包只留用户信息）
    for fn in ("AGENTS.md", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md"):
        try:
            (pkg / fn).unlink()
        except FileNotFoundError:
            pass
    for old in list(pkg.glob("RELEASE-NOTES-*.md")):
        try:
            old.unlink()
        except OSError:
            pass
    # 2) 用户文档 allowlist：只复制面向用户的 4 份（README 在包根由 build 放入）
    docs_dir = pkg / "docs"
    if docs_dir.exists():
        shutil.rmtree(docs_dir)
    docs_dir.mkdir()
    def _doc(stem: str) -> Path | None:
        hits = sorted((ROOT / "docs").glob(f"*-v{ver}-{stem}.md"))
        return hits[-1] if hits else None
    docmap = {}
    intro = ROOT / "docs/user/architecture.html"
    if intro.is_file():
        docmap[intro] = "介绍-总体架构与数据流.html"
    manual = ROOT / "docs/user/manual.html"
    if manual.is_file():
        docmap[manual] = "manual/zjnote-使用说明.html"
    for stem, name in (("离线安装指南", "离线安装指南.md"),
                       ("功能模块索引", "功能模块索引.md")):
        p0 = _doc(stem)
        if p0:
            docmap[p0] = name
    facts = ROOT / "docs/facts.json"
    if facts.is_file():
        docmap[facts] = "facts.json"
    for src, name in docmap.items():
        dst = docs_dir / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    # 3) 9 个独立功能模块（含各自 README/LICENSE/NOTICE/tests）
    mods = pkg / "modules"
    if mods.exists():
        shutil.rmtree(mods)
    mods.mkdir()
    for d in sorted((ROOT / "opensource/repos").glob("labs-*")):
        shutil.copytree(d, mods / d.name)
    mods_readme = ROOT / "opensource/release-modules-README.md"
    if mods_readme.is_file():
        shutil.copy2(mods_readme, mods / "README.md")
    n = _update_manifest(pkg, ver)
    print(f"✓ 发布包已整理：{pkg}（{n} 个文件；docs/modules/RELEASE-NOTES 就位）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
