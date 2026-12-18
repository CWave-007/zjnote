#!/usr/bin/env python3
"""scripts/enrich_meta.py —— 存量文献信息补全（v1.37.0 / 第三十六轮 · P2）

按导入期同一套逻辑（`zjnote/ingest/enrich.py`）批量补全：PDF 首页抽取 → Crossref（联网）。
**只填空字段**，每个字段写 `provenance`；仍缺的字段写 `meta_missing`（界面红色标记）。

用法：
    python3 scripts/enrich_meta.py --limit 50 --dry-run     # 先看补充率，不落盘
    python3 scripts/enrich_meta.py --limit 50 --apply
    python3 scripts/enrich_meta.py --apply                  # 全库（约 1400 篇，20–40 分钟）

产物：`data/qa/enrich_report.json`（逐篇 changed/missing/sources + 汇总）
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.ingest import enrich as E           # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--no-crossref", action="store_true")
    ap.add_argument("--out", default="data/qa/enrich_report.json")
    args = ap.parse_args()
    _guard.gate_write("enrich_meta", write=args.apply, allow_real=args.allow_real)

    s = load_settings()
    papers = sorted(glob.glob(str(ROOT / "papers" / "*" / "*" / "meta.json")))
    if args.limit:
        papers = papers[: args.limit]
    rows, t0 = [], time.time()
    stat = {"docs": 0, "changed_docs": 0, "fields": 0,
            "by_source": {}, "missing_before": 0, "missing_after": 0}
    for i, mp in enumerate(papers, 1):
        try:
            meta = json.loads(Path(mp).read_text(encoding="utf-8"))
        except Exception:
            continue
        doc = f"{Path(mp).parent.parent.name}/{Path(mp).parent.name}"
        before = E.missing_fields(meta)
        try:
            r = E.enrich(s, doc, meta, use_crossref=not args.no_crossref,
                         dry_run=not args.apply)
        except Exception as e:                                    # noqa: BLE001
            rows.append({"doc": doc, "error": f"{type(e).__name__}: {str(e)[:80]}"})
            continue
        stat["docs"] += 1
        if r.get("changed"):
            stat["changed_docs"] += 1
            stat["fields"] += len(r["changed"])
        for k, v in (r.get("sources") or {}).items():
            if k in (r.get("changed") or []):
                stat["by_source"][v] = stat["by_source"].get(v, 0) + 1
        stat["missing_before"] += len(before)
        stat["missing_after"] += len(r.get("missing") or [])
        rows.append({"doc": doc, "changed": r.get("changed"), "missing": r.get("missing"),
                     "sources": r.get("sources")})
        if i % 20 == 0:
            print(f"  [{i}/{len(papers)}] {time.time()-t0:.0f}s 变更{stat['changed_docs']}篇", flush=True)
    out = Path(s.library_root) / args.out if not Path(args.out).is_absolute() else Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "apply": bool(args.apply), "stat": stat, "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(stat, ensure_ascii=False, indent=1))
    print(f"报告 {out}（{time.time()-t0:.0f}s）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
