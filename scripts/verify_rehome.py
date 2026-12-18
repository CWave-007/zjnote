#!/usr/bin/env python3
"""V-M1..V-M7：迁移不变量自检（v1.19.0，R18-⑤）。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import files as F          # noqa: E402

OLD = ("dc-network", "model-perf", "optical-interconnect")


def main() -> int:
    s = load_settings()
    dbp = Path(s.data_dir) / "index.sqlite"
    conn = sqlite3.connect(str(dbp))
    conn.row_factory = sqlite3.Row
    docs = conn.execute("SELECT * FROM documents").fetchall()
    ids = {r["doc_id"] for r in docs}
    out: dict = {"V-M1": {}, "V-M2": {}, "V-M3": {}, "V-M4": {}, "V-M5": {}, "V-M6": {}}
    # V-M1 可解析
    miss_dir = [r["doc_id"] for r in docs
                if not (Path(s.papers_dir) / r["domain"] / r["paper_id"]).is_dir()]
    miss_meta = [r["doc_id"] for r in docs
                 if not (Path(s.papers_dir) / r["domain"] / r["paper_id"] / "meta.json").exists()]
    miss_pdf = [r["doc_id"] for r in docs if r["pdf_path"] and not Path(r["pdf_path"]).exists()]
    out["V-M1"] = {"docs": len(docs), "missing_dir": len(miss_dir),
                   "missing_meta": len(miss_meta), "missing_pdf": len(miss_pdf)}
    # V-M2 目录层
    tops = sorted(p.name for p in Path(s.papers_dir).iterdir() if p.is_dir())
    bad_tops = [t for t in tops if t in OLD]
    out["V-M2"] = {"top_dirs": len(tops), "old_dirs_left": bad_tops,
                   "nested_dirs": len([p for p in Path(s.papers_dir).iterdir()
                                       if p.is_dir() and any(x.is_dir() for x in p.iterdir())])}
    # V-M3 行数一致（与冷备对照：documents 差 16 = 去重）
    bk = ROOT / "archive" / "v1.19.0-backup" / "index-before.sqlite"
    if bk.exists():
        b = sqlite3.connect(f"file:{bk}?mode=ro", uri=True)
        before = {t: b.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("documents", "chunks", "page_layout", "page_tables", "doc_tax",
                            "collection_docs")}
        b.close()
        after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
        out["V-M3"] = {"before": before, "after": after,
                       "documents_delta": after["documents"] - before["documents"]}
    # V-M4 绝对路径
    bad_pdf = [r["doc_id"] for r in docs if any(f"/papers/{o}/" in (r["pdf_path"] or "")
                                                for o in OLD)]
    n_bad_chunk = conn.execute(
        "SELECT COUNT(*) FROM chunks WHERE " + " OR ".join(
            [f"source_path LIKE '%/papers/{o}/%'" for o in OLD])).fetchone()[0]
    out["V-M4"] = {"docs_bad_pdf_path": len(bad_pdf), "chunks_bad_source_path": n_bad_chunk}
    # V-M5 缓存 1:1
    tr = sorted(p.name for p in (Path(s.data_dir) / "translations").iterdir() if p.is_dir())
    fg = sorted(p.name for p in (Path(s.data_dir) / "figures").iterdir() if p.is_dir())
    tr_ok = sum(1 for n in tr if n.replace("__", "/") in ids)
    side_bad = 0
    side_n = 0
    for sd in (Path(s.data_dir) / "figures").glob("*/p*.zh.json"):
        try:
            d = json.loads(sd.read_text(encoding="utf-8"))
        except Exception:
            continue
        did = str(d.get("doc_id") or "")
        if did:
            side_n += 1
            if did not in ids:
                side_bad += 1
    out["V-M5"] = {"translation_dirs": len(tr), "translation_dirs_ok": tr_ok,
                   "figure_dirs": len(fg), "sidecars": side_n, "sidecar_bad_doc": side_bad}
    # V-M6 索引完整性（chunks/page_layout 的 doc_id 必须都在 documents 里）
    orphan_chunks = conn.execute(
        "SELECT COUNT(DISTINCT doc_id) FROM chunks WHERE doc_id NOT IN"
        " (SELECT doc_id FROM documents)").fetchone()[0]
    orphan_pages = conn.execute(
        "SELECT COUNT(DISTINCT doc_id) FROM page_layout WHERE doc_id NOT IN"
        " (SELECT doc_id FROM documents)").fetchone()[0]
    out["V-M6"] = {"orphan_chunks_docs": orphan_chunks, "orphan_page_docs": orphan_pages}
    conn.close()

    # V-M7 端到端：3 篇（有图 / 单栏 / 多页）走 5 个核心函数
    picks = []
    for want in ("2609.30998", "2610.02240", "2603.03736"):
        for r in docs:
            if r["paper_id"] == want:
                picks.append(r["doc_id"])
                break
    e2e = []
    from zjnote.reading import layout, figures
    for did in picks:
        item = {"doc_id": did}
        try:
            pb = layout.page_blocks(s, did, 1)
            item["blocks"] = len(pb.get("blocks") or [])
        except Exception as e:
            item["blocks_error"] = f"{type(e).__name__}"
        try:
            item["regions"] = len(figures.detect_regions(s, did, 3))
        except Exception as e:
            item["regions_error"] = f"{type(e).__name__}"
        try:
            from zjnote.core import cite
            item["cite"] = len(cite.render_one(s, did, "gbt7714"))
        except Exception as e:
            item["cite_error"] = f"{type(e).__name__}"
        e2e.append(item)
    out["V-M7"] = {"items": e2e}
    fails = []
    if out["V-M1"]["missing_dir"] or out["V-M1"]["missing_meta"] or out["V-M1"]["missing_pdf"]:
        fails.append("V-M1")
    if out["V-M2"]["old_dirs_left"]:
        fails.append("V-M2")
    if out["V-M4"]["docs_bad_pdf_path"] or out["V-M4"]["chunks_bad_source_path"]:
        fails.append("V-M4")
    if out["V-M5"]["sidecar_bad_doc"] or out["V-M5"]["translation_dirs_ok"] != len(tr):
        fails.append("V-M5")
    if out["V-M6"]["orphan_chunks_docs"] or out["V-M6"]["orphan_page_docs"]:
        fails.append("V-M6")
    for it in e2e:
        if not it.get("blocks") or it.get("cite", 0) < 20:
            fails.append(f"V-M7:{it['doc_id']}")
    print(json.dumps(out, ensure_ascii=False, indent=1)[:2600])
    print("VERIFY", "PASS" if not fails else f"FAIL {fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
