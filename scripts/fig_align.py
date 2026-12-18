#!/usr/bin/env python3
"""图内文字热区对齐真值工具（v1.14.0 P2）。

口径（写死；门禁 W12l 用同一套）：
  · 只校验 snap="words" 的热区——它们的框来自 PDF 词层，几何真值明确；
  · 对每条热区，取"完全落在框内的词"求并集，算 IoU 与中心像素偏移（按 1200px 页宽）；
  · 命中 = IoU ≥ 0.5；偏移只统计命中项；
  · snap="vlm"（光栅图里的标签，文本层没有）单列 estimated，不计入命中率分母。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

import pdfplumber  # noqa: E402

PAGE_PX = 1200.0
TOL = 0.0015


def _iou(a, b):
    x0, y0 = max(a["x0"], b["x0"]), max(a["y0"], b["y0"])
    x1, y1 = min(a["x1"], b["x1"]), min(a["y1"], b["y1"])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    ua = (a["x1"] - a["x0"]) * (a["y1"] - a["y0"])
    ub = (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])
    return inter / max(1e-9, ua + ub - inter)


def _words(pdf_path: Path, page: int):
    with pdfplumber.open(str(pdf_path)) as doc:
        pg = doc.pages[page - 1]
        W, H = float(pg.width), float(pg.height)
        return [{"x0": float(w["x0"]) / W, "x1": float(w["x1"]) / W,
                 "y0": float(w["top"]) / H, "y1": float(w["bottom"]) / H,
                 "text": str(w.get("text") or "")}
                for w in pg.extract_words(keep_blank_chars=False, use_text_flow=False,
                                          x_tolerance=1.5, y_tolerance=2)]


def _box(t):
    bp = t.get("box_page") or t.get("box") or [0, 0, 0, 0]
    return {"x0": float(bp[0]), "y0": float(bp[1]), "x1": float(bp[2]), "y1": float(bp[3])}


def measure(doc: str, page: int, data_dir: Path, pdf: Path) -> dict:
    side = data_dir / "figures" / doc.replace("/", "__") / ("p%d.zh.json" % page)
    if not side.exists():
        return {"doc": doc, "page": page, "error": "没有图译 sidecar"}
    d = json.loads(side.read_text(encoding="utf-8"))
    words = _words(pdf, page)
    rows, offsets, hit, ver, est = [], [], 0, 0, 0
    for reg in d.get("regions") or []:
        r_ver = r_hit = 0
        r_offs = []
        for t in reg.get("texts") or []:
            if str(t.get("snap") or "") != "words":
                est += 1
                continue
            hb = _box(t)
            inside = [w for w in words
                      if w["x0"] >= hb["x0"] - TOL and w["x1"] <= hb["x1"] + TOL
                      and w["y0"] >= hb["y0"] - TOL and w["y1"] <= hb["y1"] + TOL]
            if not inside:
                est += 1
                continue
            u = {"x0": min(w["x0"] for w in inside), "x1": max(w["x1"] for w in inside),
                 "y0": min(w["y0"] for w in inside), "y1": max(w["y1"] for w in inside)}
            io = _iou(hb, u)
            dx = ((hb["x0"] + hb["x1"]) - (u["x0"] + u["x1"])) / 2
            dy = ((hb["y0"] + hb["y1"]) - (u["y0"] + u["y1"])) / 2
            dist = (dx * dx + dy * dy) ** 0.5 * PAGE_PX
            r_ver += 1
            ver += 1
            if io >= 0.5:
                r_hit += 1
                hit += 1
                r_offs.append(round(dist, 1))
                offsets.append(round(dist, 1))
        rows.append({"region": reg.get("region_id"), "verified": r_ver, "hits": r_hit,
                     "median_offset_px": round(statistics.median(r_offs), 1) if r_offs else None})
    return {"doc": doc, "page": page, "regions": rows, "verified": ver, "hits": hit,
            "estimated": est}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="")
    ap.add_argument("--auto", type=int, default=0)
    ap.add_argument("--out", default="data/qa/figalign.json")
    a = ap.parse_args()
    from zjnote.config import load_settings
    s = load_settings()
    pairs = []
    if a.docs:
        for part in a.docs.split(","):
            if ":" in part:
                doc, pg = part.rsplit(":", 1)
                pairs.append((doc.strip(), int(pg)))
    elif a.auto:
        base = s.data_dir / "figures"
        for f in sorted(base.rglob("*.zh.json"))[: max(a.auto * 3, 12)]:
            pairs.append((f.parent.name.replace("__", "/"), int(f.name[1:].split(".")[0])))

    rows = []
    for doc, page in pairs:
        pdf = ROOT / "papers" / doc / "paper.pdf"
        if not pdf.exists():
            d0 = ROOT / "papers" / doc
            cands = sorted(d0.glob("*.pdf")) if d0.is_dir() else []
            if not cands:
                continue
            pdf = cands[0]
        try:
            rows.append(measure(doc, page, s.data_dir, pdf))
        except Exception as e:
            rows.append({"doc": doc, "page": page, "error": "%s: %s" % (type(e).__name__, e)})

    ok = [r for r in rows if not r.get("error")]
    ver = sum(r["verified"] for r in ok)
    hit = sum(r["hits"] for r in ok)
    est = sum(r["estimated"] for r in ok)
    offs = [reg["median_offset_px"] for r in ok for reg in r["regions"]
            if reg.get("median_offset_px") is not None]
    med = round(statistics.median(offs), 1) if offs else None
    summary = {"figures": len(ok), "verified": ver, "hits": hit,
               "hit_rate": round(hit / ver, 3) if ver else 0.0,
               "estimated": est, "median_offset_px": med,
               "pass": bool(ver >= 60 and hit / max(1, ver) >= 0.9
                            and med is not None and med <= 6.0)}
    out = ROOT / a.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
