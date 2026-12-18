#!/usr/bin/env python3
"""zotero_sync.py —— Zotero 本地 API → meta.json 书目字段回填（可选增强）。

按 §6.1 字段所有权：只覆盖 Zotero 属主字段（title/authors/year/venue/doi/arxiv/bibkey），
绝不触碰策展字段（status/rating/tags/domain/related/code_url/notes）。

无 Zotero 运行时优雅降级：打印提示并退出 0（§7 最小可用集）。

用法：
  python3 zotero_sync.py --endpoint http://localhost:23119/api/
  python3 zotero_sync.py --dry-run          # 只打印将要同步的内容

规范真源：docs/2026-10-14-知识库架构规范.md §7、§6.1。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import common

# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

DEFAULT_ENDPOINT = "http://localhost:23119/api/"


def ping_zotero(endpoint: str, timeout: int = 3) -> bool:
    """探测本地 Zotero API 是否可用。"""
    url = endpoint.rstrip("/") + "/users/0/collections"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "LibraryKB/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def fetch_zotero_items(endpoint: str, timeout: int = 15) -> list[dict]:
    """拉取库内条目（简化：只取 top items 的 keys 与书目字段）。"""
    url = endpoint.rstrip("/") + "/users/0/items/top?limit=100"
    req = urllib.request.Request(url, headers={"User-Agent": "LibraryKB/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def sync(dry_run: bool = False, endpoint: str = DEFAULT_ENDPOINT) -> dict:
    """执行同步，返回统计。无 Zotero 时返回 {'available': False}。"""
    if not ping_zotero(endpoint):
        return {"available": False, "note": "Zotero 本地 API 不可用，跳过（最小可用集）"}

    try:
        items = fetch_zotero_items(endpoint)
    except Exception as e:
        return {"available": True, "error": str(e)}

    updated = 0
    # 按 DOI 匹配本地 meta.json；此处仅演示字段回填逻辑（无本地 key 映射时少做）
    by_doi = {}
    for it in items:
        data = it.get("data", {})
        doi = data.get("DOI")
        if doi:
            by_doi[doi.lower()] = data

    for dom, pdir, meta in common.iter_papers():
        doi = (meta.get("doi") or "").lower()
        if not doi or doi not in by_doi:
            continue
        z = by_doi[doi]
        patch = {
            "title": z.get("title", meta.get("title")),
            "authors": [_creator_name(c) for c in z.get("creators", []) if _creator_name(c)],
            "year": _parse_year(z.get("date")),
            "venue": z.get("publicationTitle") or meta.get("venue", ""),
            "doi": z.get("DOI", meta.get("doi")),
        }
        # 只写属主字段，不触策展字段
        for k in ("title", "authors", "year", "venue", "doi"):
            meta[k] = patch[k]
        if not dry_run:
            common.save_json(pdir / "meta.json", meta)
        updated += 1

    return {"available": True, "updated": updated, "dry_run": dry_run}


def _creator_name(c: dict) -> str:
    fam = c.get("lastName") or ""
    giv = c.get("firstName") or ""
    return f"{giv} {fam}".strip()


def _parse_year(date: str) -> int:
    if not date:
        return 0
    m = __import__("re").search(r"(\d{4})", date)
    return int(m.group(1)) if m else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Zotero 本地 API 同步（可选）")
    p.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    p.add_argument("--dry-run", action="store_true", help="只打印不写盘（默认行为）")
    _guard.add_apply(p)
    _guard.add_allow_real(p)
    args = p.parse_args(argv)

    # P1-9b：改为**默认 dry-run**（旧版本默认写盘）；--apply 才写，写真实库还要 --allow-real
    apply_ = _guard.resolve_write(args)
    _guard.gate_write("zotero_sync", write=apply_, allow_real=args.allow_real)
    result = sync(dry_run=not apply_, endpoint=args.endpoint)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())