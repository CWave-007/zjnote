#!/usr/bin/env python3
"""裁图质量统计（W60 的离线实现，v1.23.0，R22-④）。

指标（对每个图区）：
  · `text_overlap`：裁图矩形与"正文/标题块"的重叠面积 ÷ 裁图面积（>25% = "把正文截进来"）
  · `area`：裁图面积（页面积归一化）
  · `aspect`：宽高比（>4 视为"只裁了一条"）
  · `ink_keep`：拟合时像素自检保留的"图内墨迹"比例（来自 sidecar 的 crop_meta）
产物：data/qa/crop_audit.json（与上一轮同格式，便于对照），并打印分位数与异常清单。
用法：python3 scripts/crop_quality.py [--snap 20] [--queue]
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import layout as L          # noqa: E402


def main() -> int:
    snap = 20
    for a in sys.argv[1:]:
        if a.startswith("--snap="):
            snap = int(a.split("=")[1])
    queue = "--queue" in sys.argv
    s = load_settings()
    root = Path(s.data_dir) / "figures"
    rows, skipped = [], 0
    for side in sorted(root.glob("*/*.zh.json")):
        try:
            d = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        if int(d.get("snap_version") or 0) != snap:
            skipped += 1
            continue
        doc = d.get("doc_id") or side.parent.name.replace("__", "/")
        pg = int(d.get("page") or 0)
        try:
            pb = L.page_blocks(s, doc, pg)
        except Exception:
            skipped += 1
            continue
        blocks = pb.get("blocks") or []
        # 裁图拟合的元信息以**版面块**为准（sidecar 里的 crop_meta 是后加的，
        # 之前重建过的页没有它；两边取并集，避免"为了元数据再重建一遍")
        fig_meta = {int(b.get("fig", {}).get("idx") or 0): {
            "mode": b["fig"].get("crop_mode"), "reason": b["fig"].get("crop_reason"),
            "ink_keep": b["fig"].get("crop_ink_keep")}
            for b in blocks if b.get("fig")}
        text_blocks = [b for b in blocks
                       if str(b.get("role")) in ("body", "heading", "caption") and not b.get("junk")]
        for r in d.get("regions") or []:
            cr = r.get("crop_rect") or r.get("rect") or {}
            if not cr:
                continue
            area = max(0.0, (cr["x1"] - cr["x0"]) * (cr["y1"] - cr["y0"]))
            ov, worst = 0.0, None
            for b in text_blocks:
                br = b.get("rect") or {}
                if not br:
                    continue
                ix = max(0.0, min(cr["x1"], br.get("x1", 0)) - max(cr["x0"], br.get("x0", 0)))
                iy = max(0.0, min(cr["y1"], br.get("y1", 0)) - max(cr["y0"], br.get("y0", 0)))
                a = ix * iy
                if a <= 0:
                    continue
                ov += a
                ba = max(1e-9, (br.get("x1", 0) - br.get("x0", 0)) * (br.get("y1", 0) - br.get("y0", 0)))
                if worst is None or a / ba > worst[0]:
                    worst = (round(a / ba, 3), str(b.get("role")), b.get("block_id"),
                             (b.get("text") or "")[:40].replace("\n", " "))
            w = max(1e-9, cr["x1"] - cr["x0"])
            h = max(1e-9, cr["y1"] - cr["y0"])
            rows.append({"doc": doc, "page": pg, "region": r.get("region_id"),
                         "reason": r.get("reason"),
                         "crop": {k: round(v, 3) for k, v in cr.items()},
                         "area": round(area, 4), "aspect": round(w / h, 2),
                         "text_overlap_ratio": round(ov / max(1e-9, area), 3),
                         "worst_block": worst,
                         "texts": len(r.get("texts") or []),
                         "crop_meta": (r.get("crop_meta")
                                       or fig_meta.get(int(str(r.get("region_id") or "r0")[1:] or 0)))})
    heavy = [x for x in rows if x["text_overlap_ratio"] >= 0.25]
    thin = [x for x in rows if x["aspect"] > 4 and x["area"] <= 0.05]
    tiny = [x for x in rows if x["area"] <= 0.02]
    res = {"snap": snap, "regions": len(rows), "skipped": skipped,
           "heavy_overlap": len(heavy), "thin_strip": len(thin), "tiny": len(tiny),
           "aspect_median": round(statistics.median([x["aspect"] for x in rows]), 2) if rows else 0,
           "rows": rows}
    out = Path(s.data_dir) / "qa" / f"crop_audit_v{snap}.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    # 人工队列（v1.23.0）：两类进清单，**不假装修好**
    #   ① `fallback` —— 像素自检拒绝了钳制（说明"想切的地方还真有图的墨迹"），保留原矩形；
    #   ② 重叠 ≥25% 且仍未被规则处理的 —— 需要人眼看是不是"版面块 rect 本身虚胖"（多数是）。
    if queue:
        q = []
        for x in rows:
            meta = x.get("crop_meta") or {}
            if (meta.get("mode") == "fallback") or x["text_overlap_ratio"] >= 0.25:
                q.append({**x, "why": ("像素自检拒绝（保留原矩形）" if meta.get("mode") == "fallback"
                                       else "裁图与正文块重叠 ≥25%，需人眼判")})
        (Path(s.data_dir) / "qa" / "crop_manual_queue.json").write_text(
            json.dumps({"count": len(q), "note": "v1.23.0 裁图拟合未能自动处理的部分；"
                                                "fallback=自检拒绝，另一些多为版面块 rect 虚胖（非裁错）",
                        "rows": q}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"人工队列：{len(q)} 例 → data/qa/crop_manual_queue.json")
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
