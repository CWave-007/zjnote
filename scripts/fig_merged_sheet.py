#!/usr/bin/env python3
"""`merged` 解除的**视觉验收图**（v1.37.1 · M3；供视觉专员细粒度核查）。

为什么单独做一个：`fig_text_sheet.py` 画的是"后端能铺多少"（`figures.renderable`），
而本轮要核的是**前端到底画了什么**（`rail.js::_notLabel`，含 `merged`）。
两者口径不同，拿错图验会得出错误结论。

图上三种颜色：
  · **红框 + 序号**  = 本轮**解除** `merged` 的条目（要逐条判"框是否精确覆盖这一行文字"）；
  · **蓝框**        = 仍被判并框（`snap!=words`，保持隐藏）；
  · **灰框**        = 其它不可见原因（`box_empty`/`no_latin`/`wide_tall`…）。

视觉专员要回答的三件事（对应本轮诉求）：
  ① 红框是否**恰好**框住那一条文字（不多不少）；
  ② 红框有没有压住相邻的另一条文字 —— 那是"悬浮块冲突"；
  ③ 同一条原文/译文有没有在多个框里重复出现 —— 那是"多重翻译展示"。

用法：
  python3 scripts/fig_merged_sheet.py --doc ml.efficiency/2608.10605 --pages 25
  python3 scripts/fig_merged_sheet.py --doc ml.moe/2605.08639 --pages 10 --width 900

产物：data/qa/figmerged/<slug>.png + index.json（含每条 source/target/snap/框尺寸）
"""
from __future__ import annotations

import importlib.util
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from PIL import Image, ImageDraw, ImageFont          # noqa: E402

from zjnote.config import load_settings              # noqa: E402
from zjnote.reading import figures as FG             # noqa: E402
from zjnote.reading import render as REN             # noqa: E402

OUT = ROOT / "data" / "qa" / "figmerged"

RED, BLUE, GREY = (215, 20, 20), (20, 80, 215), (130, 130, 130)


def _font(size: int = 12):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:                          # noqa: BLE001
                pass
    return ImageFont.load_default()


def _bs():
    spec = importlib.util.spec_from_file_location(
        "baseline_snapshot", ROOT / "scripts" / "baseline_snapshot.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["baseline_snapshot"] = mod
    spec.loader.exec_module(mod)
    return mod


def _slug(doc: str, page: int, rid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{doc}__p{page}__{rid}")


def _legacy_merged(settings, doc_id: str, page: int, data: dict) -> set[tuple[int, int]]:
    """**旧判据（M1 之前）会标成 `merged` 的条目** —— 也就是本轮被解除的那批。

    做法：深拷贝侧车，把 `snap=="words"` 临时改成 `"ocr"`（骗过 M1 的跳过分支），
    再调同一个 `figures.mark_merged_texts()`。用 `(region 序号, text 序号)` 对齐回原数据。
    这不是"猜"：回调的是**同一份判定代码**，只是把 M1 那一行绕过去。
    """
    import copy as _copy
    d2 = _copy.deepcopy(data)
    for r in d2.get("regions") or []:
        for t in r.get("texts") or []:
            if str(t.get("snap") or "") == "words":
                t["snap"] = "ocr"
    try:
        FG.mark_merged_texts(settings, doc_id, page, d2.get("regions") or [])
    except Exception:                                  # noqa: BLE001
        return set()
    hit: set[tuple[int, int]] = set()
    for ri, r in enumerate(d2.get("regions") or []):
        for ti, t in enumerate(r.get("texts") or []):
            if t.get("merged") is True:
                hit.add((ri, ti))
    return hit


def build(settings, doc: str, page: int, *, panel_w: int = 900) -> list[dict]:
    hidden_reason = _bs().hidden_reason
    side = Path(settings.data_dir) / "figures" / doc.replace("/", "__") / f"p{page}.zh.json"
    if not side.is_file():
        return [{"doc": doc, "page": page, "error": "没有侧车"}]
    data = json.loads(side.read_text(encoding="utf-8"))
    legacy = _legacy_merged(settings, doc, page, data)
    out: list[dict] = []
    for ri, reg in enumerate(data.get("regions") or []):
        cr = reg.get("crop_rect") or {}
        if not cr:
            continue
        rid = str(reg.get("region_id") or "r0")
        png = REN.crop_png(settings, doc, page, cr, dpi=200)
        base = Image.open(io.BytesIO(png)).convert("RGB")
        scale = panel_w / base.width
        ph = int(base.height * scale)
        left = base.resize((panel_w, ph), Image.LANCZOS)
        ov = left.copy()
        d = ImageDraw.Draw(ov)
        f = _font(12)
        legend: list[tuple[int, str, str, str]] = []
        n = 0
        for ti, t in enumerate(reg.get("texts") or []):
            bp = t.get("box_page") or []
            if len(bp) != 4:
                continue
            x0 = (float(bp[0]) - float(cr["x0"])) / max(1e-9, float(cr["x1"]) - float(cr["x0"]))
            y0 = (float(bp[1]) - float(cr["y0"])) / max(1e-9, float(cr["y1"]) - float(cr["y0"]))
            x1 = (float(bp[2]) - float(cr["x0"])) / max(1e-9, float(cr["x1"]) - float(cr["x0"]))
            y1 = (float(bp[3]) - float(cr["y0"])) / max(1e-9, float(cr["y1"]) - float(cr["y0"]))
            if not (-0.05 <= x0 <= 1.05 and -0.05 <= x1 <= 1.05
                    and -0.05 <= y0 <= 1.05 and -0.05 <= y1 <= 1.05):
                continue
            why = hidden_reason(t)
            snap = str(t.get("snap") or "")
            # 红 = **本轮解除/收紧**的条目：
            #   ① `box_tightened`（框被收紧到真词范围，洞消失 → 不再隐藏）；
            #   ② 或"旧判据会标 merged、现在不再标"（收紧失败但按新规则保留可见的）。
            # 收紧后的条目用旧判据**复算不出来**（框已经变了），所以必须靠 ① 这个落盘标记。
            is_unmerged = (t.get("box_tightened") is True) or ((ri, ti) in legacy and why is None)
            color, width = (RED, 2) if is_unmerged else (
                (BLUE, 1) if why == "merged" else (GREY, 1))
            box = [x0 * panel_w, y0 * ph, x1 * panel_w, y1 * ph]
            d.rectangle(box, outline=color, width=width)
            if is_unmerged:
                n += 1
                d.text((box[0] + 1, max(0, box[1] - 12)), str(n), fill=RED, font=f)
                legend.append((n, str(t.get("source") or ""), str(t.get("target") or ""), snap))
        # 底部条带：把红框的源文/译文逐条列出来（核对"是否重复渲染"用）
        strip_h = 16 * max(1, len(legend)) + 24
        sheet = Image.new("RGB", (panel_w * 2 + 8, ph + strip_h), (255, 255, 255))
        sheet.paste(left, (0, 0))
        sheet.paste(ov, (panel_w + 8, 0))
        ds = ImageDraw.Draw(sheet)
        ds.text((panel_w + 12, 3), f"OVERLAY  red={n} unmerged / blue=still merged / grey=other",
                fill=(180, 0, 0), font=_font(13))
        ds.text((3, 3), "ORIGINAL", fill=(180, 0, 0), font=_font(13))
        y = ph + 6
        ds.text((4, y), "red #n   source  ->  target", fill=(120, 0, 0), font=_font(12))
        y += 15
        for i, src, tgt, snap_ in legend:
            ds.text((4, y), f"#{i}  {src[:64]}  ->  {tgt[:40]}   [{snap_}]",
                    fill=(60, 60, 60), font=_font(11))
            y += 16
        slug = _slug(doc, page, rid)
        p = OUT / f"{slug}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(p)
        out.append({"doc": doc, "page": page, "region": rid,
                    "sheet": str(p.relative_to(ROOT)), "sheet_px": list(sheet.size),
                    "texts": len(reg.get("texts") or []), "red_unmerged": n,
                    "legend": [{"n": i, "source": s, "target": t, "snap": sn}
                               for i, s, t, sn in legend]})
    return out


def main() -> int:
    doc, pages, width = "", [], 900
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--doc":
            doc = argv[i + 1]
        elif a == "--pages":
            pages = [int(x) for x in argv[i + 1].split(",") if x.strip()]
        elif a.startswith("--width="):
            width = int(a.split("=")[1])
    if not doc or not pages:
        print(__doc__)
        return 2
    s = load_settings()
    idx = []
    for pg in pages:
        idx.extend(build(s, doc, pg, panel_w=width))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in idx:
        print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
