#!/usr/bin/env python3
"""把 W35 三个"算法估框"分桶的图区拼成 contact sheet，供视觉专员逐张校对。

分桶（与 tasks.py 的 W35 同口径）：
  · vlm_only     —— 该图区所在页**没有词层**（words=0），框全靠 OCR/VLM 估
  · sparse       —— 有词层但覆盖 <25%（词层里没有这些标签）
  · snap_low_ok  —— 词层可达，但吸附率 <40%，且框确实压在字上（墨迹中位 ≥0.15）
用法：python3 scripts/w35_sheets.py [--tile 480x300] [--cols 3] [--rows 4]
产物：data/qa/w35_sheets/sheet_XX.png + data/qa/w35_sheets/index.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

import numpy as np                                   # noqa: E402
from PIL import Image, ImageDraw, ImageFont          # noqa: E402

from zjnote.config import load_settings              # noqa: E402


def _font(size: int = 13):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def main() -> int:
    tile_w, tile_h, cols, rows = 480, 300, 3, 4
    for a in sys.argv[1:]:
        if a.startswith("--tile="):
            w, h = a.split("=")[1].split("x")
            tile_w, tile_h = int(w), int(h)
        if a.startswith("--cols="):
            cols = int(a.split("=")[1])
        if a.startswith("--rows="):
            rows = int(a.split("=")[1])
    s = load_settings()
    root = Path(s.data_dir) / "figures"
    outdir = Path(s.data_dir) / "qa" / "w35_sheets"
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("sheet_*.png"):
        old.unlink()

    items: list[dict] = []
    for side in sorted(root.glob("*/*.zh.json")):
        try:
            d = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        if int(d.get("snap_version") or 0) != 19:
            continue
        doc = d.get("doc_id") or side.parent.name.replace("__", "/")
        pg = int(d.get("page") or 0)
        for r in d.get("regions") or []:
            tx = r.get("texts") or []
            if len(tx) < 3:
                continue
            rid = str(r.get("region_id") or "r0")
            try:
                idx = int(rid[1:] or 0)
            except ValueError:
                idx = 0
            png = side.parent / f"p{pg}_{idx}.png"
            if not png.is_file():
                continue
            a = np.asarray(Image.open(png).convert("L"))
            H, W = a.shape
            box = r.get("rect") or {}
            w = max(1e-9, box.get("x1", 0) - box.get("x0", 0))
            h = max(1e-9, box.get("y1", 0) - box.get("y0", 0))
            ink = a < 200
            ins, rp, meas = [], 0, 0
            for t in tx:
                if str(t.get("snap")) == "unlocated":
                    continue
                bp = t.get("box_page") or []
                if len(bp) != 4:
                    continue
                x0 = int((bp[0] - box["x0"]) / w * W); x1 = int((bp[2] - box["x0"]) / w * W)
                y0 = int((bp[1] - box["y0"]) / h * H); y1 = int((bp[3] - box["y0"]) / h * H)
                if x1 - x0 < 2 or y1 - y0 < 2 or x0 < 0 or y0 < 0 or x1 >= W or y1 >= H:
                    continue
                meas += 1
                ins.append(float(ink[y0:y1, x0:x1].mean()))
                if str(t.get("snap")) in ("words", "ocr", "pixels", "ocr-zoom"):
                    rp += 1
            if not ins:
                continue
            words = int((r.get("snap_stats") or {}).get("words") or 0)
            cov = words / max(1, len(tx))
            ratio = rp / max(1, meas)
            med = float(np.median(ins))
            bucket = None
            if words <= 0:
                bucket = "vlm_only"
            elif cov < 0.25:
                bucket = "sparse"
            elif ratio < 0.40 and med >= 0.15:
                bucket = "snap_low_ok"
            if not bucket:
                continue
            items.append({"doc": doc, "page": pg, "region": rid, "png": str(png),
                          "bucket": bucket, "texts": len(tx), "words": words,
                          "snap_ratio": round(ratio, 3), "ink_median": round(med, 3),
                          "reason": r.get("reason")})
    items.sort(key=lambda x: (x["bucket"], x["doc"], x["page"], x["region"]))
    per = cols * rows
    font, small = _font(13), _font(11)
    sheets = []
    for si in range(0, len(items), per):
        chunk = items[si:si + per]
        sheet = Image.new("RGB", (cols * tile_w, rows * (tile_h + 34)), "white")
        dr = ImageDraw.Draw(sheet)
        tiles = []
        for ti, it in enumerate(chunk):
            cx, cy = ti % cols, ti // cols
            ox, oy = cx * tile_w, cy * (tile_h + 34)
            try:
                im = Image.open(it["png"]).convert("RGB")
                im.thumbnail((tile_w - 8, tile_h - 8))
            except Exception:
                continue
            sheet.paste(im, (ox + 4, oy + 4))
            label = f"#{si + ti + 1} {it['bucket']} {it['doc'][:26]} p{it['page']} {it['region']}"
            dr.rectangle([ox, oy + tile_h, ox + tile_w, oy + tile_h + 34], fill="#f2f5f9")
            dr.text((ox + 4, oy + tile_h + 2), label, fill="#111", font=small)
            dr.text((ox + 4, oy + tile_h + 17),
                    f"texts={it['texts']} words={it['words']} snap={it['snap_ratio']:.0%}"
                    f" ink={it['ink_median']:.2f} r={it['reason']}"[:78], fill="#555", font=small)
            tiles.append({"n": si + ti + 1, **it})
        name = f"sheet_{si // per + 1:02d}.png"
        sheet.save(outdir / name, quality=92)
        sheets.append({"sheet": str(outdir / name), "tiles": tiles})
    index = {"count": len(items), "sheets": len(sheets),
             "buckets": {b: sum(1 for x in items if x["bucket"] == b)
                         for b in ("vlm_only", "sparse", "snap_low_ok")},
             "items": items, "sheets_detail": sheets}
    (outdir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print(json.dumps({"count": index["count"], "sheets": index["sheets"],
                      "buckets": index["buckets"], "dir": str(outdir)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
