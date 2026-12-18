#!/usr/bin/env python3
"""把侧车的 `crop_rect`/`crop_sha` 与**当前图卡**同步 —— **不调用任何模型**（v1.29.1）。

## 背景

`analyze_page` 会把侧车的 `crop_rect` 与当前图卡矩形按 0.002 页逐坐标比对，不一致就整页重建
（重建会重新 OCR，**花钱**）。而版面缓存版本每升一次（第二十八轮从 234 升到 240），
很多页的图卡矩形会变，于是这些页在全库层面处于"侧车与当前卡不一致"的状态 ——
`qa tasks` 的 **W60** 会报 `desync`，前端也会因为 `IoU(crop, fig)` 不足而拒绝铺热区。

## 为什么不能直接跑 `analyze_page`

那会重新 OCR：实测同样的批量跑一次 ≈ 800 次真实 `figure_ocr` 调用（第二十八轮的真实账单）。
但**多数情况根本不需要重新识别**：图内文字的 `box_page` 是**页面归一化坐标**，与裁图无关；
只要把侧车里的 `crop_rect` 更新成当前卡矩形、`crop_sha` 更新成新裁图的指纹，
热区依然落在正确位置。

## 做法（逐页）

1. 读侧车里的 `manifest[].rect`（每次请求按当前版面现算，是最新的）；
2. 若与 `regions[].crop_rect` 的差 > 0.002：
   - 用新矩形**本地**渲染裁图（`render.crop_png`，不碰模型），拿到新指纹；
   - 更新该 region 的 `crop_rect` / `crop_sha`；
3. 变化才写回（原子写）。

用法：
    python3 scripts/sync_sidecar_crops.py --dry-run     # 先看会改多少页
    python3 scripts/sync_sidecar_crops.py               # 实际同步（零模型调用）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只打印不写盘（默认行为）")
    _guard.add_apply(ap)
    _guard.add_allow_real(ap)
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少页（0=全部）")
    a = ap.parse_args()
    apply_ = _guard.resolve_write(a)
    _guard.gate_write("sync_sidecar_crops", write=apply_, allow_real=a.allow_real)
    from zjnote.config import load_settings
    from zjnote.reading import figures, render

    s = load_settings()
    root = Path(s.data_dir) / "figures"
    pages = fixed_regions = 0
    for f in sorted(root.glob("*/p*.zh.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc, pg = d.get("doc_id"), d.get("page")
        if not doc or not pg:
            continue
        man = {int(m.get("fig_idx") or 0): m for m in (d.get("manifest") or [])}
        changed = False
        for r in d.get("regions") or []:
            i = int(str(r.get("region_id") or "r0")[1:] or 0)
            e = man.get(i)
            if not e:
                continue
            fr = e.get("rect") or {}
            cr = r.get("crop_rect") or {}
            if not fr:
                continue
            if cr and all(abs(float(cr.get(k, 0)) - float(fr.get(k, 0))) <= 0.002
                          for k in ("x0", "y0", "x1", "y1")):
                continue
            # 需要同步：本地重渲裁图拿新指纹（**不调用模型**）
            try:
                png = render.crop_png(s, doc, pg, fr, dpi=200)
            except Exception:
                continue
            r["crop_rect"] = {k: round(float(fr[k]), 4) for k in ("x0", "y0", "x1", "y1")}
            r["crop_sha"] = hashlib.sha1(png).hexdigest()[:16]
            changed = True
            fixed_regions += 1
        if changed:
            pages += 1
            if not apply_:
                print(f"[dry] {f.parent.name}/p{pg}")
            else:
                figures.write_sidecar(f, d)
            if a.limit and pages >= a.limit:
                break
    print(f"{'[dry-run] ' if not apply_ else ''}同步 {pages} 页 · {fixed_regions} 个区域（零模型调用）"
          f"{'' if apply_ else '；加 --apply 才写侧车（写真实库还要 --allow-real）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
