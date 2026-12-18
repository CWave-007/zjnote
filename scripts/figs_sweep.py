#!/usr/bin/env python3
"""图卡全量排查材料生成（v1.25.0，R25-③）。

目标（用户第 3 条）：把**已经翻译过的文章**里"有图题注的页"逐页做成 contact sheet，
交给视觉子代理判定"这页有几张真图（Fig./Figure N）· 我们的图卡抓到了没"，
从而得到 **图识别覆盖率** 与 **漏检/误检清单**（而不是靠算法自证）。

产物：
  data/qa/figs_sweep/pages.json      每页的事实（题注文案 / 卡片数 / 卡片矩形 / 该页缩略图）
  data/qa/figs_sweep/sheet_XX.png    2×3 页缩略图 + 每格标签（论文 p页 · 题注 · 抓到 N 张）
用法：python3 scripts/figs_sweep.py [--docs 20] [--dpi 110]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from PIL import Image, ImageDraw, ImageFont   # noqa: E402

from zjnote.config import load_settings        # noqa: E402
from zjnote.reading import layout as L         # noqa: E402
from zjnote.reading import render              # noqa: E402

CAP_RE = __import__("re").compile(r"^\s*(fig\.?|figure|图)\s*([0-9]+|[IVX]+)", __import__("re").I)


def _font(size: int = 12):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def main() -> int:
    docs_limit, dpi = 0, 110
    for a in sys.argv[1:]:
        if a.startswith("--docs="):
            docs_limit = int(a.split("=")[1])
        if a.startswith("--dpi="):
            dpi = int(a.split("=")[1])
    s = load_settings()
    tr_root = Path(s.data_dir) / "translations"
    docs = sorted([d.name.replace("__", "/") for d in tr_root.iterdir() if d.is_dir()])
    if docs_limit:
        docs = docs[:docs_limit]
    out = Path(s.data_dir) / "qa" / "figs_sweep"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("sheet_*.png"):
        old.unlink()
    pages = []
    for i, doc in enumerate(docs, 1):
        tdir = tr_root / doc.replace("/", "__")
        page_nums = sorted({int(p.stem[1:]) for p in tdir.glob("p*.json") if p.stem[1:].isdigit()})
        for pg in page_nums:
            try:
                pb = L.page_blocks(s, doc, pg)
            except Exception:
                continue
            blocks = pb.get("blocks") or []
            caps = [(b.get("text") or "").strip() for b in blocks
                    if b.get("role") == "caption" and CAP_RE.match((b.get("text") or "").strip())]
            figs = [b for b in blocks if b.get("unit") == "figure" and b.get("fig")]
            if not caps:
                continue
            pages.append({"doc": doc, "page": pg, "captions": caps[:4],
                          "caption_n": len(caps), "cards": len(figs),
                          "card_rects": [{k: round(float((b.get("fig") or {}).get(k) or 0), 3)
                                          for k in ("x0", "y0", "x1", "y1")} for b in figs],
                          "card_kinds": [str((b.get("fig") or {}).get("kind") or "") for b in figs]})
        if i % 10 == 0:
            print(f"  … 扫描 {i}/{len(docs)} 篇，累及 {len(pages)} 个题注页", flush=True)
    (out / "pages.json").write_text(json.dumps({"docs": len(docs), "pages": pages},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    # 拼图：2 列 × 3 行，每格 = 一个题注页缩略图 + 标签
    tile_w, tile_h, cols, rows = 560, 740, 2, 3
    per = cols * rows
    font, small = _font(13), _font(11)
    sheets = []
    for si in range(0, len(pages), per):
        chunk = pages[si:si + per]
        sheet = Image.new("RGB", (cols * tile_w, rows * (tile_h + 42)), "white")
        dr = ImageDraw.Draw(sheet)
        tiles = []
        for ti, it in enumerate(chunk):
            cx, cy = ti % cols, ti // cols
            ox, oy = cx * tile_w, cy * (tile_h + 42)
            try:
                raw = render.page_png(s, it["doc"], it["page"], dpi=dpi)
                import io
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((tile_w - 10, tile_h - 10))
                sheet.paste(im, (ox + 5, oy + 5))
            except Exception:
                dr.text((ox + 8, oy + 8), "(页面渲染失败)", fill="#c00", font=font)
            cap0 = (it["captions"][0] if it["captions"] else "")[:56].replace("\n", " ")
            dr.rectangle([ox, oy + tile_h, ox + tile_w, oy + tile_h + 42], fill="#eef2f8")
            dr.text((ox + 6, oy + tile_h + 3),
                    f"#{si + ti + 1} {it['doc'][:30]} p{it['page']} · 题注 {it['caption_n']} 个 ·"
                    f" 抓到卡片 {it['cards']} 张", fill="#111", font=small)
            dr.text((ox + 6, oy + tile_h + 19), f"题注: {cap0}", fill="#444", font=small)
            tiles.append({"n": si + ti + 1, **it})
        name = f"sheet_{si // per + 1:02d}.png"
        sheet.save(out / name, quality=90)
        sheets.append({"sheet": str(out / name), "tiles": tiles})
    (out / "index.json").write_text(json.dumps({"pages": len(pages), "sheets": len(sheets),
                                                "detail": sheets}, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    zero = [p for p in pages if p["cards"] == 0]
    print(json.dumps({"docs": len(docs), "caption_pages": len(pages),
                      "pages_with_zero_card": len(zero), "sheets": len(sheets),
                      "dir": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
