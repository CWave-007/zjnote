#!/usr/bin/env python3
"""题注守卫审计（v1.15.0，R13-3 / 门禁 W31）。

目的：确保"以 Fig./Figure/图/Table/TABLE + 编号开头"的块**永远不会**被当成图内垃圾清掉
（历史缺陷：Piper p5 的 `Fig. 1: Piper framework…` 贴着大图，被图内标签规则连带 junk，
导致那张大图没有卡片）。

用法：
  python3 scripts/caption_audit.py --n 20          # 抽样 20 页
  python3 scripts/caption_audit.py --n 5 --json out.json
通过线（W31）：抽样页里 `caption_head_junk == 0`，且至少见到 1 个 caption。
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import layout as L           # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def audit(n: int, seed: int = 7) -> dict:
    s = load_settings()
    con = _guard.sqlite_ro(s.data_dir / "index.sqlite", timeout=20)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT doc_id, page FROM page_layout"
                           " WHERE lv>=21 ORDER BY doc_id, page").fetchall()
    finally:
        con.close()
    rnd = random.Random(seed)
    picks = rnd.sample(rows, min(n, len(rows)))
    out = {"pages": 0, "captions": 0, "caption_head_junk": 0, "examples": []}
    for r in picks:
        try:
            pb = L.page_blocks(s, r["doc_id"], r["page"], write=False)  # P1-9b：只读审计零落盘
        except Exception:
            continue
        out["pages"] += 1
        for b in pb.get("blocks") or []:
            t = (b.get("text") or "").strip()
            if not L._CAPTION_HEAD_RE.match(t):
                continue
            if b.get("role") == "caption":
                out["captions"] += 1
            elif b.get("role") == "junk" or b.get("junk"):
                out["caption_head_junk"] += 1
                if len(out["examples"]) < 8:
                    out["examples"].append({"doc": r["doc_id"], "page": r["page"],
                                            "text": t[:70]})
    out["pass"] = out["caption_head_junk"] == 0 and out["captions"] >= 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    r = audit(a.n)
    if a.json:
        Path(a.json).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
