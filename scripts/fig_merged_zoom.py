#!/usr/bin/env python3
"""`merged` 解除条目的**单条目特写**（v1.37.1 · M3 视觉核验，第二版）。

为什么不用整图：第一版把整张图区缩到 900 px 宽，一条标签的框只有 60 px、框线 2 px，
视觉专员在压缩图上判"框只罩住左半"这类细节必然出错。这一版对**每一条**被收紧的条目
单独取一块"框周围 3 倍范围"的特写，放大到 400 px 宽，框与文字的相对位置一目了然。

用法：
  python3 scripts/fig_merged_zoom.py --doc machine_learning/2609.14643 --pages 7 --per-sheet 6

产物：data/qa/figmerged/zoom_<doc>_p<page>_<k>.png（网格拼图，每格带序号 + 原文/译文）
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from PIL import Image, ImageDraw, ImageFont          # noqa: E402

from zjnote.config import load_settings              # noqa: E402
from zjnote.reading import render as REN             # noqa: E402

OUT = ROOT / "data" / "qa" / "figmerged"
CELL_W, CELL_H = 400, 200
RED = (215, 15, 15)


def _font(size: int = 13):
    # ⚠️ 必须用带中文字形的字体：DejaVuSans 没有 CJK，译文会渲染成一排方块 `□`
    # （第二轮视觉复核就是被这个坑掉的 —— 它照着方块判"译文不可见"）。
    for p in ("/home/cbw/.fonts/NotoSansSC.otf",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:                          # noqa: BLE001
                pass
    return ImageFont.load_default()


def _zoom(settings, doc: str, page: int, box: list[float], pad_mul: float = 3.0):
    """取"框周围 pad_mul 倍框宽"的页区域，返回放大后的 (img, 框在 img 里的像素框)。"""
    x0, y0, x1, y1 = box
    w = max(1e-4, x1 - x0)
    h = max(1e-4, y1 - y0)
    px = max(w * pad_mul, 0.06)
    py = max(h * pad_mul, 0.012)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    r = {"x0": max(0.0, cx - px), "y0": max(0.0, cy - py),
         "x1": min(1.0, cx + px), "y1": min(1.0, cy + py)}
    png = REN.crop_png(settings, doc, page, r, dpi=300)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    # **cover**（先等比放大到"至少填满"再居中裁）而不是 contain：
    # contain 会把宽扁的裁剪区压成很矮的一条，字小到无法判 1–2 px 贴合度
    # （第二轮复核 #2/#3/#4 判"看不清"就是这个原因）。
    scale = max(CELL_W / img.width, CELL_H / img.height)
    # ⚠️ 必须把**缩放后的画布尺寸**存下来（sw/sh），框坐标要按它换算再减去裁剪偏移。
    # 踩过的坑：这里曾把坐标映射写成 `nw = CELL_W`，而实际画布是 sw×sh（比 CELL 大），
    # 于是框被算到画布外 —— 图 1 一个红框像素都没有、图 2 只剩左边缘一条残片
    # （视觉专员用"精确色 (215,15,15) 像素数 = 0"当场证伪）。
    sw, sh = max(1, int(img.width * scale)), max(1, int(img.height * scale))
    img = img.resize((sw, sh), Image.LANCZOS)
    ox, oy = max(0, (sw - CELL_W) // 2), max(0, (sh - CELL_H) // 2)
    img = img.crop((ox, oy, ox + CELL_W, oy + CELL_H))
    rw = max(1e-9, r["x1"] - r["x0"])
    rh = max(1e-9, r["y1"] - r["y0"])
    bx = [(x0 - r["x0"]) / rw * sw - ox, (y0 - r["y0"]) / rh * sh - oy,
          (x1 - r["x0"]) / rw * sw - ox, (y1 - r["y0"]) / rh * sh - oy]
    return img, bx


def main() -> int:
    doc, pages, per = "", [], 6
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--doc":
            doc = argv[i + 1]
        elif a == "--pages":
            pages = [int(x) for x in argv[i + 1].split(",") if x.strip()]
        elif a == "--per-sheet":
            per = int(argv[i + 1])
    if not doc or not pages:
        print(__doc__)
        return 2
    s = load_settings()
    items = []
    for pg in pages:
        side = Path(s.data_dir) / "figures" / doc.replace("/", "__") / f"p{pg}.zh.json"
        if not side.is_file():
            continue
        data = json.loads(side.read_text(encoding="utf-8"))
        for r in data.get("regions") or []:
            for t in r.get("texts") or []:
                if t.get("box_tightened") is not True:
                    continue
                bp = t.get("box_page") or []
                if len(bp) != 4:
                    continue
                items.append({"page": pg, "box": [float(v) for v in bp],
                              "src": str(t.get("source") or ""),
                              "tgt": str(t.get("target") or "")})
    if not items:
        print("该文档这几页没有 box_tightened 的条目")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    cols, rows = 2, max(1, (per + 1) // 2)
    made = []
    for k in range(0, len(items), per):
        chunk = items[k:k + per]
        sheet = Image.new("RGB", (CELL_W * cols + 12, (CELL_H + 26) * rows + 8), (255, 255, 255))
        d = ImageDraw.Draw(sheet)
        f = _font(12)
        for i, it in enumerate(chunk):
            cx = (i % cols) * (CELL_W + 8) + 4
            cy = (i // cols) * (CELL_H + 26) + 22
            img, bx = _zoom(s, doc, it["page"], it["box"])
            sheet.paste(img, (cx, cy))
            d.rectangle([cx + bx[0], cy + bx[1], cx + bx[2], cy + bx[3]], outline=RED, width=2)
            d.text((cx, cy - 15), f"#{i+1} p{it['page']}  {it['src'][:26]}", fill=(120, 0, 0), font=f)
            d.text((cx, cy + CELL_H + 2), f"    -> {it['tgt'][:30]}", fill=(50, 50, 50), font=f)
        # **自检**：纯色红框像素必须真的存在（否则就是"送了一张没有框的图"给视觉专员，
        # 第三轮复核正是这么被浪费掉的）。红线周长 ≈ 2*(w+h)，按 2 px 粗估下限 40。
        _red = sum(1 for px in sheet.convert("RGB").getdata() if px == RED)
        if _red < 40:
            raise RuntimeError(f"自检失败：{p.name} 里只有 {_red} 个红框像素，框没画上")
        p = OUT / f"zoom_{doc.replace('/', '_')}_p{pages[0]}_{k // per}.png"
        sheet.save(p)
        made.append({"sheet": str(p.relative_to(ROOT)), "n": len(chunk),
                     "items": [{"src": x["src"], "tgt": x["tgt"], "page": x["page"]} for x in chunk]})
        print(json.dumps(made[-1], ensure_ascii=False))
    (OUT / "zoom_index.json").write_text(json.dumps(made, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
