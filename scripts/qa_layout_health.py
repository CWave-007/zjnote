#!/usr/bin/env python3
"""版面健康体检（v1.13.0，T1/V19/V20 的量化底座）：不启 Chrome、只读版面数据。

量四件事（每项都能独立红/绿）：
  1. **隐藏块**：`role=junk` 但正文 ≥40 字 —— 这类块在阅读器里被 CSS 藏掉（用户"缺段"的真因）；
  2. **交叠对**：两块 rect 交叠面积 >较小者 2%（点哪儿都命中大块 → 点击映射错）；
  3. **rect 与自身行并集偏差**：块 rect 与它 `line_from..line_to` 那些行的 bbox 并集之差；
     偏差 >3%（相对块宽/高）说明 rect 被后处理撑大了；
  4. **heading 越界**：heading 角色但长度 >90 或带句末标点（列表项/整句被当标题）。

用法：
  `PYTHONPATH=.pylibs:. python3 scripts/qa_layout_health.py --pages 30 [--docs a,b] [--json out.json]`
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from zjnote.config import load_settings
from zjnote.core import store
from zjnote.reading import layout as L

ROOT = Path(__file__).resolve().parent.parent


def _iou_ratio(a: dict, b: dict) -> float:
    ix = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
    iy = min(a["y1"], b["y1"]) - max(a["y0"], b["y0"])
    if ix <= 0 or iy <= 0:
        return 0.0
    inter = ix * iy
    amin = min((a["x1"] - a["x0"]) * (a["y1"] - a["y0"]),
               (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]))
    return inter / amin if amin > 0 else 0.0


def check_page(settings, conn, doc_id: str, page: int) -> dict:
    own = conn is None
    conn = conn or store.connect(settings)
    row = conn.execute(
        "SELECT lines_json, lv FROM page_layout WHERE doc_id=? AND page=? ORDER BY lv DESC LIMIT 1",
        (doc_id, page)).fetchone()
    if not row or not row["lines_json"]:
        return {"doc_id": doc_id, "page": page, "skipped": "无版面数据"}
    lines = json.loads(row["lines_json"])
    if own:
        conn.close()                     # 先关掉读行的连接，page_blocks 自己开
        conn = None
    pb = L.page_blocks(settings, doc_id, page, conn=None)
    blocks = [b for b in (pb.get("blocks") or []) if not b.get("junk")]
    out = {"doc_id": doc_id, "page": page, "blocks": len(blocks),
           "hidden": [], "overlaps": [], "contains": [], "rect_dev": [], "bad_heading": []}
    for b in blocks:
        t = (b.get("text") or "")
        if b.get("role") == "junk" and len(t) >= 40:
            out["hidden"].append({"block": b["block_id"], "n": len(t),
                                  "head": t[:40]})
        # rect vs 行并集
        lf, lt = b.get("line_from"), b.get("line_to")
        r = b.get("rect") or {}
        if isinstance(lf, int) and isinstance(lt, int) and r:
            seg = [l for l in lines[lf:lt + 1] if (l.get("t") or "").strip()]
            if seg:
                x0 = min(float(l.get("x0") or 0) for l in seg)
                x1 = max(float(l.get("x1") or 0) for l in seg)
                y0 = min(float(l.get("y0") or 0) for l in seg)
                y1 = max(float(l.get("y1") or 0) for l in seg)
                dw = abs(x1 - x0) - (r.get("x1", 0) - r.get("x0", 1))
                dh = abs(y1 - y0) - (r.get("y1", 0) - r.get("y0", 1))
                if abs(dw) > 0.03 or abs(dh) > 0.03:
                    out["rect_dev"].append({"block": b["block_id"],
                                            "dw": round(dw, 3), "dh": round(dh, 3)})
        if b.get("role") == "heading" and (len(t) > 90 or t.strip().endswith((".", "。"))):
            out["bad_heading"].append({"block": b["block_id"], "n": len(t), "head": t[:40]})
    # 交叠分两类：
    #   contain = 一块被另一块**几乎整个包住**（面积比 ≥0.9）→ 这是真缺陷（点哪儿都命中容器）；
    #   touch   = 两块 bbox 有交叠但不构成包含 → 在"整栏块跨两栏"的版面里很常见（bbox 会把
    #            中间区域一起圈进来），本身不算缺陷，只作记录。
    # 多矩形块（跨栏续接）用它的**每一片**参与比较，不用并集（并集必然覆盖半页）
    def _pieces(b):
        rs = b.get("rects")
        return [r for r in rs if r] if isinstance(rs, list) and rs else [b.get("rect") or {}]

    flat = []
    for b in blocks:
        for r in _pieces(b):
            if r:
                flat.append((b, r))
    for i in range(len(flat)):
        for j in range(i + 1, len(flat)):
            bi_, a = flat[i]
            bj_, b2 = flat[j]
            if bi_ is bj_:
                continue
            blocks_i, blocks_j = bi_, bj_
            ratio = _iou_ratio(a, b2)
            if ratio <= 0.02:
                continue
            area_a = (a["x1"] - a["x0"]) * (a["y1"] - a["y0"])
            area_b = (b2["x1"] - b2["x0"]) * (b2["y1"] - b2["y0"])
            big, small = (blocks_i, blocks_j) if area_a >= area_b else (blocks_j, blocks_i)
            inter = ratio * min(area_a, area_b)
            covered = inter / max(1e-9, min(area_a, area_b))
            if covered >= 0.9 and max(area_a, area_b) >= 1.6 * min(area_a, area_b):
                out["contains"].append({"outer": big["block_id"], "inner": small["block_id"],
                                        "ratio": round(ratio, 3)})
            else:
                out["overlaps"].append({"a": blocks_i["block_id"], "b": blocks_j["block_id"],
                                        "ratio": round(ratio, 3)})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=30)
    ap.add_argument("--docs", default="", help="逗号分隔的 doc_id（给定时不看随机）")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    s = load_settings()
    conn = store.connect(s)
    if a.docs:
        docs = [d.strip() for d in a.docs.split(",") if d.strip()]
        rows = []
        for d in docs:
            rows += [dict(r) for r in conn.execute(
                "SELECT doc_id,page FROM page_layout WHERE doc_id=? ORDER BY page LIMIT 12", (d,))]
    else:
        rows = [dict(r) for r in conn.execute(
            "SELECT doc_id,page FROM page_layout ORDER BY random() LIMIT ?", (a.pages,))]
    conn.close()
    res = []
    for r in rows[: max(1, a.pages if not a.docs else len(rows))]:
        try:
            res.append(check_page(s, None, r["doc_id"], r["page"]))
        except Exception as e:
            res.append({"doc_id": r["doc_id"], "page": r["page"],
                        "error": f"{type(e).__name__}: {e}"})
    pages = [x for x in res if not x.get("skipped") and not x.get("error")]
    blocks = sum(x["blocks"] for x in pages)
    hidden = sum(len(x["hidden"]) for x in pages)
    overlaps = sum(len(x["overlaps"]) for x in pages)
    contains = sum(len(x.get("contains") or []) for x in pages)
    dev = sum(len(x["rect_dev"]) for x in pages)
    badhead = sum(len(x["bad_heading"]) for x in pages)
    print(f"页 {len(pages)} / 块 {blocks} | 隐藏块(junk 且有正文) {hidden} | "
          f"包含对 {contains} | 轻交叠 {overlaps} | rect 偏差块 {dev} | heading 越界 {badhead}")
    for x in pages:
        if x["hidden"] or x["rect_dev"] or x["bad_heading"] or x.get("contains"):
            print(f"  - {x['doc_id']} p{x['page']}: hidden {len(x['hidden'])} "
                  f"dev {len(x['rect_dev'])} badhead {len(x['bad_heading'])} "
                  f"contains {len(x.get('contains') or [])} touch {len(x['overlaps'])}")
    if a.json:
        Path(a.json).write_text(json.dumps({"summary": {
            "pages": len(pages), "blocks": blocks, "hidden": hidden, "contains": contains,
            "overlaps": overlaps, "rect_dev": dev, "bad_heading": badhead},
            "pages": res}, ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON →", a.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
