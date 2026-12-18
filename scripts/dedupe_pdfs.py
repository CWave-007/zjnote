#!/usr/bin/env python3
"""dedupe_pdfs.py —— 同源重复入库（同 meta.source_pdf 多 meta）的冗余 PDF 清理。

策略（用户 2026-10-25 指令 2）：
- 每组按 source_pdf 聚类；同组内各 meta/note/chunks/索引/参考条目全部保留
  （允许一稿多域/多角色在库留存）；
- 每组内仅保留**一份** paper.pdf（作主件），其余条目的 paper.pdf 删除，并在该 meta
  的 `_sync.dup_pdf_removed` 落快照（原文件名/大小/md5 前 12 位/主件路径/日期），幂等可回放；
- 主件选择：优先已入库时间最早（added）、次选目录序最小（dc-network < model-perf < optical-interconnect）、
  再次 id 字典序——保证可复现；若主件当前无 paper.pdf 但有冗余件带 PDF，则把冗余 PDF 迁为主件（仍只保留一份）。
- 只删 papers/ 下冗余 PDF；源端 /mnt/*/Project_*/… 绝不触碰；dry-run 默认仅列计划。

用法：
  python3 dedupe_pdfs.py --dry-run
  python3 dedupe_pdfs.py --apply
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import sys
import time
from pathlib import Path

import common
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

REPORT = common.NOTES_DIR / "reports" / "dedupe_pdfs_2026-10-25.md"
DOM_ORDER = {"dc-network": 0, "model-perf": 1, "optical-interconnect": 2}


def collect_groups() -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    for dom, pdir, meta in common.iter_papers():
        sp = meta.get("source_pdf")
        if not sp:
            continue
        groups[sp].append({
            "dom": dom, "id": meta["id"], "pdir": pdir,
            "added": meta.get("added") or meta.get("_sync", {}).get("bib_updated") or "9999",
            "pdf": pdir / "paper.pdf",
        })
    return {k: v for k, v in groups.items() if len(v) > 1}


def pick_primary(items: list[dict]) -> dict:
    """已入库时间最早 > 域序 > id 字典序（可复现）。"""
    return sorted(items, key=lambda x: (
        x["added"], DOM_ORDER.get(x["dom"], 9), x["id"]))[0]


def md5_head(p: Path, n: int = 12) -> str:
    if not p.exists():
        return ""
    h = hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:n]


def plan() -> list[dict]:
    rows = []
    for sp, items in sorted(collect_groups().items()):
        primary = pick_primary(items)
        # 主件无 pdf 而别的候选有 → 让首个带 PDF 的成员临时提供 PDF 路径供迁移
        donor = next((x for x in items if x["pdf"].exists()), None)
        if not primary["pdf"].exists() and donor:
            primary = donor if donor is not primary else primary
        for x in items:
            rows.append({
                "group": sp, "dom": x["dom"], "id": x["id"],
                "role": "primary" if x is primary else "dup",
                "pdf_exists": x["pdf"].exists(),
                "pdf": str(x["pdf"]),
                "size": x["pdf"].stat().st_size if x["pdf"].exists() else 0,
            })
    return rows


def apply(rows: list[dict]) -> dict:
    removed = 0
    prim_of: dict[str, str] = {}   # group -> "dom/id"
    prim_no_pdf = 0

    # 预扫描：取主件定位；如主件无 pdf 而该组内有带 pdf 的冗余成员，则把该冗余件标 ``keep-donor``
    prim_map: dict[str, dict] = {}
    for x in rows:
        if x["role"] == "primary":
            prim_map[x["group"]] = x

    # 第一遍：主件缺 pdf 的组，找 donor（带 pdf 的第一个冗余成员）
    donor_of: dict[str, dict] = {}
    for g, prim in prim_map.items():
        if not prim["pdf_exists"]:
            cands = [x for x in rows if x["group"] == g and x["role"] == "dup" and x["pdf_exists"]]
            if cands:
                donor_of[g] = cands[0]

    for x in rows:
        p = Path(x["pdf"])
        if x["role"] == "dup":
            if x["pdf_exists"]:
                donor = donor_of.get(x["group"])
                if donor and donor["id"] == x["id"] and donor["dom"] == x["dom"]:
                    # 该成员是主件缺 pdf 的实际供体：不删，保留物理文件
                    continue
                meta = common.load_json(p.parent / "meta.json") or {}
                prim = prim_map[x["group"]]
                meta.setdefault("_sync", {})["dup_pdf_removed"] = {
                    "removed_file": "paper.pdf",
                    "size": x["size"], "md5_head": md5_head(p),
                    "primary_paper": f"{prim['dom']}/{prim['id']}",
                    "at": time.strftime("%Y-%m-%d"),
                }
                common.save_json(p.parent / "meta.json", meta)
                p.unlink()
                removed += 1
    for x in rows:
        if x["role"] == "primary" and not x["pdf_exists"]:
            prim_no_pdf += 1
    return {"removed": removed, "prim_no_pdf": prim_no_pdf}


def render(rows: list[dict], stats: dict, applied: bool) -> str:
    lines = [
        "# 同源重复入库 PDF 去冗报告",
        f"- 更新时间: {time.strftime('%Y-%m-%d %H:%M')}",
        f"- 模式: {'APPLY' if applied else 'DRY-RUN'}",
        f"- 重复组: {len(set(x['group'] for x in rows))}；涉及条目 {len(rows)}",
        f"- 删除冗余 paper.pdf: **{stats.get('removed', 0)}** 个；主件仍缺 PDF 的组: {stats.get('prim_no_pdf', 0)}",
        "",
        "| 主件 | 冗余件（paper.pdf 删除，meta/note/chunks 全保留） |",
        "|---|---|",
    ]
    by_group = collections.defaultdict(list)
    for x in rows:
        by_group[x["group"]].append(x)
    for g, xs in by_group.items():
        prim = next((x for x in xs if x["role"] == "primary"), None)
        dups = [f"{x['dom']}/{x['id']}" + ("（无 pdf）" if not x['pdf_exists'] else "") for x in xs if x["role"] == "dup"]
        lines.append(f"| {prim['dom']}/{prim['id']} | {'<br>'.join(dups)} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    _guard.gate_write("dedupe_pdfs", write=args.apply, allow_real=args.allow_real)
    rows = plan()
    # 标记主件 id 到 dupe 快照
    prim_map = { (x["group"]): (x["dom"], x["id"]) for x in rows if x["role"] == "primary" }
    if args.apply:
        stats = apply(rows)
    else:
        stats = {"removed": sum(1 for x in rows if x["role"] == "dup" and x["pdf_exists"]),
                 "prim_no_pdf": sum(1 for x in rows if x["role"] == "primary" and not x["pdf_exists"])}
    REPORT.write_text(render(rows, stats, bool(args.apply)), encoding="utf-8")
    print(("APPLIED " if args.apply else "DRY ") +
          f"dup={stats['removed']} 删除, 主件缺PDF={stats['prim_no_pdf']}, 报告={REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
