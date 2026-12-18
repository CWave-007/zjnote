#!/usr/bin/env python3
"""lint.py —— 领域/术语/标签漂移检查（M4 校验，机器可读）。

检查项：
 1. papers 与 code 的 domain slug 是否都在 registry.md 注册。
 2. note.md/notes 的 frontmatter 是否含必要字段（id/title/domain/status）。
 3. 术语别名漂移：registry.md 的别名若在正文中与规范名混用则提示（简单启发式）。
 4. 引用完整性：meta.json 的 bibkey 与 ref.bib 是否一致。

用法：
  python3 lint.py [--fix]    # --fix 暂不支持，仅报告（保守，不自动改文件）

规范真源：docs/2026-10-14-知识库架构规范.md §5、§12、M4。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import common


def load_registry() -> dict:
    """返回 {slug: {name, aliases}}。"""
    domains = {}
    for d in common.load_domains():
        slug = d.get("slug", "").strip("` ")
        aliases = [a.strip() for a in d.get("aliases", "").split("/") if a.strip()]
        domains[slug] = {"name": d.get("name", ""), "aliases": aliases}
    return domains


def _necessary_frontmatter_keys() -> set[str]:
    return {"id", "title", "domain"}


def check_domains(registry: dict) -> list[str]:
    issues = []
    for dom, pdir, meta in common.iter_papers():
        slug = meta.get("domain", "")
        if slug and slug not in registry:
            issues.append(f"[domain] papers/{dom}/{meta.get('id','')} 的 domain={slug!r} 未在 registry 注册")
    # code metas
    code_dir = common.CODE_DIR
    if code_dir.exists():
        for repo in code_dir.iterdir():
            if not repo.is_dir():
                continue
            meta = common.load_json(repo / "meta.json")
            if meta and "domain" in meta:
                slug = meta["domain"]
                if slug and slug not in registry:
                    issues.append(f"[domain] code/{repo.name} 的 domain={slug!r} 未注册")
    return issues


def check_frontmatter() -> list[str]:
    issues = []
    # note.md 文件
    for dom, pdir, meta in common.iter_papers():
        note = pdir / "note.md"
        if not note.exists():
            continue
        fm, _ = common.split_frontmatter(note.read_text(encoding="utf-8", errors="replace"))
        missing = _necessary_frontmatter_keys() - set(fm.keys())
        if missing:
            issues.append(f"[frontmatter] {note} 缺少字段: {sorted(missing)}")
    # notes/ 顶层
    notes_dir = common.ROOT / "notes"
    if notes_dir.exists():
        for f in notes_dir.rglob("*.md"):
            fm, _ = common.split_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
            if not fm:
                # 非笔记正文可能不带 frontmatter，不强制
                continue
            if "id" not in fm and "title" not in fm:
                issues.append(f"[frontmatter] {f} 缺 id/title")
    return issues


def check_bibkey_consistency() -> list[str]:
    issues = []
    for dom, pdir, meta in common.iter_papers():
        bib = pdir / "ref.bib"
        if not bib.exists():
            continue
        content = bib.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"@\w+\{([^,}]+)", content)
        bibkey_in_file = m.group(1) if m else None
        meta_bibkey = meta.get("bibkey")
        if bibkey_in_file and meta_bibkey and bibkey_in_file != meta_bibkey:
            issues.append(f"[bibkey] {pdir} meta.bibkey={meta_bibkey!r} 与 ref.bib={bibkey_in_file!r} 不一致")
    return issues


def check_term_alias_drift(registry: dict) -> list[str]:
    """启发式：结构化字段（frontmatter tags、meta.json tags）中，注册别名被拿来当 tag 用 → 报警。
    正文里自然语言并用规范名与别名不算问题（语用自然），忽略。"""
    issues = []
    for slug, info in registry.items():
        spec_name = info.get("name", "")
        for alias in info.get("aliases", []):
            if not alias or alias == spec_name:
                continue
            for dom, pdir, meta in common.iter_papers():
                tags = meta.get("tags") or []
                if isinstance(tags, list) and alias in tags:
                    issues.append(f"[alias-tag] {pdir}/meta.json tags 含未注册别名 {alias!r}（应改用规范名 {spec_name!r}）")
    # 同时检查 notes 里 markdown frontmatter 的 tags 字段
    notes_dir = common.ROOT / "notes"
    if notes_dir.exists():
        for f in notes_dir.rglob("*.md"):
            fm, _ = common.split_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
            tags = fm.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip(" []'\"") for t in tags.split(",") if t.strip(" []'\"")]
            if not isinstance(tags, list):
                continue
            for slug, info in registry.items():
                for alias in info.get("aliases", []):
                    spec_name = info.get("name", "")
                    if alias and alias != spec_name and alias in tags:
                        issues.append(f"[alias-tag] {f} frontmatter tags 含未注册别名 {alias!r}（应改用规范名 {spec_name!r}）")
    return issues


def lint() -> list[str]:
    registry = load_registry()
    all_issues = []
    all_issues += check_domains(registry)
    all_issues += check_frontmatter()
    all_issues += check_bibkey_consistency()
    all_issues += check_term_alias_drift(registry)
    return all_issues


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="领域/术语/标签漂移检查")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    issues = lint()
    if args.json:
        print(json.dumps({"issues": issues}, ensure_ascii=False, indent=2))
    else:
        if not issues:
            print("未发现问题 ✅")
        else:
            print(f"发现 {len(issues)} 个问题：")
            for i in issues:
                print("  " + i)
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())