#!/usr/bin/env python3
"""图内文字覆盖验收图：把侧车里的译文框**画回图上**，供视觉专员判断"有没有漏抓"。

为什么需要：`data/figures/<doc>/p<n>.zh.json` 里"识别到 N 处"是**我们自己的数字**，
它不能证明图上每个标签都被框住了。把框画回像素上，一眼就能看出漏在哪（比如图的下半部分）。

产物（每图区一张，左=原裁图，右=叠框；细绿框=可渲染的热区，洋红框=不可渲染的条目）：
  data/qa/figcov/<slug>.png + index.json

用法：
  python3 scripts/fig_text_sheet.py --doc ml.agent/2611.17323 --pages 19,20
  python3 scripts/fig_text_sheet.py --doc ml.agent/2611.17323 --pages 1 --width 900
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from PIL import Image, ImageDraw, ImageFont          # noqa: E402

from zjnote.config import load_settings              # noqa: E402
from zjnote.reading import figures as FG             # noqa: E402
from zjnote.reading import render as REN             # noqa: E402

OUT = ROOT / "data" / "qa" / "figcov"


def _font(size: int = 12):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:                              # noqa: BLE001
                pass
    return ImageFont.load_default()


def _slug(doc: str, page: int, rid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{doc}__p{page}__{rid}")


def build(settings, doc: str, page: int, *, panel_w: int = 820) -> list[dict]:
    side = ROOT / "data" / "figures" / doc.replace("/", "__") / f"p{page}.zh.json"
    if not side.is_file():
        return [{"doc": doc, "page": page, "error": "没有侧车"}]
    data = json.loads(side.read_text(encoding="utf-8"))
    out = []
    for reg in data.get("regions") or []:
        cr = reg.get("crop_rect") or {}
        if not cr:
            continue
        rid = str(reg.get("region_id") or "r0")
        png = REN.crop_png(settings, doc, page, cr, dpi=200)
        import io
        base = Image.open(io.BytesIO(png)).convert("RGB")
        scale = panel_w / base.width
        ph = int(base.height * scale)
        left = base.resize((panel_w, ph), Image.LANCZOS)
        ov = left.copy()
        d = ImageDraw.Draw(ov)
        f = _font(11)
        n_rend = n_all = 0
        for t in reg.get("texts") or []:
            bp = t.get("box_page") or []
            if len(bp) != 4:
                continue
            # 页坐标 → 裁图内归一化 → 像素
            x0 = (float(bp[0]) - float(cr["x0"])) / max(1e-9, float(cr["x1"]) - float(cr["x0"]))
            y0 = (float(bp[1]) - float(cr["y0"])) / max(1e-9, float(cr["y1"]) - float(cr["y0"]))
            x1 = (float(bp[2]) - float(cr["x0"])) / max(1e-9, float(cr["x1"]) - float(cr["x0"]))
            y1 = (float(bp[3]) - float(cr["y0"])) / max(1e-9, float(cr["y1"]) - float(cr["y0"]))
            if not (0 <= x0 <= 1.2 and 0 <= x1 <= 1.2 and 0 <= y0 <= 1.2 and 0 <= y1 <= 1.2):
                continue
            n_all += 1
            ok = FG.renderable(t)
            if ok:
                n_rend += 1
            color = (0, 170, 0) if ok else (220, 0, 160)
            box = [x0 * panel_w, y0 * ph, x1 * panel_w, y1 * ph]
            d.rectangle(box, outline=color, width=2 if ok else 1)
            zh = str(t.get("target") or "").strip()
            if ok and zh:
                d.text((box[0] + 1, max(0, box[1] - 11)), zh[:14], fill=(0, 110, 0), font=f)
        sheet = Image.new("RGB", (panel_w * 2 + 8, ph), (255, 255, 255))
        sheet.paste(left, (0, 0))
        sheet.paste(ov, (panel_w + 8, 0))
        dd = ImageDraw.Draw(sheet)
        dd.text((panel_w + 12, 3), "OVERLAY (green=hotspot, magenta=kept)", fill=(200, 0, 0),
                font=_font(14))
        dd.text((3, 3), "ORIGINAL", fill=(200, 0, 0), font=_font(14))
        slug = _slug(doc, page, rid)
        p = OUT / f"{slug}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(p)
        out.append({"doc": doc, "page": page, "region": rid,
                    "sheet": str(p.relative_to(ROOT)), "sheet_px": list(sheet.size),
                    "texts": len(reg.get("texts") or []), "renderable": n_rend,
                    "with_box": n_all, "crop_rect": cr,
                    "vlm_tiles": reg.get("vlm_tiles"),
                    "vlm_truncated": reg.get("vlm_truncated")})
    return out


def main() -> int:
    doc, pages, width = "", [], 820
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--doc":
            doc = argv[i + 1]
        elif a == "--pages":
            pages = [int(x) for x in argv[i + 1].split(",") if x.strip()]
        elif a.startswith("--width="):
            width = int(a.split("=")[1])
    if not doc or not pages:
        print(__doc__)
        return 2
    s = load_settings()
    idx = []
    for pg in pages:
        idx.extend(build(s, doc, pg, panel_w=width))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in idx:
        print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
