"""图内文字热区对齐真值（v1.14.0，P2 / 门禁 W12l）。

口径（与 `scripts/fig_align.py` 完全一致）：
  · 只校验 `snap="words"` 的热区（框来自 PDF 词层，有几何真值）；
  · 取"完全落在框内的词"求并集，算 IoU 与中心像素偏移（1200px 页宽）；
  · 命中 = IoU ≥ 0.5；`snap="vlm"`（光栅图标签）单列 estimated，不计入分母。
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path

from zjnote.reading import geom as _geom     # 第四十八轮 P1-4：门禁与产线共用同一个 IoU

PAGE_PX = 1200.0
TOL = 0.0015


# IoU 唯一实现：`zjnote.reading.geom.iou`（第四十八轮 P1-4 / 扫描 C8）。
# 迁移前本模块自带一份 `_iou`（与 figures.py:289 同公式、epsilon 1e-9）；门禁与产线各写一份
# 正是「口径漂移」的根因（扫描 C9）。现在两边调用同一函数、同一 epsilon（1e-12）。


def _box(t: dict) -> dict:
    bp = t.get("box_page") or t.get("box") or [0, 0, 0, 0]
    return {"x0": float(bp[0]), "y0": float(bp[1]), "x1": float(bp[2]), "y1": float(bp[3])}


def measure_figure(sidecar: Path, pdf: Path, page: int) -> dict:
    import pdfplumber
    d = json.loads(sidecar.read_text(encoding="utf-8"))
    with pdfplumber.open(str(pdf)) as doc:
        pg = doc.pages[page - 1]
        W, H = float(pg.width), float(pg.height)
        words = [{"x0": float(w["x0"]) / W, "x1": float(w["x1"]) / W,
                  "y0": float(w["top"]) / H, "y1": float(w["bottom"]) / H}
                 for w in pg.extract_words(keep_blank_chars=False, use_text_flow=False,
                                           x_tolerance=1.5, y_tolerance=2)]
    ver = hit = est = 0
    offs: list[float] = []
    for reg in d.get("regions") or []:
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
            dx = ((hb["x0"] + hb["x1"]) - (u["x0"] + u["x1"])) / 2
            dy = ((hb["y0"] + hb["y1"]) - (u["y0"] + u["y1"])) / 2
            ver += 1
            if _geom.iou(hb, u) >= 0.5:
                hit += 1
                offs.append(round((dx * dx + dy * dy) ** 0.5 * PAGE_PX, 1))
    return {"verified": ver, "hits": hit, "estimated": est, "offsets": offs}


def audit(settings, *, limit: int = 40) -> dict:
    """扫 data/figures 下的 sidecar，汇总 10+ 张图的对齐指标（W12l 用）。"""
    base = settings.data_dir / "figures"
    rows, offsets, ver, hit, est = [], [], 0, 0, 0
    if base.exists():
        for f in sorted(base.rglob("*.zh.json"))[:limit]:
            doc = f.parent.name.replace("__", "/")
            try:
                page = int(f.name[1:].split(".")[0])
            except Exception:
                continue
            pdf = settings.library_root / "papers" / doc / "paper.pdf"
            if not pdf.exists():
                cands = sorted((settings.library_root / "papers" / doc).glob("*.pdf"))
                if not cands:
                    continue
                pdf = cands[0]
            try:
                r = measure_figure(f, pdf, page)
            except Exception as e:
                rows.append({"doc": doc, "page": page, "error": f"{type(e).__name__}: {e}"})
                continue
            rows.append({"doc": doc, "page": page, **{k: r[k] for k in ("verified", "hits", "estimated")},
                         "median_offset_px": round(statistics.median(r["offsets"]), 1)
                         if r["offsets"] else None})
            ver += r["verified"]
            hit += r["hits"]
            est += r["estimated"]
            offsets += r["offsets"]
    med = round(statistics.median(offsets), 1) if offsets else None
    ok = [r for r in rows if not r.get("error")]
    return {"figures": len(ok), "verified": ver, "hits": hit, "estimated": est,
            "hit_rate": round(hit / ver, 3) if ver else 0.0, "median_offset_px": med,
            "pass": bool(ver >= 60 and hit / max(1, ver) >= 0.9 and med is not None and med <= 6.0),
            "rows": rows}
