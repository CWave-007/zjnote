#!/usr/bin/env python3
"""图区评分校准（v1.25.0，S2）：用"已知卡 = 正例 / 正文段 = 负例"标定 θ 与特征判别力。

正例：dev 集里**已经存在的图卡**矩形（视觉全量排查判为 OK 的页上的卡）。
负例：同一页里的**散文段落块**（词数 ≥20）、真表格块（≥2 列 × ≥3 行）中不与任何卡重叠的矩形，
      以及页眉/页脚带。
输出：正负例的分数分位、AUC、以及"precision ≥ 0.95 时 recall 最大"的阈值建议。
用法：python3 scripts/figscore_calib.py [--pages 40] [--json PATH]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.qa import figbench                  # noqa: E402
from zjnote.reading import figfind, figscore    # noqa: E402
from zjnote.reading import layout as L          # noqa: E402
from zjnote.reading import render               # noqa: E402

TEXT_ROLES = ("body", "heading", "abstract", "title")


def _rect(b):
    r = b.get("rect") or {}
    try:
        return {k: float(r[k]) for k in ("x0", "y0", "x1", "y1")}
    except Exception:
        return None


def _ov(a, b) -> float:
    ix = max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
    iy = max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
    return min(1.0, (ix * iy) / max(1e-9, (a["x1"] - a["x0"]) * (a["y1"] - a["y0"])))


def main() -> int:
    n_pages, out_json = 40, ""
    for a in sys.argv[1:]:
        if a.startswith("--pages="):
            n_pages = int(a.split("=", 1)[1])
        if a.startswith("--json="):
            out_json = a.split("=", 1)[1]
    s = load_settings()
    idx = json.loads((ROOT / "data/qa/figs_sweep/index.json").read_text(encoding="utf-8"))
    tiles = {t["n"]: t for sh in idx["detail"] for t in sh["tiles"]}
    ok = []
    for f in sorted((ROOT / "data/qa/figs_sweep").glob("review_*.json")):
        for it in json.loads(f.read_text(encoding="utf-8"))["items"]:
            if str(it.get("verdict") or "").upper() == "OK":
                ok.append(it["n"])
    pages = [tiles[n] for n in ok if n in tiles and tiles[n]["cards"] >= 1]
    pages = pages[:: max(1, len(pages) // n_pages)][:n_pages]

    pos, neg = [], []
    for it in pages:
        doc, pg = it["doc"], int(it["page"])
        try:
            pb = L.page_blocks(s, doc, pg)
            blocks = pb.get("blocks") or []
            img = render.page_image(s, doc, pg, dpi=figfind.SEG_DPI)
            arr = figfind._arr(img)
            masks = figfind.page_masks(img, blocks)
        except Exception:
            continue
        cards = [b for b in blocks if b.get("unit") == "figure" and b.get("fig")]
        crects = []
        for b in cards:
            f = b.get("fig") or {}
            r = {k: float(f.get(k) or 0) for k in ("x0", "y0", "x1", "y1")}
            crects.append(r)
            feat = figfind.features(arr, r, blocks, masks)
            if feat:
                sc, _ = figscore.score(feat)
                pos.append({"doc": doc, "page": pg, "score": sc, "kind": f.get("kind"),
                            "area": feat["area"], "text_cov": feat["text_cov"],
                            # v1.41.0（B5 前置）：**保存完整特征**。
                            # 特征由 figfind.features 产出，与 WEIGHTS 无关 ⇒ 冻结它之后，
                            # 任何权重改动都能在同一批样本上重算 AUC，才谈得上"可比"。
                            "feat": feat})
        for b in blocks:
            role = str(b.get("role") or "")
            if role in TEXT_ROLES:
                if len(str(b.get("text") or "").split()) < 20:
                    continue
            elif role == "table":
                tbl = b.get("tbl") or {}
                if not (int(tbl.get("cols") or 0) >= 2 and len(tbl.get("rows") or []) >= 3):
                    continue
            else:
                continue
            r = _rect(b)
            if not r or (r["x1"] - r["x0"]) < 0.06 or (r["y1"] - r["y0"]) < 0.02:
                continue
            if any(_ov(r, c) >= 0.5 for c in crects):
                continue
            feat = figfind.features(arr, r, blocks, masks)
            if not feat:
                continue
            sc, _ = figscore.score(feat)
            neg.append({"doc": doc, "page": pg, "score": sc, "role": role,
                        "area": feat["area"], "text_cov": feat["text_cov"], "feat": feat})

    def pct(xs, q):
        ys = sorted(xs)
        return ys[min(len(ys) - 1, max(0, int(q * (len(ys) - 1))))] if ys else 0.0

    ps = [p["score"] for p in pos]
    ns = [n["score"] for n in neg]
    # AUC（Mann-Whitney）
    auc = 0.0
    for a in ps:
        for b in ns:
            auc += 1.0 if a > b else 0.5 if a == b else 0.0
    auc = auc / max(1, len(ps) * len(ns))
    print(f"正例 {len(ps)}（已有卡） 负例 {len(ns)}（正文段/真表格）")
    print(f"  正例 score: p10={pct(ps,0.1):.3f} p50={pct(ps,0.5):.3f} p90={pct(ps,0.9):.3f}")
    print(f"  负例 score: p10={pct(ns,0.1):.3f} p50={pct(ns,0.5):.3f} p90={pct(ns,0.9):.3f}")
    print(f"  AUC={auc:.4f}")
    best = None
    for th in [x / 100 for x in range(30, 96, 1)]:
        tp = sum(1 for x in ps if x >= th)
        fp = sum(1 for x in ns if x >= th)
        prec = tp / max(1, tp + fp)
        rec = tp / max(1, len(ps))
        if prec >= 0.95 and (best is None or rec > best[2]):
            best = (th, prec, rec)
    if best:
        print(f"  precision≥0.95 时最佳阈值 θ={best[0]:.2f}（precision={best[1]:.3f} recall={best[2]:.3f}）")
    else:
        print("  没有阈值能同时满足 precision≥0.95")
    rows = [{"th": x / 100,
             "prec": round(sum(1 for v in ps if v >= x / 100) /
                           max(1, sum(1 for v in ps if v >= x / 100)
                               + sum(1 for v in ns if v >= x / 100)), 3),
             "rec": round(sum(1 for v in ps if v >= x / 100) / max(1, len(ps)), 3)}
            for x in range(40, 96, 5)]
    print("  阈值扫描：", json.dumps(rows, ensure_ascii=False))
    print("  按 kind 的正例分位：")
    kinds = {}
    for p in pos:
        kinds.setdefault(str(p["kind"]), []).append(p["score"])
    for k, v in sorted(kinds.items(), key=lambda kv: -len(kv[1])):
        print(f"    {k:<26} n={len(v):<4} p50={pct(v,0.5):.3f}")
    if out_json:
        Path(out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(out_json).write_text(json.dumps({"pos": pos, "neg": neg, "auc": auc,
                                              "theta": best,
                                              "weights": figscore.weights_hash(),
                                              "theta_cap": figscore.THETA_CAP,
                                              "theta_free": figscore.THETA_FREE,
                                              "ver": figscore.SCORE_VERSION},
                                             ensure_ascii=False, indent=1),
                                  encoding="utf-8")
        print("  ->", out_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
