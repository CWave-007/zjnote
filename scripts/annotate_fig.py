#!/usr/bin/env python3
"""把图内文字热区画到**图卡原图（200 dpi 裁图）**上，供视觉复核。

## 为什么不用整页截图（第二十八轮两次踩坑记录）

1. 第一次：headless `--screenshot` 只拍首屏、页面内滚动不生效 → 图卡没入镜，视觉专员判"看不清"；
2. 第二次：改成在整页截图上画框再裁图 → 图卡在网页里只渲染成 ~567 px 宽，
   里面 5 px 高的文字在任何缩放下都读不出来，视觉专员判"纯白底、只有框、无文字可比对"。

结论：**视觉复核必须用卡片原图**（`render.crop_png` 的 200 dpi 裁图，约 1100–1600 px 宽），
而不是网页截图。热区坐标用 sidecar 里的 `box_page`（页面归一化）按 `crop_rect` 线性映射到裁图里——
这正是前端铺热区用的同一条公式（`rail.js`：`left=(bp[0]-F.x0)/fw`），所以叠出来的框
就是用户看到的框位置。

## 用法

    python3 scripts/annotate_fig.py --doc math.optimization/2609.30914 --page 4
    python3 scripts/annotate_fig.py --doc ... --page 9 --fig 1 --dpi 200

产物：`.work/shots/<tag>-fig<idx>-hot.png`（**叠加了框的卡片原图**）。

着色约定：**红 = 普通热区；蓝 = 宽热区（>0.28 页宽，v1.29.0 分级新增）；灰虚线 = 有意不铺热区的条目**
（`merged` 并框 / 又宽又高的整块框 / 未定位），让视觉专员能判断"漏的到底该不该漏"。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", required=True)
    ap.add_argument("--page", type=int, required=True)
    ap.add_argument("--fig", default="", help="只画某张图卡（fig_idx）；空=全部")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()

    import io
    from PIL import Image, ImageDraw
    from zjnote.config import load_settings
    from zjnote.reading import figures, render

    s = load_settings()
    out = figures.analyze_page(s, None, a.doc, a.page, target="zh", translate=False)
    regs = {r.get("region_id"): r for r in out.get("regions") or []}
    man = out.get("manifest") or []
    tag = a.tag or f"card-{a.doc.split('/')[-1]}-p{a.page}"
    shot = ROOT / ".work" / "shots"
    shot.mkdir(parents=True, exist_ok=True)
    made = []
    for m in man:
        if a.fig != "" and str(m.get("fig_idx")) != str(a.fig):
            continue
        r = regs.get(m.get("region_id"))
        if not r:
            continue
        try:
            png = render.crop_png(s, a.doc, a.page, r.get("rect") or m.get("rect"), dpi=a.dpi)
        except Exception as e:                                  # noqa: BLE001
            print(f"[warn] fig{m.get('fig_idx')} 裁图失败 {type(e).__name__}: {e}")
            continue
        im = Image.open(io.BytesIO(png)).convert("RGB")
        cr = r.get("crop_rect") or r.get("rect") or m.get("rect") or {}
        cw = max(1e-6, float(cr["x1"]) - float(cr["x0"]))
        ch = max(1e-6, float(cr["y1"]) - float(cr["y0"]))
        W, H = im.size
        d = ImageDraw.Draw(im)
        n_hot = n_skip = n_wide = 0
        for t in r.get("texts") or []:
            bp = t.get("box_page")
            if not (isinstance(bp, list) and len(bp) == 4):
                continue
            x0 = (float(bp[0]) - float(cr["x0"])) / cw * W
            x1 = (float(bp[2]) - float(cr["x0"])) / cw * W
            y0 = (float(bp[1]) - float(cr["y0"])) / ch * H
            y1 = (float(bp[3]) - float(cr["y0"])) / ch * H
            if x1 < 0 or y1 < 0 or x0 > W or y0 > H:
                continue
            wide = (float(bp[2]) - float(bp[0])) > 0.28
            if figures.renderable(t):
                n_hot += 1
                n_wide += 1 if wide else 0
                d.rectangle([x0, y0, x1, y1],
                            outline=(0, 90, 255) if wide else (220, 30, 30), width=2)
            else:
                n_skip += 1
                # 灰虚线（手动画短段）：这些条目**有意**不铺热区，让复核能区分"漏"与"故意漏"
                step = 6
                for xx in range(int(x0), int(x1), step):
                    d.line([xx, y0, min(xx + 3, x1), y0], fill=(160, 160, 160), width=1)
                    d.line([xx, y1, min(xx + 3, x1), y1], fill=(160, 160, 160), width=1)
                for yy in range(int(y0), int(y1), step):
                    d.line([x0, yy, x0, min(yy + 3, y1)], fill=(160, 160, 160), width=1)
                    d.line([x1, yy, x1, min(yy + 3, y1)], fill=(160, 160, 160), width=1)
        p = shot / f"{tag}-fig{m.get('fig_idx')}-hot.png"
        im.save(p)
        made.append({"path": str(p.relative_to(ROOT)), "size": [W, H],
                     "hot": n_hot, "wide": n_wide, "skipped": n_skip})
        print(f"[out] {p.relative_to(ROOT)}  {W}x{H}px · 有色框 {n_hot} 个（宽 {n_wide}）"
              f" · 灰虚线 {n_skip} 条")
    print("[info]", json.dumps({"doc": a.doc, "page": a.page, "figs": made}, ensure_ascii=False))
    return 0 if made else 1


if __name__ == "__main__":
    raise SystemExit(main())
