#!/usr/bin/env python3
"""图卡**几何** A/B（v1.27.0，零 LLM 成本）——先查几何，再决定要不要花钱重算图内文字。

背景：图内文字重算是 LLM 密集型（实测 8 并发 ~7 页/分、1300 页 ≈3 h + 真金白银）。
但"卡被框错了"这件事**不需要**跑 LLM：卡几何来自 `page_blocks`（版面层），
而 v1.26 的卡几何就存在备份侧车 `texts_ab/v127-before-figures/*/pN.zh.json` 的 `crop_rect` 里。
所以先用几何 A/B 把所有"几何变差"的页捞干净、修完，**再**做一次图内文字重算，
避免"重算两遍、两遍都白花钱"。

判据：
  · 每页按 region_id 对齐（`r<idx>` ↔ `fig.idx`）；只在**两边都有该 region**时比较几何；
  · `iou` 用归一化 rect 算；
  · 额外标出"越界卡"（x1>0.995 或 x0<0.005 或 y1>0.995）与"超大卡"（高>0.35 页高或面积>0.12 页面积）；
  · 文本条数变化只做参考（重算前是旧文本，不能当结论）。

用法：
  python3 scripts/fig_geometry_ab.py [--limit N] [--out data/qa/fig_geometry_ab.json]
     [--baseline data/qa/figtext_ab/v127-before-figures]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.reading import layout as L      # noqa: E402


def _rect(r: dict | None) -> dict | None:
    if not r:
        return None
    try:
        return {k: float(r.get(k) or 0) for k in ("x0", "y0", "x1", "y1")}
    except Exception:
        return None


def _iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
    iy = max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    ua = ((a["x1"] - a["x0"]) * (a["y1"] - a["y0"]) + (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])
          - inter)
    return inter / max(1e-9, ua)



# 正文类块（卡框到它们身上 = 把正文吸进图里，用户抱怨的正是这个）
_PROSE_ROLES = ("body", "heading", "reference")


def _inter(a: dict, b: dict) -> float:
    return max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])) * \
        max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))


def _prose_overlap(rect: dict, blocks: list[dict]) -> float:
    """卡矩形与"正文类块"的重叠面积 / 卡面积（0=干净，1=整张卡盖在正文上）。"""
    area = max(1e-9, (rect["x1"] - rect["x0"]) * (rect["y1"] - rect["y0"]))
    hit = 0.0
    for b in blocks:
        if b.get("role") not in _PROSE_ROLES:
            continue
        r = _rect(b.get("rect"))
        if not r:
            continue
        hit += _inter(rect, r)
    return round(min(1.0, hit / area), 3)

def _odd(r: dict) -> str:
    """越界/超大卡判定（返回原因串，正常返回空串）。"""
    if r["x1"] > 0.995 or r["x0"] < 0.005 or r["y1"] > 0.995 or r["y0"] < 0.005:
        return "越界"
    h = r["y1"] - r["y0"]
    w = r["x1"] - r["x0"]
    if h > 0.35:
        return f"超高 {h:.2f}"
    if h * w > 0.12:
        return f"超大 {h * w:.3f}"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default="data/qa/figtext_ab/v127-before-figures")
    ap.add_argument("--out", default="data/qa/fig_geometry_ab.json")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--iou", type=float, default=0.90, help="低于该 IoU 视为几何变化")
    ap.add_argument("--sample", type=int, default=0, help="随机抽 N 页（0=全量）")
    ap.add_argument("--seed", type=int, default=20261109)
    ap.add_argument("--fresh", action="store_true",
                    help="先清该页 blocks_json 再算（换规则/换开关时必须加，否则命中旧缓存）")
    args = ap.parse_args()
    s = load_settings()
    base = (ROOT / args.baseline) if not Path(args.baseline).is_absolute() else Path(args.baseline)
    todo: list[tuple[str, int]] = []
    for png in sorted((ROOT / "data" / "figures").glob("*/p*_*.png")):
        stem = png.name.split("_")[0]
        if not stem.startswith("p") or not stem[1:].isdigit():
            continue
        doc = png.parent.name.replace("__", "/")
        todo.append((doc, int(stem[1:])))
    todo = sorted(set(todo))
    if args.limit:
        todo = todo[: args.limit]
    if args.sample and len(todo) > args.sample:
        import random as _r
        _r.seed(args.seed)
        todo = sorted(_r.sample(todo, args.sample))
    print(f"[geom-ab] {len(todo)} 页 · 基线 {base}", flush=True)
    rows: list[dict] = []
    t0 = time.time()
    for i, (doc, pg) in enumerate(todo, 1):
        before = None
        bp = base / doc.replace("/", "__") / f"p{pg}.zh.json"
        if bp.is_file():
            try:
                before = json.loads(bp.read_text(encoding="utf-8"))
            except Exception:
                before = None
        bmap = {}
        for r in (before or {}).get("regions") or []:
            rid = str(r.get("region_id") or "")
            if rid.startswith("r") and rid[1:].isdigit():
                bmap[int(rid[1:])] = _rect(r.get("crop_rect") or r.get("rect"))
        if args.fresh:
            try:
                from zjnote.core import store as _st
                _c = _st.connect(s)
                _c.execute("UPDATE page_layout SET blocks_json=NULL WHERE doc_id=? AND page=?",
                           (doc, pg))
                _c.commit()
                _c.close()
            except Exception:
                pass
        try:
            pb = L.page_blocks(s, doc, pg)
        except Exception as e:                                   # noqa: BLE001
            rows.append({"doc": doc, "page": pg, "error": f"{type(e).__name__}: {e}"})
            continue
        blocks_all = pb.get("blocks") or []
        cards = []
        for b in pb.get("blocks") or []:
            f = b.get("fig") or {}
            if f.get("idx") is None:
                continue
            r = _rect(f)
            cards.append({"idx": int(f["idx"]), "kind": f.get("kind"),
                          "crop": f.get("crop_mode"), "rect": r, "odd": _odd(r) if r else "无 rect"})
        amap = {c["idx"]: c for c in cards}
        cmp_items = []
        for idx, c in amap.items():
            b = bmap.get(idx)
            if not b or not c["rect"]:
                continue
            ov_b = _prose_overlap(b, blocks_all)
            ov_a = _prose_overlap(c["rect"], blocks_all)
            cmp_items.append({"idx": idx, "iou": round(_iou(b, c["rect"]), 3),
                              "before": b, "after": c["rect"], "kind": c["kind"],
                              "odd": c["odd"],
                              "prose_before": ov_b, "prose_after": ov_a,
                              "verdict": ("better" if ov_a < ov_b - 0.05 else
                                          "worse" if ov_a > ov_b + 0.05 else "same")})
        worst = min((x["iou"] for x in cmp_items), default=None)
        rows.append({"doc": doc, "page": pg, "before_regions": len(bmap), "cards": cards,
                     "cmp": cmp_items, "worst_iou": worst,
                     "changed": bool(cmp_items) and worst is not None and worst < args.iou,
                     "odd": [c for c in cards if c["odd"]]})
        if i % 100 == 0:
            el = time.time() - t0
            print(f"  [{i}/{len(todo)}] {el:.0f}s · 变化页 {sum(1 for r in rows if r.get('changed'))} "
                  f"· 异常卡 {sum(len(r.get('odd') or []) for r in rows)}", flush=True)
    ok = [r for r in rows if "error" not in r]
    changed = [r for r in ok if r.get("changed")]
    odd = [r for r in ok if r.get("odd")]
    missing = [r for r in ok if not r.get("cmp") and r.get("cards")]
    summary = {
        "pages": len(ok), "errors": len(rows) - len(ok),
        "pages_with_cards": sum(1 for r in ok if r.get("cards")),
        "cards": sum(len(r.get("cards") or []) for r in ok),
        "changed_pages": len(changed), "changed_cards": sum(
            1 for r in changed for x in r["cmp"] if x["iou"] < args.iou),
        "odd_cards": sum(len(r.get("odd") or []) for r in ok),
        "odd_pages": len(odd),
        "no_comparable": len(missing),
        "mean_iou": round(sum(x["iou"] for r in ok for x in r.get("cmp") or []) /
                          max(1, sum(len(r.get("cmp") or []) for r in ok)), 3),
        # 几何质量的方向性证据（零 LLM）：卡与"正文类块"的重叠比例，越低越好
        "prose_overlap_cards": sum(len(r.get("cmp") or []) for r in ok),
        "prose_before_sum": round(sum(x["prose_before"] for r in ok for x in r.get("cmp") or []), 1),
        "prose_after_sum": round(sum(x["prose_after"] for r in ok for x in r.get("cmp") or []), 1),
        "verdict": {
            "better": sum(1 for r in ok for x in r.get("cmp") or [] if x.get("verdict") == "better"),
            "worse": sum(1 for r in ok for x in r.get("cmp") or [] if x.get("verdict") == "worse"),
            "same": sum(1 for r in ok for x in r.get("cmp") or [] if x.get("verdict") == "same"),
        },
        "seconds": round(time.time() - t0, 1),
    }
    out = (ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print("[summary]", json.dumps(summary, ensure_ascii=False))
    print("[out]", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
