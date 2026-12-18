#!/usr/bin/env python3
"""把 `documents` 行按 `meta.json` 重新同步（v1.19.0，R18-④/⑤ 收口）。

为什么需要：`venue/doi/year/meta_json` 有两条写入路径（`published` 升级、`fix-meta`、
手工改 meta），历史上出现过"meta.json 改了、索引没跟上"的错位（第 9 轮实测 5 处）：
`meta.venue=ACM/IEEE DAC` 而 `documents.venue='arXiv'` —— 列表页显示预印本、引用却是会议。

用法：
  python3 scripts/sync_index_from_meta.py           # dry-run
  python3 scripts/sync_index_from_meta.py --apply
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import store               # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("sync_index_from_meta", write=apply_, allow_real=allow_real)
    s = load_settings()
    papers = Path(s.papers_dir)
    conn = store.connect(s, readonly=not apply_)  # dry-run 只读打开
    diff = {"venue": 0, "doi": 0, "year": 0, "title": 0, "meta_json": 0, "docs": 0}
    samples: list[dict] = []
    try:
        for r in conn.execute("SELECT doc_id, domain, paper_id, venue, doi, year, meta_json,"
                              " title FROM documents").fetchall():
            diff["docs"] += 1
            mp = papers / r["domain"] / r["paper_id"] / "meta.json"
            if not mp.exists():
                continue
            try:
                m = json.loads(mp.read_text(encoding="utf-8", errors="replace") or "{}")
            except Exception:
                continue
            want = {
                "venue": (m.get("venue") or "").strip(),
                "doi": (m.get("doi") or "").strip(),
                "year": m.get("year") or None,
                "title": m.get("title") or "",
                "meta_json": json.dumps(m, ensure_ascii=False),
            }
            sets, args, changed = [], [], []
            for col in ("venue", "doi", "year", "title"):
                cur = r[col]
                if isinstance(cur, str):
                    cur = cur.strip()
                if col == "year":                    # 列是 INTEGER，meta 里可能是字符串
                    cur = str(cur) if cur not in (None, "") else ""
                    wv = str(want[col] or "")
                    if cur == wv:
                        continue
                    sets.append("year=?")
                    args.append(int(want[col]) if str(want[col]).isdigit() else None)
                    diff["year"] += 1
                    changed.append("year")
                    continue
                if (cur or None) != (want[col] or None):
                    sets.append(f"{col}=?")
                    args.append(want[col])
                    diff[col] += 1
                    changed.append(col)
            # meta_json 只比**语义**（历史写入缩进/键序不同，不做无意义的重写）
            try:
                cur_m = json.loads(r["meta_json"] or "{}")
            except Exception:
                cur_m = None
            if cur_m != m:
                sets.append("meta_json=?")
                args.append(want["meta_json"])
                diff["meta_json"] += 1
                changed.append("meta_json")
            if not sets:
                continue
            if len(samples) < 6:
                samples.append({"doc_id": r["doc_id"], "cols": changed,
                                "venue_was": (r["venue"] or "")[:30],
                                "venue_now": want["venue"][:40]})
            if apply_:
                conn.execute(f"UPDATE documents SET {', '.join(sets)} WHERE doc_id=?",
                             (*args, r["doc_id"]))
        if apply_:
            conn.commit()
    finally:
        conn.close()
    print(json.dumps({"applied": apply_, **diff, "samples": samples},
                     ensure_ascii=False, indent=1)[:1800])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
