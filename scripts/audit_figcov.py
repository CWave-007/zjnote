#!/usr/bin/env python3
"""图覆盖审计（第十七轮 v1.18.0 取证脚本，只读）。

回答"为什么只有用户视觉发现时才修图"：在**全库随机抽样**里统计
「有真题注（role=caption 且以 Figure/Fig. N 开头）但零图卡」的页占比。

同时落一份逐页快照 `data/audit_figcov_pages.jsonl`，便于二次分析不再重跑 PDF。

用法：python3 scripts/audit_figcov.py [样本页数] [随机种子] [--reuse]
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings            # noqa: E402
from zjnote.reading import layout                  # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

CAP = re.compile(r"^\s*(?:Figure|Fig\.?)\s*(\d{1,3})\b", re.I)
SNAP = _guard.qa_dir("audit_figcov_pages.jsonl")  # P1-9b：跟随 ZJNOTE_HOME


def collect(n: int, seed: int) -> list[dict]:
    s = load_settings()
    conn = _guard.sqlite_ro(s.data_dir / "index.sqlite")
    conn.row_factory = sqlite3.Row
    pages = conn.execute(
        "SELECT doc_id, page FROM page_layout WHERE lv>=21 ORDER BY doc_id, page").fetchall()
    rnd = random.Random(seed)
    sample = rnd.sample(pages, min(n, len(pages)))
    recs: list[dict] = []
    for r in sample:
        did, pg = r["doc_id"], int(r["page"])
        try:
            pb = layout.page_blocks(s, did, pg, write=False)  # P1-9b：只读审计零落盘
        except Exception as e:                              # noqa: BLE001
            recs.append({"doc_id": did, "page": pg, "error": str(e)[:100]})
            continue
        blocks = pb.get("blocks") or []
        recs.append({
            "doc_id": did, "page": pg,
            "blocks": [{"role": b.get("role") or "", "unit": b.get("unit") or "",
                        "text": (b.get("text") or "")[:160],
                        "rect": [round(float((b.get("rect") or {}).get(k) or 0), 3)
                                 for k in ("x0", "y0", "x1", "y1")]}
                       for b in blocks],
        })
    return recs


def analyze(recs: list[dict]) -> dict:
    tot = cap_pages = bound = 0
    miss: list[dict] = []
    units = 0
    for r in recs:
        if "error" in r:
            continue
        blocks = r["blocks"]
        tot += 1
        figs = [b for b in blocks if b["unit"] == "figure"]
        units += len(figs)
        caps = [b for b in blocks if b["role"] == "caption" and CAP.match(b["text"].strip())]
        if not caps:
            continue
        cap_pages += 1
        if figs:
            bound += 1
        else:
            miss.append({"doc_id": r["doc_id"], "page": r["page"],
                         "caps": [c["text"].strip()[:64] for c in caps],
                         "n_table": sum(1 for b in blocks if b["role"] == "table"),
                         "roles": sorted({b["role"] or "?" for b in blocks})})
    return {"sampled_pages": tot, "pages_with_caption": cap_pages,
            "pages_caption_bound": bound, "pages_caption_missing": cap_pages - bound,
            "miss_rate": round((cap_pages - bound) / cap_pages, 4) if cap_pages else 0.0,
            "fig_units": units, "units_per_caption_page": round(units / cap_pages, 2) if cap_pages else 0,
            "role_hist": dict(Counter(b["role"] for r in recs if "error" not in r
                                      for b in r["blocks"]).most_common()),
            "missing": miss}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    reuse = "--reuse" in sys.argv
    n = int(args[0]) if args else 200
    seed = int(args[1]) if len(args) > 1 else 20261104
    if reuse and SNAP.exists():
        recs = [json.loads(line) for line in SNAP.read_text(encoding="utf-8").splitlines()]
    else:
        t0 = time.time()
        recs = collect(n, seed)
        print(f"collected {len(recs)} pages in {time.time() - t0:.1f}s", file=sys.stderr)
        SNAP.parent.mkdir(parents=True, exist_ok=True)
        SNAP.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs),
                        encoding="utf-8")
    out = analyze(recs)
    head = {k: v for k, v in out.items() if k != "missing"}
    print(json.dumps(head, ensure_ascii=False, indent=2))
    print("--- 缺失页（前 30）---")
    for m in out["missing"][:30]:
        print(m["doc_id"], "p" + str(m["page"]), m["caps"])
    (ROOT / "data" / "audit_figcov.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
