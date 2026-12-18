#!/usr/bin/env python3
"""把图内文字热区画在**图区裁图**上并放大 2×，供视觉专员逐框复核（v1.16.0，R14-P2）。

颜色口径：
  · 绿框 = 精确（words 文本层吸附 / ocr OCR 检测框 / pixels 像素行带）
  · 紫框 = 估算（VLM 给的坐标，前端画虚线）
输出：`data/vis/v1160/hotspots-<doc>-p<page>-<reg>.png` + 同名 .json（统计）。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from zjnote.config import load_settings
from zjnote.reading import figures as F

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "vis" / "v1160"
PRECISE = ("words", "ocr", "pixels")


def paint(doc_id: str, page: int, zoom: int = 2) -> dict:
    s = load_settings()
    side = F._sidecar_path(s, doc_id, page, "zh")
    data = json.loads(side.read_text(encoding="utf-8"))
    rows = []
    for reg in data.get("regions") or []:
        rect = reg.get("rect") or {}
        texts = reg.get("texts") or []
        if not texts or not rect:
            continue
        safe = doc_id.replace("/", "__")
        png = s.data_dir / "figures" / safe / f"p{page}_{int(reg['region_id'][1:])}.png"
        if not png.exists():
            continue
        im = Image.open(png).convert("RGB")
        im = im.resize((im.width * zoom, im.height * zoom), Image.LANCZOS)
        dr = ImageDraw.Draw(im)
        W, H = im.size
        w = float(rect["x1"]) - float(rect["x0"])
        h = float(rect["y1"]) - float(rect["y0"])
        n_prec = n_est = 0
        for t in texts:
            if str(t.get("snap")) == "unlocated":
                continue          # 前端同样不画（宁可不指，也不乱指）
            bp = t.get("box_page") or []
            if len(bp) != 4:
                continue
            x0 = (float(bp[0]) - float(rect["x0"])) / max(1e-9, w) * W
            x1 = (float(bp[2]) - float(rect["x0"])) / max(1e-9, w) * W
            y0 = (float(bp[1]) - float(rect["y0"])) / max(1e-9, h) * H
            y1 = (float(bp[3]) - float(rect["y0"])) / max(1e-9, h) * H
            precise = str(t.get("snap")) in PRECISE
            color = (0, 170, 60) if precise else (150, 60, 200)
            dr.rectangle([x0, y0, x1, y1], outline=color, width=2)
            if precise:
                n_prec += 1
            else:
                n_est += 1
        dst = OUT / f"hotspots-{doc_id.replace('/', '-')}-p{page}-{reg['region_id']}.png"
        im.save(dst)
        b = dst.read_bytes()
        rec = {"doc_id": doc_id, "page": page, "region": reg["region_id"], "zoom": zoom,
               "size": im.size, "texts": len(texts), "precise": n_prec, "estimated": n_est,
               "file": str(dst.relative_to(ROOT)), "bytes": len(b),
               "sha256": hashlib.sha256(b).hexdigest()[:16]}
        (dst.with_suffix(".json")).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        rows.append(rec)
    return {"doc_id": doc_id, "page": page, "regions": rows}


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    targets = [("dc-network/2609.36111", 3), ("model-perf/2605.05049", 5),
               ("optical-interconnect/th2a.44", 1), ("optical-interconnect/th2a.44", 2),
               ("dc-network/2609.30914", 4)]
    if len(argv) >= 3:
        targets = [(argv[1], int(argv[2]))]
    out = [paint(d, p) for d, p in targets]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
