#!/usr/bin/env python3
"""S1/S3 探针（v1.25.0）：在"已知漏检页"与"已知正确页"上量新链路的**两头 + 精度**。

三关（对应执行计划 §4-S1/S3）：
  ① 命中关：22 个已知漏检页里，`figbind.judge` 收下（救回题注 / 纯提议）的页数；
  ② 误收关：40 个已知正确页里，`judge` 收下**纯提议卡**（path=free，无题注）的页数
     —— 这些页本来就已经正确，多收的每一张都要靠视觉确认"确实是图"；
  ③ 视觉关：把 ①② 的裁剪做成 contact sheet，交视觉子代理判 FIGURE/TEXT/TABLE/FRAGMENT。

产物：data/qa/figprobe/{probe.json, sheet_*.png, risk_sheet_*.png}
用法：
  python3 scripts/figprobe.py                 # 22 漏检 + 40 对照，全部判定
  python3 scripts/figprobe.py --miss-only
  python3 scripts/figprobe.py --sheets=hit|risk|both|none
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from PIL import Image, ImageDraw, ImageFont   # noqa: E402

from zjnote.config import load_settings        # noqa: E402
from zjnote.reading import figbind, figscore   # noqa: E402
from zjnote.reading import layout as L         # noqa: E402
from zjnote.reading import render              # noqa: E402

CAP_RE = re.compile(r"^\s*(fig\.?|figure|图)\s*([0-9]+|[IVX]+)", re.I)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _font(size: int = 12):
    if Path(FONT).is_file():
        try:
            return ImageFont.truetype(FONT, size)
        except Exception:
            pass
    return ImageFont.load_default()


def probe_page(s, doc: str, page: int) -> dict:
    t0 = time.time()
    pb = L.page_blocks(s, doc, page)
    blocks = pb.get("blocks") or []
    cols = pb.get("columns")
    bands = cols.get("bands") if isinstance(cols, dict) else None
    # 从 **v1.24.0 基线状态**开始量：把本轮新机制产生的卡剥掉
    #（否则上一轮实验写进块缓存的卡会把候选都判成 dup_card，测出来的是自我污染的结果）
    NEW_KINDS = ("free_region", "cap_score", "replace_score")
    for b in list(blocks):
        k = str((b.get("fig") or {}).get("kind") or "")
        if b.get("unit") == "figure" and k in NEW_KINDS:
            b.pop("unit", None)
            b.pop("fig", None)
    blocks = [b for b in blocks if not b.get("_drop_new")]
    caps = [b for b in blocks
            if str(b.get("role") or "") == "caption"
            and CAP_RE.match(str(b.get("text") or "").strip())]
    cards = [b for b in blocks if b.get("unit") == "figure" and b.get("fig")]
    res = figbind.judge(s, doc, page, blocks, bands=bands, free=True)
    return {"doc": doc, "page": page, "ms": round((time.time() - t0) * 1000, 1),
            "caps": [str(b.get("text") or "")[:80] for b in caps],
            "cards": len(cards),
            "n_proposals": len(res["accept"]) + len(res["reject"]),
            "accept_cap": [a for a in res["accept"] if a["path"] == "cap"],
            "accept_free": [a for a in res["accept"] if a["path"] == "free"],
            "replaces": res.get("replace") or [],
            "rejects": [(r["reason"], r["score"]) for r in res["reject"]]}


def _sheet(s, rows, key, out, name, title):
    items = [(r, r[key][0]) for r in rows if r.get(key)]
    if not items:
        return None
    font = _font(12)
    tw, th = 620, 430
    sheet = Image.new("RGB", (2 * tw, 3 * (th + 46)), "white")
    dr = ImageDraw.Draw(sheet)
    for ti, (r, a) in enumerate(items[:6]):
        rect = a["rect"]
        ox, oy = (ti % 2) * tw, (ti // 2) * (th + 46)
        try:
            img = render.page_image(s, r["doc"], r["page"], dpi=150).convert("RGB")
            W, H = img.size
            crop = img.crop((int(rect["x0"] * W), int(rect["y0"] * H),
                             int(rect["x1"] * W), int(rect["y1"] * H)))
            crop.thumbnail((tw - 8, th - 8))
            sheet.paste(crop, (ox + 4, oy + 4))
        except Exception as e:
            dr.text((ox + 6, oy + 6), f"(render fail {type(e).__name__})", fill="#c00", font=font)
        dr.rectangle([ox, oy + th, ox + tw, oy + th + 46], fill="#eef2f8")
        dr.text((ox + 5, oy + th + 3),
                f"{title}#{ti + 1} {r['doc'].split('/')[-1][:30]} p{r['page']} "
                f"card{r['cards']} s={a['score']:.3f} {a['path']}", fill="#111", font=font)
        dr.text((ox + 5, oy + th + 20),
                f"cap: {(r['caps'][0] if r['caps'] else '')[:54]}", fill="#444", font=font)
        f = a["feat"]
        dr.text((ox + 5, oy + th + 33),
                f"area={f['area']:.3f} aspect={f['aspect']:.2f} text={f['text_cov']:.2f} "
                f"ink={f['ink']:.3f} gap={f['cap_gap']}", fill="#0a5", font=font)
    sheet.save(out / name, quality=90)
    return out / name


def main() -> int:
    miss_only = "--miss-only" in sys.argv
    mode = "hit"
    for a in sys.argv[1:]:
        if a.startswith("--sheets="):
            mode = a.split("=", 1)[1]
    s = load_settings()
    out = Path(s.data_dir) / "qa" / "figprobe"
    out.mkdir(parents=True, exist_ok=True)
    for old in list(out.glob("sheet_*.png")) + list(out.glob("risk_sheet_*.png")):
        old.unlink()

    miss = json.loads((ROOT / "data/qa/figs_sweep/miss_pages.json").read_text(encoding="utf-8"))
    idx = json.loads((ROOT / "data/qa/figs_sweep/index.json").read_text(encoding="utf-8"))
    tiles = {t["n"]: t for sh in idx["detail"] for t in sh["tiles"]}
    ok_n = []
    for f in sorted((ROOT / "data/qa/figs_sweep").glob("review_*.json")):
        for it in json.loads(f.read_text(encoding="utf-8"))["items"]:
            if str(it.get("verdict") or "").upper() == "OK":
                ok_n.append(it["n"])
    ctrl = [tiles[n] for n in ok_n if n in tiles and tiles[n]["cards"] >= 1]
    ctrl = ctrl[:: max(1, len(ctrl) // 40)][:40]
    if miss_only:
        ctrl = []

    rows = []
    for it in miss:
        r = probe_page(s, it["doc"], int(it["page"]))
        r.update({"tag": "miss", "n": it["n"]})
        rows.append(r)
        print(f"[miss #{it['n']:<4}] {it['doc'].split('/')[-1][:22]:<22} p{it['page']:<3} "
              f"card{r['cards']} cand{r['n_proposals']:<2} cap{len(r['accept_cap'])} "
              f"free{len(r['accept_free'])}  {r['ms']:.0f}ms", flush=True)
    for it in ctrl:
        r = probe_page(s, it["doc"], int(it["page"]))
        r.update({"tag": "ctrl", "n": it["n"]})
        rows.append(r)
        print(f"[ctrl #{it['n']:<4}] {it['doc'].split('/')[-1][:22]:<22} p{it['page']:<3} "
              f"card{r['cards']} cand{r['n_proposals']:<2} cap{len(r['accept_cap'])} "
              f"free{len(r['accept_free'])}  {r['ms']:.0f}ms", flush=True)

    m = [r for r in rows if r["tag"] == "miss"]
    c = [r for r in rows if r["tag"] == "ctrl"]
    # 命中 = 收了卡 **或** 把"碎片卡"长大（grow）——两者都让原本漏掉的图变得可读
    hit = [r for r in m if r["accept_cap"] or r["accept_free"] or r.get("replaces")]
    risk = [r for r in c if r["accept_free"]]
    repl = [r for r in rows if r.get("replaces")]
    reasons = {}
    for r in rows:
        for why, _sc in r["rejects"]:
            reasons[why] = reasons.get(why, 0) + 1
    ms = sorted(r["ms"] for r in rows)
    print(f"\nHIT  (miss pages with accepted card): {len(hit)}/{len(m)}  theta_cap={figscore.THETA_CAP}")
    print(f"RISK (ctrl pages with free card)    : {len(risk)}/{len(c)}  theta_free={figscore.THETA_FREE}")
    print(f"REPL (existing card would be replaced): {len(repl)} pages "
          f"({len([r for r in repl if r['tag']=='miss'])} miss / "
          f"{len([r for r in repl if r['tag']=='ctrl'])} ctrl)")
    print(f"runtime p50={ms[len(ms)//2]:.0f}ms p90={ms[int(len(ms)*0.9)]:.0f}ms")
    print("reject reasons:", json.dumps(dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
                                        ensure_ascii=False))
    (out / "probe.json").write_text(json.dumps({
        "miss_hit": len(hit), "miss_n": len(m), "ctrl_risk": len(risk), "ctrl_n": len(c),
        "theta_cap": figscore.THETA_CAP, "theta_free": figscore.THETA_FREE,
        "weights": figscore.weights_hash(), "reasons": reasons,
        "runtime_p50": ms[len(ms) // 2], "rows": rows}, ensure_ascii=False, indent=1),
        encoding="utf-8")

    if mode in ("hit", "both"):
        p = _sheet(s, hit, "accept_cap", out, "sheet_01.png", "hit")
        if p:
            print("hit sheet:", p)
    if mode in ("repl", "both"):
        rows2 = [r for r in repl if r["replaces"]][:3]
        if rows2:
            font = _font(12)
            tw, th = 700, 330
            sheet = Image.new("RGB", (2 * tw, 3 * (th + 40)), "white")
            dr = ImageDraw.Draw(sheet)
            ti = 0
            for r in rows2:
                a = r["replaces"][0]
                for k, (rect, tag) in enumerate(((a["old_rect"], "OLD"),
                                                 (a["rect"], "NEW"))):
                    ox, oy = (k * tw), (ti * (th + 40))
                    try:
                        img = render.page_image(s, r["doc"], r["page"], dpi=150).convert("RGB")
                        W, H = img.size
                        crop = img.crop((int(rect["x0"] * W), int(rect["y0"] * H),
                                         int(rect["x1"] * W), int(rect["y1"] * H)))
                        crop.thumbnail((tw - 8, th - 8))
                        sheet.paste(crop, (ox + 4, oy + 4))
                    except Exception:
                        pass
                    dr.rectangle([ox, oy + th, ox + tw, oy + th + 40], fill="#eef2f8")
                    dr.text((ox + 5, oy + th + 3),
                            f"{tag} #{ti+1} {r['doc'].split('/')[-1][:26]} p{r['page']} "
                            f"score={a['old_score'] if tag=='OLD' else a['score']} "
                            f"why={a['why']}", fill="#111", font=font)
                    dr.text((ox + 5, oy + th + 20),
                            f"rect=({rect['x0']:.2f},{rect['y0']:.2f})-({rect['x1']:.2f},{rect['y1']:.2f}) "
                            f"题注: {(r['caps'][0] if r['caps'] else '')[:34]}", fill="#444", font=font)
                ti += 1
            sheet.save(out / "repl_sheet_01.png", quality=90)
            print("repl sheet:", out / "repl_sheet_01.png")
    if mode in ("risk", "both"):
        p = _sheet(s, risk, "accept_free", out, "risk_sheet_01.png", "risk")
        if p:
            print("risk sheet:", p)
    print("probe:", out / "probe.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
