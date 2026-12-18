#!/usr/bin/env python3
"""诊断：题注页为什么绑不到图卡（只读，v1.18.0 R17-①）。

用法：python3 scripts/diag_figmiss.py <doc_id> <page> [<doc_id> <page> ...]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import figures, layout      # noqa: E402
from zjnote.reading import tables as T          # noqa: E402


def main() -> int:
    s = load_settings()
    args = sys.argv[1:]
    pairs = [(args[i], int(args[i + 1])) for i in range(0, len(args) - 1, 2)]
    for doc_id, page in pairs:
        print("=" * 90)
        print(f"## {doc_id} p{page}")
        pb = layout.page_blocks(s, doc_id, page)
        blocks = pb.get("blocks") or []
        print("-- blocks --")
        for b in blocks:
            r = b.get("rect") or {}
            f = b.get("fig") or {}
            flag = ""
            if b.get("unit") == "figure":
                flag = f" FIG idx={f.get('idx')}"
            print(f"  {b.get('block_id'):>4} {str(b.get('role'))[:10]:10s} col={b.get('col')}"
                  f" x{r.get('x0',0):.3f}-{r.get('x1',0):.3f} y{r.get('y0',0):.3f}-{r.get('y1',0):.3f}"
                  f" junk={bool(b.get('junk'))}{flag}"
                  f" graphic={T._graphic_like(b)} :: {(b.get('text') or '')[:60]!r}")
        print("-- regions --")
        for r in figures.detect_regions(s, doc_id, page):
            print(f"  {r}")
        print("-- captions without fig --")
        for b in blocks:
            if b.get("role") == "caption" and not b.get("fig"):
                print(f"  {b.get('block_id')} col={b.get('col')} :: "
                      f"{(b.get('text') or '')[:100]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
