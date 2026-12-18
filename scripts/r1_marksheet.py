"""R1 段落切分「视觉抽查」图：在页面左侧页边标出每个切点，供视觉专员逐条核对。

## 为什么需要它

用户对 R1 的验收要求三重确认，其中第三重是**视觉子代理抽查**。前两轮踩过的坑：

1. **红线横贯整页会遮住行首** —— 视觉专员因此判 0/3（真实是 3/3 全对）。教训：**标记不能遮文字**，
   必须贴在页边空白里。
2. **"红线下面第一行"有歧义** —— 改为"页边小方块 + 编号"，并在 prompt 里写死
   "方块右侧同一高度的那一行"，判定就稳定了。
3. **一行红线只有一个切点** —— 若把范围画成矩形，专员会把矩形边当成段落边界（早期误判"Abstract 被切"）。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/r1_marksheet.py \
        --doc ml.agent/2611.17320 --page 1 --out /tmp/r1_p1.png [--max-marks 8]

输出图 + 一份同名 `.json`（编号 → `block_id` / 行区间 / 首句原文），把"图上的 #n"与
"哪一个切分片"绑死，避免事后对不上号。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.core import store                                # noqa: E402
from zjnote.reading import layout as _layout                 # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", required=True)
    ap.add_argument("--page", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-marks", type=int, default=8)
    ap.add_argument("--dpi-cap", type=int, default=1600, help="长边像素上限")
    args = ap.parse_args()

    settings = load_settings()
    pb = _layout.page_blocks(settings, args.doc, args.page)
    blocks = pb.get("blocks") or []
    pieces = [b for b in blocks
              if b.get("para_split_of") and b.get("block_id") != b.get("para_split_of")]
    # **按版面位置排序再编号**（第 99 轮视觉专员实测发现）：块顺序是**阅读顺序**，
    # 双栏页上它与"从上到下"并不一致 —— 按块顺序编号会让 #2/#3/#4 的整体偏移 ~26px，
    # 专员因此把 #5 判成 NOPARA（其实是我的编号与目标行错位，不是切分错）。
    # 排序键 = **阅读顺序**：(栏, y, x)。双栏页上"左栏读完再右栏"，而块顺序是阅读顺序、
    # 版面位置不是 —— 只按 (y, x) 排会把右栏上方的块排到左栏下方的块前面，编号就与
    # 人眼从上到下的扫描顺序对不上（实测专员因此把 #5 判成 NOPARA）。
    def _order_key(b: dict):
        r = b.get("rect") or {}
        try:
            x0 = float(r.get("x0") or 0)
            y0 = float(r.get("y0") or 0)
        except Exception:
            x0, y0 = 0.0, 0.0
        return (0 if x0 < 0.5 else 1, round(y0, 4), round(x0, 4))

    pieces.sort(key=_order_key)
    if not pieces:
        print("[marksheet] 该页没有切分片（R1 未生效或本页无段落间隙）")
        return 0

    con = store.connect(settings)
    try:
        row = con.execute("SELECT pdf_path FROM documents WHERE doc_id=?", (args.doc,)).fetchone()
    finally:
        con.close()
    if not row or not row["pdf_path"]:
        print("[marksheet] 找不到 PDF", file=sys.stderr)
        return 2

    import io

    import fitz
    from PIL import Image, ImageDraw

    doc = fitz.open(str(Path(row["pdf_path"])))
    page = doc[args.page - 1]
    r = page.rect
    sc = min(2.0, args.dpi_cap / max(r.width, r.height))
    img = Image.open(io.BytesIO(page.get_pixmap(matrix=fitz.Matrix(sc, sc)).tobytes("png")))
    img = img.convert("RGB")
    dr = ImageDraw.Draw(img)
    meta: dict[str, dict] = {}
    n = 0
    for b in pieces:
        n += 1
        if n > args.max_marks:
            n -= 1
            break
        try:
            y = float(b["rect"]["y0"])
        except Exception:
            continue
        Y = int(y * img.height)
        # 小方块贴在**该块自己那一栏的左侧空白**里（第 99 轮视觉专员实测的第二个坑）：
        # 右栏的块如果也把方块画在最左侧页边，同一个 y 在左栏也有一行文字 ⇒ 专员会读错行。
        # 做法：方块右缘 = 块左边界往左 6px，保证"方块右手边第一列文字"就是这个块。
        try:
            x0px = int(float(b["rect"]["x0"]) * img.width)
        except Exception:
            x0px = 40
        xr = max(36, min(x0px - 6, img.width - 40))
        dr.rectangle([xr - 32, Y - 3, xr, Y + 3], fill=(220, 0, 0))
        dr.text((xr - 30, max(0, Y - 26)), f"#{n}", fill=(220, 0, 0))
        first = ""
        for sn in (b.get("sentences") or []):
            first = str(sn.get("text") or "")
            if first:
                break
        meta[str(n)] = {"block_id": b.get("block_id"), "split_of": b.get("para_split_of"),
                        "line_from": b.get("line_from"), "line_to": b.get("line_to"),
                        "first_words": first[:60]}
    img.save(args.out)
    Path(args.out).with_suffix(".json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[marksheet] {args.out} · 标记 {n} 个 · 元数据 {Path(args.out).with_suffix('.json')}")
    for k, v in meta.items():
        print(f"   #{k} block={v['block_id']} 行 {v['line_from']}-{v['line_to']} "
              f"{v['first_words']!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
