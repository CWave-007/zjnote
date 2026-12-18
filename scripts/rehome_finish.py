#!/usr/bin/env python3
"""迁移收尾：处理"重复副本 / 漏项"并做 V-M 自检（v1.19.0，R18-⑤）。

背景：`plan()` 对 16 组重复副本只标记 `action=drop`，没有写进映射表（避免与 keeper 撞号），
所以 `apply/db` 不处理它们 → 迁移后 `papers/dc-network` 与 16 条旧 doc_id 仍在。
本脚本：① 若目标目录已存在（=keeper 已迁移）→ 目录移到 data/duplicates/、DB 行删除；
        ② 若目标不存在 → 按正常迁移搬过去并改 DB 行。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.ingest import classify as clf       # noqa: E402
from zjnote.ingest import rehome as RH          # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

OLD = ("dc-network", "model-perf", "optical-interconnect")


def main() -> int:
    if "--help" in sys.argv or "-h" in sys.argv:
        print((__doc__ or "").strip())
        print("\n用法: python3 scripts/rehome_finish.py [--apply] [--allow-real]   （默认 dry-run；--allow-real 才允许写真实库）")
        return 0
    # P1-9b：默认 dry-run（只打印计划）；--apply 才落盘，写真实库还要 --allow-real
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("rehome_finish", write=apply_, allow_real=allow_real)
    s = load_settings()
    conn = _guard.sqlite_rw(Path(s.data_dir) / "index.sqlite", script="rehome_finish",
                            write=apply_, allow_real=allow_real)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT doc_id, domain, paper_id, pdf_path, note_path FROM documents").fetchall()
    tax = clf.load_tax(s)
    left = [r for r in rows if r["domain"] in OLD]
    print(f"待收尾 {len(left)} 篇", flush=True)
    dup_root = Path(s.data_dir) / "duplicates"
    moved_dup = migrated = 0
    for r in left:
        old_id = r["doc_id"]
        row = tax.get(old_id) or {}
        slug = str(row.get("topic") or row.get("field") or "unclassified")
        new_id = f"{slug}/{r['paper_id']}"
        src = Path(s.papers_dir) / r["domain"] / r["paper_id"]
        dst = Path(s.papers_dir) / slug / r["paper_id"]
        if dst.exists():
            # keeper 已在 → 这是重复副本：移出 papers/，删 DB 行
            tgt = dup_root / r["domain"] / r["paper_id"]
            if apply_:
                tgt.parent.mkdir(parents=True, exist_ok=True)
                if src.exists():
                    os.rename(src, tgt)
                marks = (old_id,)
                for t in ("documents", "chunks", "page_layout", "page_tables", "doc_tax",
                          "collection_docs", "notes"):
                    try:
                        conn.execute(f"DELETE FROM {t} WHERE doc_id=?", marks)
                    except Exception:
                        pass
            moved_dup += 1
            print(f"  dup  {old_id} → data/duplicates/{r['domain']}/", flush=True)
        else:
            if apply_:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.exists():
                    os.rename(src, dst)
                pdf = (r["pdf_path"] or "").replace(f"/papers/{r['domain']}/", f"/papers/{slug}/")
                note = (r["note_path"] or "").replace(f"/papers/{r['domain']}/", f"/papers/{slug}/")
                conn.execute("UPDATE documents SET doc_id=?, domain=?, paper_id=?, pdf_path=?,"
                             " note_path=? WHERE doc_id=?",
                             (new_id, slug, r["paper_id"], pdf, note, old_id))
                for t in ("chunks", "page_layout", "page_tables", "doc_tax",
                          "collection_docs", "notes"):
                    try:
                        conn.execute(f"UPDATE {t} SET doc_id=? WHERE doc_id=?", (new_id, old_id))
                    except Exception:
                        pass
                conn.execute("UPDATE chunks SET source_path=REPLACE(source_path, ?, ?)"
                             " WHERE doc_id=?", (f"/papers/{r['domain']}/", f"/papers/{slug}/",
                                                 new_id))
            migrated += 1
            print(f"  move {old_id} → {new_id}", flush=True)
    if apply_:
        conn.commit()
    # 收尾：meta.json 的 domain + 空目录清理
    for d in [Path(s.papers_dir) / dom for dom in OLD]:
        if apply_ and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    n_meta = 0
    for mp in Path(s.papers_dir).rglob("meta.json"):
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        dom = mp.parent.parent.name
        if meta.get("domain") != dom:
            meta["domain"] = dom
            if apply_:
                mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            n_meta += 1
    rows2 = conn.execute("SELECT doc_id, domain, paper_id, pdf_path FROM documents").fetchall()
    bad_dir = [x["doc_id"] for x in rows2
               if not (Path(s.papers_dir) / x["domain"] / x["paper_id"]).is_dir()]
    bad_pdf = [x["doc_id"] for x in rows2 if x["pdf_path"] and not Path(x["pdf_path"]).exists()]
    old_left = [x["doc_id"] for x in rows2 if x["domain"] in OLD]
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("documents", "chunks", "page_layout", "page_tables", "doc_tax",
                        "collection_docs")}
    conn.close()
    out = {"applied": apply_, "docs": len(rows2), "migrated_leftover": migrated, "deduped": moved_dup,
           "meta_domain_fixed": n_meta, "missing_dir": len(bad_dir),
           "missing_pdf": len(bad_pdf), "old_domain_left": len(old_left),
           "counts": counts}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if not apply_:
        print(f"[dry-run] 将迁移 {migrated} 篇、去重 {moved_dup} 篇、回填 meta.domain {n_meta} 篇；"
              f"加 --apply（写真实库还要 --allow-real）才落盘")
        return 0
    ok = not bad_dir and not old_left and not bad_pdf
    print("FINISH", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
