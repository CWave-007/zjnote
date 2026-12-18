#!/usr/bin/env python3
"""段落切分的**视觉验收图**（v1.38.0 · R1；供视觉专员判定段界）。

为什么需要这张图：段落切分是纯几何判定，A/B 只能给"块数变化"，
"这个段界到底对不对"必须看像素 —— 用户原话是"段落细节瑕疵极多，必须配合视觉子代理闭环"。

图上：
  · 左半 = 原页面；右半 = 同一页 + **段落框**
  · 每个正文块一个**矩形框**，左上角标号 `#1 #2 …`，框的颜色按角色区分：
      蓝 = body，绿 = heading，紫 = title，灰 = 其它（题注/表格等）
  · **每个框的上边界就是"段的起点"** —— 视觉专员要判的就是"这条线是不是真的在段首"

判据（给视觉专员）：
  ① 每条**蓝框的上边线**是否落在原文的**段首**（而不是句子中间）；
  ② 有没有**同一段被切成两个蓝框**（两框之间是正常行距、且下一框以小写词/续句开头）；
  ③ 有没有**两段被并进一个蓝框**（框内出现了两个"段首"特征：编号/转折词/上一行不满）。

用法：
  python3 scripts/para_sheet.py --doc ml.agent/2611.17320 --pages 1,2
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from PIL import Image, ImageDraw, ImageFont          # noqa: E402

from zjnote.config import load_settings              # noqa: E402
from zjnote.reading import layout as L               # noqa: E402
from zjnote.reading import render as REN             # noqa: E402

OUT = ROOT / "data" / "qa" / "parasplit"
COLORS = {"body": (20, 90, 215), "heading": (20, 150, 60), "title": (150, 40, 190)}
GREY = (120, 120, 120)


def _font(size: int = 13):
    for p in ("/home/cbw/.fonts/NotoSansSC.otf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:                        # noqa: BLE001
                pass
    return ImageFont.load_default()


def build(settings, doc: str, page: int, *, panel_w: int = 760) -> dict:
    pb = L.page_blocks(settings, doc, page)
    w = float(pb.get("width") or 595.28)
    h = float(pb.get("height") or 841.89)
    png = REN.crop_png(settings, doc, page, {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}, dpi=150)
    base = Image.open(io.BytesIO(png)).convert("RGB")
    scale = panel_w / base.width
    ph = int(base.height * scale)
    left = base.resize((panel_w, ph), Image.LANCZOS)
    ov = left.copy()
    d = ImageDraw.Draw(ov)
    f = _font(13)
    rows = []
    n = 0
    for b in pb.get("blocks") or []:
        role = str(b.get("role") or "")
        if role not in ("body", "heading", "title"):
            continue
        rc = b.get("rect") or {}
        try:
            x0, y0, x1, y1 = (float(rc["x0"]), float(rc["y0"]),
                              float(rc["x1"]), float(rc["y1"]))
        except Exception:                            # noqa: BLE001
            continue
        n += 1
        col = COLORS.get(role, GREY)
        box = [x0 * panel_w, y0 * ph, x1 * panel_w, y1 * ph]
        d.rectangle(box, outline=col, width=2)
        # 段起点线**加粗**：视觉专员判的就是"这条线是不是真段首"
        d.line([(box[0], box[1]), (box[2], box[1])], fill=col, width=3)
        d.text((box[0] + 2, max(0, box[1] - 14)), f"#{n}", fill=col, font=f)
        rows.append({"n": n, "role": role, "y0": round(y0, 4),
                     "text": str(b.get("text") or "")[:90]})
    # 右侧列出每段的开头（便于逐条核对"这条线是不是段首"）
    strip = 17 * len(rows) + 26
    sheet = Image.new("RGB", (panel_w * 2 + 10, ph + strip), (255, 255, 255))
    sheet.paste(left, (0, 0))
    sheet.paste(ov, (panel_w + 10, 0))
    ds = ImageDraw.Draw(sheet)
    ds.text((3, 3), "ORIGINAL", fill=(180, 0, 0), font=_font(14))
    ds.text((panel_w + 14, 3), "OVERLAY  蓝=body 绿=heading 紫=title（粗线=段起点）",
            fill=(180, 0, 0), font=_font(14))
    y = ph + 6
    for r in rows:
        ds.text((4, y), f"#{r['n']} [{r['role']}] y={r['y0']:.3f}  {(r['text'] or '')[:78]}",
                fill=(50, 50, 50), font=_font(12))
        y += 17
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{doc.replace('/', '__')}__p{page}.png"
    sheet.save(p)
    return {"doc": doc, "page": page, "sheet": str(p.relative_to(ROOT)),
            "px": list(sheet.size), "blocks": len(rows), "rows": rows}


def build_compare(settings, doc: str, page: int, old_blocks: list[dict],
                  *, panel_w: int = 760) -> dict:
    """v1.38.0：**同页 OLD vs NEW 段界并排**（相对判据，不比"什么算段首"）。

    为什么要它：第一轮视觉核验让专员判"这条线是不是段首"，结果它把**章节标题后**
    读成"句中断裂"、把 **Abstract 内部的句号** 读成段界 —— 三处 FAIL 全是误判
    （数值核实：行距 2.03× / 1.36× 且上一行句号结尾）。相对判据更难判错：
    同一张页面图上，**左边画旧切分、右边画新切分**，只问"哪一边更贴合原文段落"。
    """
    png = REN.crop_png(settings, doc, page, {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}, dpi=150)
    base = Image.open(io.BytesIO(png)).convert("RGB")
    scale = panel_w / base.width
    ph = int(base.height * scale)
    left = base.resize((panel_w, ph), Image.LANCZOS)
    pb = L.page_blocks(settings, doc, page)
    new_blocks = [b for b in (pb.get("blocks") or []) if b.get("role") in ("body", "heading", "title")]
    def paint(blocks, tag, color):
        """**只画"段起点"横线**，不画完整矩形。
        踩过的坑：第一版给每个块画了矩形 + 上加粗线，视觉专员把**矩形的下边**
        读成"下一条段界线"，于是误报"Abstract 被切成两段"（数据显示 Abstract 是完整一块）。
        两侧（旧/新）必须是**同一种画法**，对比才成立。
        """
        img = left.copy()
        d = ImageDraw.Draw(img)
        f = _font(13)
        n = 0
        for b in blocks:
            rc = b.get("rect") or {}
            try:
                y0 = float(rc["y0"])
            except Exception:                        # noqa: BLE001
                continue
            n += 1
            y = y0 * ph
            d.line([(0, y), (panel_w, y)], fill=color, width=3)
            d.text((2, max(0, y - 14)), f"{tag}{n}", fill=color, font=f)
        return img, n
    old_rects = [{"rect": {"x0": 0, "y0": b["y0"], "x1": 1, "y1": b["y1"]}} for b in old_blocks]
    # OLD 只有 y0/y1（基线导出的是压缩形态）→ 用横线表达段界即可
    img_old = left.copy()
    d = ImageDraw.Draw(img_old)
    f = _font(13)
    for i, b in enumerate(old_blocks):
        y = b["y0"] * ph
        d.line([(0, y), (panel_w, y)], fill=(200, 120, 0), width=3)
        d.text((2, max(0, y - 14)), f"O{i+1}", fill=(200, 120, 0), font=f)
    img_new, n_new = paint(new_blocks, "N", (20, 90, 215))
    sheet = Image.new("RGB", (panel_w * 2 + 10, ph + 30), (255, 255, 255))
    sheet.paste(img_old, (0, 0))
    sheet.paste(img_new, (panel_w + 10, 0))
    ds = ImageDraw.Draw(sheet)
    ds.text((3, ph + 6), f"OLD 切分（{len(old_blocks)} 段，橙线=段起点）", fill=(160, 90, 0), font=_font(14))
    ds.text((panel_w + 14, ph + 6), f"NEW 切分（{n_new} 段，蓝线=段起点）", fill=(20, 70, 170), font=_font(14))
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"cmp_{doc.replace('/', '__')}__p{page}.png"
    sheet.save(p)
    return {"doc": doc, "page": page, "sheet": str(p.relative_to(ROOT)),
            "old_n": len(old_blocks), "new_n": n_new,
            "old_starts": [round(b["y0"], 3) for b in old_blocks],
            "new_starts": [round(float((b.get("rect") or {}).get("y0") or 0), 3) for b in new_blocks]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", required=True)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--width", type=int, default=760)
    ap.add_argument("--compare", default="", help="旧切分基线 JSON（/tmp/para_base.json）")
    a = ap.parse_args()
    if a.compare:
        base_json = json.loads(Path(a.compare).read_text(encoding="utf-8"))
        s = load_settings()
        for pg in [int(x) for x in a.pages.split(",") if x.strip()]:
            k = f"{a.doc}#p{pg}"
            ob = [b for b in (base_json.get(k, {}).get("blocks") or [])
                  if b.get("role") in ("body", "heading", "title")]
            r = build_compare(s, a.doc, pg, ob, panel_w=a.width)
            print(json.dumps(r, ensure_ascii=False))
        return 0
    s = load_settings()
    idx = []
    for pg in [int(x) for x in a.pages.split(",") if x.strip()]:
        r = build(s, a.doc, pg, panel_w=a.width)
        idx.append(r)
        print(json.dumps({k: v for k, v in r.items() if k != "rows"}, ensure_ascii=False))
        for row in r["rows"]:
            print(f"   {row['n']:>2} [{row['role']:7s}] y={row['y0']:.3f} {row['text'][:70]!r}")
    (OUT / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
