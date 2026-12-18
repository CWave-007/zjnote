#!/usr/bin/env python3
"""列出某页**当前**图卡与它自己的裁切图（避免拿过期 PNG 做视觉复核）。

## 为什么需要这个脚本

2026-11-10 事故：复核 QIEO p6 的 Fig.2 时，我按"上一轮的 idx"去读
`data/figures/<doc>/p6_100.png` —— 那是 **11-05 的旧裁切图**（当时这张卡还错绑在正文块上），
而当前卡的 idx 已变成 `0`，真正的裁切图是 `p6_0.png`（19:50 刚重渲）。
结果视觉专员对**一张已经不存在的卡**判了 FAIL，我差点据此回滚一个正确的修复。

规则：**视觉复核的输入必须由当前版面现算**，不许手写文件名、不许沿用上一轮的 idx。

## 用法

    python3 scripts/fig_crops_current.py math.optimization/2609.30914:6,7
    python3 scripts/fig_crops_current.py ml.efficiency/2609.30998:3 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import layout as L          # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("targets", help="形如 doc:page[,page] 的列表，逗号分隔多组")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    s = load_settings()
    out = []
    for spec in [x for x in a.targets.split(",") if x.strip()]:
        if ":" not in spec:
            continue
        doc, pages = spec.rsplit(":", 1)
        for pg in [x for x in pages.split("/") if x.strip().isdigit()] or \
                  [x.strip() for x in pages.split() if x.strip().isdigit()]:
            pg = int(pg)
            pb = L.page_blocks(s, doc, pg) or {}
            safe = doc.replace("/", "__")
            cards = []
            for b in pb.get("blocks") or []:
                f = b.get("fig") or {}
                if f.get("idx") is None:
                    continue
                png = ROOT / "data" / "figures" / safe / f"p{pg}_{int(f['idx'])}.png"
                cards.append({
                    "idx": int(f["idx"]), "kind": f.get("kind"), "snap": f.get("snap"),
                    "rect": [round(float(f[k]), 4) for k in ("x0", "y0", "x1", "y1")],
                    "caption": str(b.get("text") or "")[:60],
                    "png": str(png) if png.is_file() else "",
                    "png_exists": png.is_file(),
                    "png_mtime": (png.stat().st_mtime if png.is_file() else 0),
                })
            out.append({"doc": doc, "page": pg, "cards": cards})
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    for row in out:
        print(f"=== {row['doc']} p{row['page']} · {len(row['cards'])} 张卡")
        for c in row["cards"]:
            print(f"   idx={c['idx']:<4} {str(c['kind']):<22} rect={c['rect']}")
            print(f"        png: {c['png'] or '（缺失！裁切图没生成）'}")
            print(f"        题注: {c['caption']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
