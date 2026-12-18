#!/usr/bin/env python3
"""逐页图卡取证（只读，零 LLM）——用户点名页面的 v1.26 基线 vs 当前 v1.27 对比。

用途：用户报的每一页（QIEO p6/p7、PipeDRAM p3/p4/p6/p8/p12/p13、DDR5 p3、SCORAS p1/p4/p10/p11）
都需要"当前版面到底成什么样"的**可核对证据**，而不是聚合指标。

输出（每页）：
  · 当前卡：idx / kind / crop_mode / rect / 与正文块重叠比例 / 卡内文本条数
  · 基线卡：v126 侧车 regions 的 crop_rect（v1.26 的卡几何）与同 idx 的 IoU
  · 覆盖判定：fig 缺失（页面有 caption 文本却没有卡）/ caption 落进正文块 / 卡盖住正文

用法：
  python3 scripts/fig_regress_dump.py [--baseline data/qa/figtext_ab/v126-before-figures]
     [--out data/qa/fig_regress_dump.json] [--json]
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

TARGETS = {
    "math.optimization/2609.30914": [6, 7],                       # QIEO
    "ml.efficiency/2609.30998": [3, 4, 5, 6, 7, 8, 12, 13],       # PipeDRAM
    "ml.hardware/2609.36111": [3],                                # DDR5
    "ml.compression/2609.36763": [1, 4, 10, 11],                   # SCORAS
}
_PROSE = ("body", "heading", "reference")
_CAP = ("figure", "table", "fig", "table_caption", "fig_caption")


def _rect(r):
    if not r:
        return None
    try:
        return {k: round(float(r.get(k) or 0), 3) for k in ("x0", "y0", "x1", "y1")}
    except Exception:
        return None


def _inter(a, b):
    return max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])) * \
        max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))


def _iou(a, b):
    i = _inter(a, b)
    if i <= 0:
        return 0.0
    ua = ((a["x1"] - a["x0"]) * (a["y1"] - a["y0"]) +
          (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]) - i)
    return i / max(1e-9, ua)


def dump_page(s, doc: str, pg: int, base: Path) -> dict:
    pb = L.page_blocks(s, doc, pg) or {}
    blocks = pb.get("blocks") or []
    cards, prose = [], []
    for b in blocks:
        r = _rect(b.get("rect"))
        role = str(b.get("role") or "")
        txt = str(b.get("text") or "")
        if role in _PROSE or b.get("junk") is False and role in _PROSE:
            prose.append({"role": role, "rect": r, "words": len(txt.split()),
                          "text": txt[:90]})
        f = b.get("fig") or {}
        if f.get("idx") is None:
            continue
        cr = _rect(f)
        ov = 0.0
        if cr:
            area = max(1e-9, (cr["x1"] - cr["x0"]) * (cr["y1"] - cr["y0"]))
            ov = round(min(1.0, sum(_inter(cr, p["rect"]) for p in prose if p["rect"]) / area), 3)
        cards.append({"idx": int(f["idx"]), "kind": f.get("kind"),
                      "crop": f.get("crop_mode"), "rect": cr,
                      "prose_overlap": ov,
                      "caption": str(b.get("text") or "")[:80],
                      "junk": bool(b.get("junk"))})
    # 基线（v1.26 侧车里的 crop_rect）
    bmap = {}
    bp = base / doc.replace("/", "__") / f"p{pg}.zh.json"
    if bp.is_file():
        try:
            before = json.loads(bp.read_text(encoding="utf-8"))
            for r in before.get("regions") or []:
                rid = str(r.get("region_id") or "")
                if rid.startswith("r") and rid[1:].isdigit():
                    bmap[int(rid[1:])] = {
                        "rect": _rect(r.get("crop_rect") or r.get("rect")),
                        "texts": len(r.get("texts") or []),
                        "translated": sum(1 for t in (r.get("texts") or []) if t.get("target")),
                    }
        except Exception as e:                                  # noqa: BLE001
            bmap = {}
            pb["baseline_error"] = f"{type(e).__name__}: {e}"
    for c in cards:
        b = bmap.get(c["idx"])
        c["iou_vs_v126"] = round(_iou(b["rect"], c["rect"]), 3) if (b and b["rect"] and c["rect"]) else None
        c["v126_texts"] = b["texts"] if b else None
        c["v126_translated"] = b["translated"] if b else None
    caps = [p for p in prose if any(k in (p["text"] or "").lower()[:14] for k in _CAP)]
    return {"doc": doc, "page": pg, "blocks": len(blocks), "cards": cards,
            "cards_n": len(cards), "baseline_cards_n": len(bmap),
            "caption_like_prose": caps,
            "fig_text_blocks": sum(1 for b in blocks if str(b.get("role")) == "figure"),
            "has_text_layer": bool(pb.get("text_layer", True))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default="data/qa/figtext_ab/v126-before-figures")
    ap.add_argument("--out", default="data/qa/fig_regress_dump.json")
    ap.add_argument("--json", action="store_true", help="只打印 JSON")
    a = ap.parse_args()
    s = load_settings()
    base = Path(a.baseline) if Path(a.baseline).is_absolute() else ROOT / a.baseline
    rows = []
    for doc, pages in TARGETS.items():
        for pg in pages:
            try:
                rows.append(dump_page(s, doc, pg, base))
            except Exception as e:                              # noqa: BLE001
                rows.append({"doc": doc, "page": pg, "error": f"{type(e).__name__}: {e}"})
    out = Path(a.out) if Path(a.out).is_absolute() else ROOT / a.out
    out.write_text(json.dumps({"baseline": str(base), "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for r in rows:
        if r.get("error"):
            print(f"{r['doc']} p{r['page']}: ERROR {r['error']}")
            continue
        print(f"\n=== {r['doc']} p{r['page']} · 卡 {r['cards_n']}（v126 基线 {r['baseline_cards_n']}）"
              f" · 正文块 {len(r['caption_like_prose'])} 疑似题注")
        for c in r["cards"]:
            print(f"   r{c['idx']:<3} {str(c['kind']):<7} crop={str(c['crop']):<8}"
                  f" rect={c['rect']} 正文重叠={c['prose_overlap']}"
                  f" IoU(v126)={c['iou_vs_v126']} v126文本={c['v126_texts']}"
                  f" | {c['caption'][:34]}")
        for c in r["caption_like_prose"]:
            print(f"   [正文块] {c['role']} {c['rect']} · {c['text'][:60]}")
    print(f"\n[out] {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
