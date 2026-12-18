#!/usr/bin/env python3
"""把图内文字热区（sidecar 的 `box_page`）画在**图区裁图**上，供视觉复核（v1.15.0，R13-②）。

为什么不直接截浏览器：`&figtext=1` 的热区叠层在 `--virtual-time-budget` 下不稳定
（同一 URL 与不带的截图 sha 完全一致，实测 2609.36111 p3），所以改成"用真值坐标在裁图上画框"：
坐标来自 sidecar（已按 PDF 词层吸附），箱子画在哪一眼就能看出来，和浏览器截图互相独立。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from zjnote.config import load_settings
from zjnote.reading import figures as F
from zjnote.reading import render

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "vis" / "v1150"


def paint(doc_id: str, page: int) -> dict:
    s = load_settings()
    side = F._sidecar_path(s, doc_id, page, "zh")
    data = json.loads(side.read_text(encoding="utf-8"))
    rows = []
    for reg in data.get("regions") or []:
        rect = reg.get("rect") or {}
        if not rect:
            continue
        png = render.crop_png(s, doc_id, page, rect, dpi=200)
        tmp = OUT / f".tmp-{doc_id.replace('/', '__')}-p{page}-{reg.get('region_id')}.png"
        tmp.write_bytes(png)
        im = Image.open(tmp).convert("RGB")
        dr = ImageDraw.Draw(im)
        W, H = im.size
        w = float(rect["x1"]) - float(rect["x0"])
        h = float(rect["y1"]) - float(rect["y0"])
        n = 0
        for t in reg.get("texts") or []:
            bp = t.get("box_page") or []
            if len(bp) != 4:
                continue
            x0 = (float(bp[0]) - float(rect["x0"])) / max(1e-6, w) * W
            x1 = (float(bp[2]) - float(rect["x0"])) / max(1e-6, w) * W
            y0 = (float(bp[1]) - float(rect["y0"])) / max(1e-6, h) * H
            y1 = (float(bp[3]) - float(rect["y0"])) / max(1e-6, h) * H
            color = (220, 40, 40) if t.get("snap") == "words" else (150, 60, 200)
            dr.rectangle([x0, y0, x1, y1], outline=color, width=2)
            n += 1
        dst = OUT / f"hotspots-{doc_id.replace('/', '-')}-p{page}-{reg.get('region_id')}.png"
        im.save(dst)
        tmp.unlink(missing_ok=True)
        b = dst.read_bytes()
        rows.append({"region": reg.get("region_id"), "rect": rect, "boxes": n,
                     "snapped": sum(1 for t in reg.get("texts") or [] if t.get("snap") == "words"),
                     "estimated": sum(1 for t in reg.get("texts") or [] if t.get("snap") != "words"),
                     "file": str(dst.relative_to(ROOT)), "bytes": len(b),
                     "sha256": hashlib.sha256(b).hexdigest()[:16]})
    return {"doc_id": doc_id, "page": page, "regions": rows}


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    targets = [("dc-network/2609.36111", 3), ("model-perf/2605.05049", 5)]
    if len(argv) >= 3:
        targets = [(argv[1], int(argv[2]))]
    out = [paint(d, p) for d, p in targets]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
