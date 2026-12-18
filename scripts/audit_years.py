#!/usr/bin/env python3
"""v1.51.0：年份一致性审计（只读）。meta.year / arXiv 年 / documents.year 三方对齐。"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from zjnote.config import load_settings  # noqa: E402
from zjnote.ingest.year import normalize_year, arxiv_year  # noqa: E402
from zjnote.ingest.enrich import page1_text  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    s = load_settings()
    rows = []
    invalid = []
    missing = []
    sources = {}
    for mp in sorted(Path(s.papers_dir).rglob("meta.json")):
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc_id = f"{mp.parent.parent.name}/{mp.parent.name}"
        norm = normalize_year(meta)
        # 非 arXiv 论文没有编号年份；冲突/缺值时才读首页文本（本地证据，不猜）。
        if norm.get("conflict") or norm.get("year") is None:
            try:
                norm = normalize_year(meta, pdf_text=page1_text(s, doc_id))
            except Exception:
                pass
        if norm.get("year") is None:
            missing.append({"doc": doc_id, "arxiv": meta.get("arxiv"),
                            "venue": meta.get("venue")})
        sources[str(norm.get("source") or "none")] = sources.get(str(norm.get("source") or "none"), 0) + 1
        if norm.get("invalid_arxiv"):
            invalid.append({"doc": doc_id, "arxiv": meta.get("arxiv"),
                            "year": meta.get("year")})
        if norm.get("conflict") or (norm.get("arxiv_year") is not None
                                    and meta.get("year") not in (None, "", norm["arxiv_year"])
                                    and abs(int(meta["year"]) - norm["arxiv_year"]) > 1):
            rows.append({"doc": doc_id, "meta_year": meta.get("year"),
                         "arxiv": meta.get("arxiv"), "arxiv_year": norm.get("arxiv_year"),
                         "suggest": norm.get("year"), "conflict": norm.get("conflict")})
    # DB 与 meta 对齐（只读）
    mism = []
    bibm = []
    try:
        conn = sqlite3.connect(str(s.db_path)); conn.row_factory = sqlite3.Row
        for r in conn.execute("SELECT doc_id, year FROM documents"):
            d, pid = str(r["doc_id"]).split("/", 1)
            mp = Path(s.papers_dir) / d / pid / "meta.json"
            if not mp.is_file():
                continue
            meta = json.loads(mp.read_text(encoding="utf-8"))
            y = meta.get("year")
            if str(y if y is not None else "") != str(r["year"] if r["year"] is not None else ""):
                mism.append({"doc": r["doc_id"], "db": r["year"], "meta": y})
            _bk = str(meta.get("bibkey") or "")
            _bm = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", _bk)
            if _bm and y is not None and str(y).isdigit() and int(_bm.group(1)) != int(y):
                bibm.append({"doc": r["doc_id"], "year": y, "bibkey": _bk})
        conn.close()
    except Exception as e:  # noqa: BLE001
        mism.append({"error": f"{type(e).__name__}: {e}"})
    out = {"gate": "G-YEARS", "ok": not rows and not invalid and not mism and not bibm,
           "conflicts": rows, "invalid_arxiv": invalid, "missing_year": missing,
           "bibkey_year_mismatch": bibm, "source_counts": sources, "db_meta_mismatch": mism}
    print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else
          f"years: conflicts={len(rows)} invalid_arxiv={len(invalid)} "
          f"missing={len(missing)} bibkey_year_mismatch={len(bibm)} db_mismatch={len(mism)}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
