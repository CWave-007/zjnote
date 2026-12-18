#!/usr/bin/env python3
"""热区框的**像素质量**度量（v1.29.0 / 第二十八轮，P3 配套）。

## 为什么需要（视觉专员连问三次之后）

热区框"贴不贴合文字"过去只能靠人眼看截图判。第二十八轮视觉复核给出的三条指控
（`f(z)=…` 无框、`All solvers …` 被漏、`y [m]` 框被拉宽、空白小框）互相矛盾，
而 sidecar 里那几条的 `renderable` 全是 True —— 说明**肉眼判读不可靠，必须量化**。

这里直接量：把图区按 200 dpi 裁成位图，逐条热区在**它自己的框内**统计墨迹：
* `ink`   = 框内墨迹像素占比（≈0 ⇒ 框里没字 = 空白框，悬停只会弹一个空提示）；
* `fill`  = 框内墨迹的水平跨度 / 框宽（≪1 ⇒ 框比文字宽出一大截 = 拉宽的框）；
* `cov`   = 墨迹面积 / 框面积（辅助判断"框是不是只有一条线"）。

判据（本轮口径，来自实测分布而不是拍脑袋）：
* **空白框**：`ink < 0.5%`；
* **拉宽框**：`fill < 0.45`；
* **细条框**：框高 < 6 px（200 dpi 下不可能装下一行字）。

## 用法

    python3 scripts/fig_box_quality.py                       # 点名 4 篇
    python3 scripts/fig_box_quality.py --docs a/b,c/d --dpi 150
    python3 scripts/fig_box_quality.py --tsv data/diag/box_quality.tsv
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

NAMED = ["math.optimization/2609.30914", "ml.efficiency/2609.30998",
         "ml.hardware/2609.36111"]


def main() -> int:
    import io
    import numpy as np
    from PIL import Image
    from zjnote.config import load_settings
    from zjnote.reading import figures, render

    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default=",".join(NAMED))
    ap.add_argument("--pages", default="", help="只跑这些页（配合单篇）")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--tsv", default="")
    ap.add_argument("--all-pages", action="store_true",
                    help="连没有侧车的页也分析（默认**只跑已有侧车的页**，避免顺手造出"
                         "一堆 stage=recognized 的空侧车——本轮实测被自己坑过一次）")
    ap.add_argument("--fix", action="store_true",
                    help="顺带给空白框打 box_empty 并回写侧车（只改标记，不动 OCR 结果）")
    _guard.add_allow_real(ap)
    ap.add_argument("--ink", type=float, default=0.005, help="空白框阈值（框内墨迹占比）")
    ap.add_argument("--fill", type=float, default=0.45, help="拉宽框阈值（墨迹跨度/框宽）")
    a = ap.parse_args()
    # P1-9b：只有 --fix 会写侧车；写真实库还要 --allow-real
    _guard.gate_write("fig_box_quality", write=a.fix, allow_real=a.allow_real)
    s = _guard.settings_for_script("fig_box_quality", write=False)
    docs = [x.strip() for x in a.docs.split(",") if x.strip()]
    rows: list[dict] = []
    for doc in docs:
        domain, pid = doc.split("/", 1)
        import zjnote.core.store as store
        conn = store.connect(s, readonly=not a.fix)  # P1-9b：dry-run 只读打开
        try:
            n = conn.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                             (doc,)).fetchone()[0]
        finally:
            conn.close()
        pages = [int(x) for x in a.pages.split(",") if x.strip()] or list(range(1, n + 1))
        if not a.all_pages and not a.pages:
            pages = [pg for pg in pages
                     if figures._sidecar_path(s, doc, pg, "zh").exists()]
        for pg in pages:
            try:
                out = figures.analyze_page(s, None, doc, pg, target="zh", translate=False,
                                          persist=bool(a.fix))  # P1-9b：--fix 才写侧车
            except Exception as e:                              # noqa: BLE001
                print(f"[warn] {pid} p{pg} 分析失败 {type(e).__name__}: {e}")
                continue
            if a.fix and out.get("regions"):
                _n = figures.mark_empty_boxes(s, doc, pg, out["regions"])
                if _n:
                    # ⚠️ 这里**绝不能**调 `build_manifest(out, [], ...)`——传空 pairs 会把侧车里
                    # 的 `manifest` 整个写成 `[]`（本轮踩过：5 个侧车被写坏，事后已修复）。
                    # manifest 由 `analyze_page` 在每次响应时按**当前图卡**重算，这里只管标记。
                    figures._sidecar_path(s, doc, pg, "zh").write_text(
                        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
                    print(f"[fix] {pid} p{pg} 标了 {_n} 个空白框并回写侧车")
            regs = {r.get("region_id"): r for r in out.get("regions") or []}
            for m in out.get("manifest") or []:
                r = regs.get(m.get("region_id"))
                if not r or not (r.get("texts") or []):
                    continue
                try:
                    png = render.crop_png(s, doc, pg, r.get("rect") or m.get("rect"), dpi=a.dpi)
                    im = Image.open(io.BytesIO(png)).convert("L")
                except Exception:                               # noqa: BLE001
                    continue
                arr = np.asarray(im)
                H, W = arr.shape
                ink_all = arr < 200
                cr = r.get("crop_rect") or r.get("rect") or m.get("rect") or {}
                cw = max(1e-6, float(cr["x1"]) - float(cr["x0"]))
                chh = max(1e-6, float(cr["y1"]) - float(cr["y0"]))
                for t in r.get("texts") or []:
                    if not figures.renderable(t):
                        continue
                    bp = t.get("box_page")
                    if not (isinstance(bp, list) and len(bp) == 4):
                        continue
                    x0 = int((float(bp[0]) - float(cr["x0"])) / cw * W)
                    x1 = int((float(bp[2]) - float(cr["x0"])) / cw * W)
                    y0 = int((float(bp[1]) - float(cr["y0"])) / chh * H)
                    y1 = int((float(bp[3]) - float(cr["y0"])) / chh * H)
                    x0, x1 = max(0, x0), min(W, x1)
                    y0, y1 = max(0, y0), min(H, y1)
                    if x1 <= x0 or y1 <= y0:
                        continue
                    sub = ink_all[y0:y1, x0:x1]
                    ink = float(sub.mean()) if sub.size else 0.0
                    cols = np.where(sub.any(axis=0))[0]
                    fill = (float(cols[-1] - cols[0] + 1) / sub.shape[1]) if cols.size else 0.0
                    rows.append({"doc": doc, "page": pg, "region": r.get("region_id"),
                                 "w_px": x1 - x0, "h_px": y1 - y0,
                                 "ink": round(ink, 4), "fill": round(fill, 3),
                                 "wide": bool((float(bp[2]) - float(bp[0])) > 0.28),
                                 "snap": str(t.get("snap") or ""),
                                 "src": str(t.get("source") or "")[:60]})

    empty = [r for r in rows if r["ink"] < a.ink]
    wideish = [r for r in rows if r["fill"] < a.fill]
    thin = [r for r in rows if r["h_px"] < 6]
    print(f"[boxes] {len(rows)} 个热区框（dpi {a.dpi}）")
    print(f"[空白框 ink<{a.ink}] {len(empty)}  ({len(empty)/max(1,len(rows)):.1%})")
    for r in empty[:10]:
        print(f"   {r['doc'].split('/')[-1]} p{r['page']} {r['region']} "
              f"{r['w_px']}x{r['h_px']} ink={r['ink']} snap={r['snap']} {r['src']!r}")
    print(f"[拉宽框 fill<{a.fill}] {len(wideish)}  ({len(wideish)/max(1,len(rows)):.1%})")
    for r in wideish[:10]:
        print(f"   {r['doc'].split('/')[-1]} p{r['page']} {r['region']} "
              f"{r['w_px']}x{r['h_px']} fill={r['fill']} ink={r['ink']} {r['src']!r}")
    print(f"[细条框 h<6px] {len(thin)}")
    if a.tsv:
        p = ROOT / a.tsv
        p.parent.mkdir(parents=True, exist_ok=True)
        head = "doc\tpage\tregion\tw_px\th_px\tink\tfill\twide\tsnap\tsrc"
        p.write_text(head + "\n" + "\n".join(
            f"{r['doc']}\t{r['page']}\t{r['region']}\t{r['w_px']}\t{r['h_px']}\t"
            f"{r['ink']}\t{r['fill']}\t{r['wide']}\t{r['snap']}\t{r['src']}" for r in rows) + "\n",
            encoding="utf-8")
        print(f"[tsv] {p.relative_to(ROOT)}")
    print("[json]", json.dumps({"boxes": len(rows), "empty": len(empty),
                                "wideness": len(wideish), "thin": len(thin)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
