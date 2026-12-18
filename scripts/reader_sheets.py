#!/usr/bin/env python3
"""阅读器版面验收用的"数据 + 叠框"对照图（v1.37.0 / 第三十六轮 R6）。

为什么要有它：`reader_probe.py` 的指标只是**嫌疑**，不是结论 ——
上一轮把"横跨 gutter"当缺陷，视觉专员一看 8 张里 5 张是误报
（摘要方框、作者行、单栏页里居中的表）。所以每一个嫌疑页都必须
**把版面块真正画回原图上**，让人/视觉专员逐条判定：
块有没有把两栏并成一段、图区框得准不准、阅读顺序有没有串。

产物（每页一张对照图，左=原页，右=叠框）：
  · `data/qa/reader_sheets/<slug>.png`
  · `data/qa/reader_sheets/index.json`（每页的指标 + 嫌疑块文本，供视觉专员对表）

用法：
  python3 scripts/reader_sheets.py --case ml.serving/2609.35065:2 --case ...:2
  python3 scripts/reader_sheets.py --cases data/qa/reader_cases.json
  python3 scripts/reader_sheets.py --cases ... --dpi 150 --width 900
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
from zjnote.reading import layout as LAY             # noqa: E402
from zjnote.reading import render as REN             # noqa: E402

OUT = ROOT / "data" / "qa" / "reader_sheets"

# 角色 → (描边色, 说明)。正文用细线，醒目角色用粗线，避免整页全是重色看不清字。
_COLORS = {
    "title":     ((220, 20, 20), 3),
    "authors":   ((150, 110, 0), 2),
    "abstract":  ((230, 120, 0), 2),
    "heading":   ((130, 20, 170), 2),
    "body":      ((30, 90, 220), 1),
    "reference": ((110, 110, 110), 1),
    "table":     ((0, 150, 140), 3),
    "figure":    ((0, 150, 0), 3),
    "caption":   ((0, 110, 0), 2),
    # `junk` 用**淡紫**而不是洋红：图内标签/页脚常被判 junk，画成洋红会和
    # 跨栏斜线（纯洋红 255,0,255）混淆 —— 视觉专员第一版就把它当成"并栏缺陷"报了。
    "junk":      ((150, 120, 200), 1),
}
_DEFAULT = ((90, 90, 90), 1)


def _font(size: int = 13):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:                                  # noqa: BLE001
                pass
    return ImageFont.load_default()


def _slug(doc: str, page: int) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{doc}__p{page}")


def _dashed(d: ImageDraw.ImageDraw, x: float, y0: float, y1: float, fill, step: int = 14):
    y = y0
    while y < y1:
        d.line([(x, y), (x, min(y + step * 0.6, y1))], fill=fill, width=2)
        y += step


def _clip(t: str, n: int = 46) -> str:
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def build_case(settings, doc: str, page: int, *, dpi: int, panel_w: int) -> dict:
    pb = LAY.page_blocks(settings, doc, page)
    cols = pb.get("columns") or {}
    kind = str(cols.get("kind") or "")
    blocks = [b for b in (pb.get("blocks") or []) if b.get("rect")]

    base = Image.open(__import__("io").BytesIO(
        REN.page_png(settings, doc, page, dpi=dpi))).convert("RGB")
    scale = panel_w / base.width
    ph = int(base.height * scale)
    left = base.resize((panel_w, ph), Image.LANCZOS)
    ov = left.copy()
    d = ImageDraw.Draw(ov)
    f_label = _font(12)
    f_num = _font(11)

    # gutter 竖线：优先用真检测到的正文 gutter（split_gutter），否则双栏用 columns.gutter
    gutter = None
    for k in ("split_gutter",):
        v = cols.get(k)
        if isinstance(v, (int, float)) and 0.05 < float(v) < 0.95:
            gutter = float(v)
    if gutter is None and kind in ("two", "mixed"):
        v = cols.get("gutter")
        if isinstance(v, (int, float)) and 0.05 < float(v) < 0.95:
            gutter = float(v)
    if gutter:
        _dashed(d, gutter * panel_w, 0, ph, (0, 0, 0))

    suspects = []
    for i, b in enumerate(blocks):
        r = b["rect"]
        x0, y0 = float(r["x0"]) * panel_w, float(r["y0"]) * ph
        x1, y1 = float(r["x1"]) * panel_w, float(r["y1"]) * ph
        role = str(b.get("role") or "")
        color, wpx = _COLORS.get(role, _DEFAULT)
        d.rectangle([x0, y0, x1, y1], outline=color, width=wpx)
        tag = f"{role or '?'}{'' if b.get('col') in (None, -1) else '/c' + str(b.get('col'))}"
        d.text((x0 + 2, max(y0 - 13, 0)), tag, fill=color, font=f_label)
        d.text((x0 + 2, max(y0 - 13, 0)), "", font=f_num)
        # 横跨 gutter 的正文块 → 用洋红斜线罩住，视觉专员一眼能看到"有没有并栏"
        if (gutter and role in ("body", "reference")
                and float(r["x0"]) < gutter - 0.02 and float(r["x1"]) > gutter + 0.02
                and (float(r["x1"]) - float(r["x0"])) > 0.55):
            d.line([(x0, y1), (x1, y0)], fill=(255, 0, 255), width=3)
            d.line([(x0, y0), (x1, y1)], fill=(255, 0, 255), width=3)
            suspects.append({"idx": i, "kind": "cross_gutter", "role": role,
                             "x0": round(float(r["x0"]), 3), "x1": round(float(r["x1"]), 3),
                             "lines": len(b.get("line_ids") or []), "text": _clip(b.get("text"))})
        if role == "table":
            suspects.append({"idx": i, "kind": "table", "role": role,
                             "x0": round(float(r["x0"]), 3), "x1": round(float(r["x1"]), 3),
                             "h": round(float(r["y1"]) - float(r["y0"]), 3),
                             "lines": len(b.get("line_ids") or []), "text": _clip(b.get("text"))})
        if role in ("figure", "caption"):
            suspects.append({"idx": i, "kind": role, "role": role,
                             "rect": {k2: round(float(v2), 3) for k2, v2 in r.items()},
                             "text": _clip(b.get("text"))})

    # 侧车图区框（fig_rect_layout / crop_rect）也画出来，供"图框准不准"判定
    side = {}
    sp = ROOT / "data" / "figures" / doc.replace("/", "__") / f"p{page}.zh.json"
    if sp.is_file():
        try:
            sd = json.loads(sp.read_text(encoding="utf-8"))
            for j, reg in enumerate(sd.get("regions") or []):
                cr = reg.get("crop_rect") or {}
                fr = ((reg.get("crop_meta") or {}).get("fig_rect_layout") or {})
                if cr:
                    x0, y0 = float(cr.get("x0", 0)) * panel_w, float(cr.get("y0", 0)) * ph
                    x1, y1 = float(cr.get("x1", 0)) * panel_w, float(cr.get("y1", 0)) * ph
                    d.rectangle([x0, y0, x1, y1], outline=(255, 140, 0), width=2)
                    d.text((x0 + 2, min(y0 + 1, ph - 14)), f"crop{j}", fill=(255, 140, 0),
                           font=f_label)
                if fr:
                    x0, y0 = float(fr.get("x0", 0)) * panel_w, float(fr.get("y0", 0)) * ph
                    x1, y1 = float(fr.get("x1", 0)) * panel_w, float(fr.get("y1", 0)) * ph
                    d.rectangle([x0, y0, x1, y1], outline=(0, 150, 220), width=2)
                    d.text((x0 + 2, min(y1 + 1, ph - 14)), f"layout{j}", fill=(0, 150, 220),
                           font=f_label)
                side[j] = {"crop_rect": cr, "fig_rect_layout": fr}
        except Exception as e:                                 # noqa: BLE001
            side = {"error": f"{type(e).__name__}: {str(e)[:60]}"}

    # 左原页 + 右叠框，中间留 8px 白缝
    sheet = Image.new("RGB", (panel_w * 2 + 8, ph), (255, 255, 255))
    sheet.paste(left, (0, 0))
    sheet.paste(ov, (panel_w + 8, 0))
    d2 = ImageDraw.Draw(sheet)
    d2.text((panel_w + 12, 4), "OVERLAY", fill=(200, 0, 0), font=_font(16))
    d2.text((4, 4), "ORIGINAL", fill=(200, 0, 0), font=_font(16))

    out = OUT / f"{_slug(doc, page)}.png"
    sheet.save(out)

    return {
        "doc": doc, "page": page, "sheet": str(out.relative_to(ROOT)),
        "sheet_px": list(sheet.size),
        "kind": kind, "gutter": cols.get("gutter"), "split_gutter": cols.get("split_gutter"),
        "body_gutter_px": cols.get("body_gutter"),
        "n_blocks": len(blocks),
        "roles": {r: sum(1 for b in blocks if b.get("role") == r)
                  for r in sorted({str(b.get("role")) for b in blocks})},
        "suspects": suspects,
        "sidecar_regions": side,
    }


def main() -> int:
    dpi, panel_w = 150, 900
    cases: list[tuple[str, int]] = []
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--cases":
            data = json.loads(Path(argv[i + 1]).read_text(encoding="utf-8"))
            for c in data:
                cases.append((c["doc"], int(c["page"])))
        elif a.startswith("--case"):
            v = a.split("=", 1)[1] if "=" in a else argv[i + 1]
            doc, _, pg = v.rpartition(":")
            cases.append((doc, int(pg)))
        elif a.startswith("--dpi="):
            dpi = int(a.split("=")[1])
        elif a.startswith("--width="):
            panel_w = int(a.split("=")[1])
    if not cases:
        print(__doc__)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    s = load_settings()
    index = []
    for doc, page in cases:
        try:
            rec = build_case(s, doc, page, dpi=dpi, panel_w=panel_w)
        except Exception as e:                                 # noqa: BLE001
            rec = {"doc": doc, "page": page, "error": f"{type(e).__name__}: {str(e)[:120]}"}
        index.append(rec)
        print(json.dumps({k: rec.get(k) for k in ("doc", "page", "sheet", "kind",
                                                  "n_blocks", "error")}, ensure_ascii=False))
    # **合并**进既有索引（按 doc+page 覆盖）：验收记录要能追溯，不能被下一次调用清空。
    out_index = OUT / "index.json"
    merged: list[dict] = []
    if out_index.is_file():
        try:
            merged = json.loads(out_index.read_text(encoding="utf-8"))
        except Exception:                                      # noqa: BLE001
            merged = []
    key = lambda r: (str(r.get("doc")), int(r.get("page") or 0))   # noqa: E731
    by = {key(r): r for r in merged}
    for r in index:
        by[key(r)] = r
    merged = [by[k] for k in sorted(by)]
    out_index.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n本次 {len(index)} 张 / 索引共 {len(merged)} 条 → {out_index}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
