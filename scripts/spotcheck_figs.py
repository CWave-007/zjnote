#!/usr/bin/env python3
"""20 篇抽查里的"图内文字"专项（v1.19.0，R18-②/⑤）。

为什么单写一个：`data/figures/*/p*.zh.json` 是**按需生成**的（用户点"图内文字"才有），
所以"抽查图内文字覆盖"不能只读现有 sidecar —— 那只会读到碰巧点过的那几页。
本脚本对抽样篇目的图页**真实跑一遍** `figures.analyze_page(translate=True)`（与阅读器同一条路径），
然后量：图区数 / 文字处数 / 译出数 / 吸附来源分布 / 单框最大页宽 / 越界框 / 错误。

用法：
  python3 scripts/spotcheck_figs.py --n 20            # 抽样 20 篇（每篇最多 2 个图页）
  python3 scripts/spotcheck_figs.py --docs a/b,c/d    # 指定篇目
产物：data/qa/spotcheck_figs.json + notes/reports/spotcheck_figs.md
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.reading import figures as FIG    # noqa: E402
from zjnote.reading import layout as LAY     # noqa: E402

# 口径（v1.19.0 第 9 轮校准）：**不看"宽"看"面积"**。
# 实测 30 条 `w>0.3` 的框里绝大多数是 h≈0.012 页的单行标签（图内一行字本来就横跨整图，
# 宽 0.3~0.65 是**正常**的）。真正的问题是"一大片盖住很多小字"，用面积和覆盖比表达才准。
MAX_BOX_AREA = 0.02        # 单条文字框面积上限（页面积的比例）
COVER_RATIO = 0.6          # 大框覆盖小框面积的告警阈值（前端靠 z-index 保证小框在上层）
PAGES_PER_DOC = 2


def fig_pages(s, doc: str) -> list[int]:
    """该篇有图的页（按页序，只取前 PAGES_PER_DOC 个有图的页）。"""
    d1 = LAY.page_blocks(s, doc, 1)
    pages = int(d1.get("pages") or 0)
    out = []
    for p in range(1, pages + 1):
        try:
            pb = LAY.page_blocks(s, doc, p)
        except Exception:
            continue
        if any((b.get("fig") or None) for b in pb.get("blocks") or []):
            out.append(p)
        if len(out) >= PAGES_PER_DOC:
            break
    return out


def measure(s, llm, doc: str, page: int) -> dict:
    res = FIG.analyze_page(s, llm, doc, page, translate=True)
    regions = res.get("regions") or []
    texts = translated = untrans = oob = 0
    max_w = max_area = max_area_meas = 0.0
    wide_thin = covered = 0
    snap: dict[str, int] = defaultdict(int)
    errs = []
    for r in regions:
        if r.get("error"):
            errs.append(str(r["error"])[:80])
        ss = r.get("snap_stats") or {}
        for k in ("precise", "words", "vlm", "estimate", "ocr"):
            if ss.get(k):
                snap[k] += int(ss.get(k) or 0)
        rc = r.get("rect") or {}
        box_list: list[list[float]] = []
        for t in r.get("texts") or []:
            texts += 1
            if str(t.get("target") or "").strip():
                translated += 1
            else:
                untrans += 1
            bx = t.get("box_page") or []
            if len(bx) == 4:
                w = float(bx[2]) - float(bx[0])
                h = float(bx[3]) - float(bx[1])
                max_w = max(max_w, w)
                max_area = max(max_area, w * h)
                # "估算框"（snap=estimate / fit_estimate）本来就没有精确框，长标签必然很宽，
                # 只做报告；**实测框**（词层/像素/OCR 精定位）超过 2% 页面积才算缺陷。
                # 只对**短标签**判定面积：长句/多行标签本来就占一大片（OCR 会把 2~3 行
                # 合成一个框，实测 networks/2610.22769 p3 的 78 字标签框 0.065 页²），
                # 那不是"框超范围"，而是"这段文字本来就长"。
                _est = ("estimate" in str(t.get("snap") or "")
                        or str(t.get("box_fit") or "") == "estimate")
                _short = len(str(t.get("source") or "").strip()) <= 40
                if not _est and _short:
                    max_area_meas = max(max_area_meas, w * h)
                if w > 0.30 and h < 0.02:
                    wide_thin += 1
                box_list.append([float(v) for v in bx])
                if rc and (bx[0] < float(rc.get("x0", 0)) - 0.01
                           or bx[2] > float(rc.get("x1", 1)) + 0.01
                           or bx[1] < float(rc.get("y0", 0)) - 0.01
                           or bx[3] > float(rc.get("y1", 1)) + 0.01):
                    oob += 1
        # 覆盖比：大框盖住多少小框面积（前端 z-index 保证小框在上，这里只做可读性告警）
        for i, a in enumerate(box_list):
            for j, b in enumerate(box_list):
                if i == j:
                    continue
                ia = (min(a[2], b[2]) - max(a[0], b[0])) * (min(a[3], b[3]) - max(a[1], b[1]))
                ab = (b[2] - b[0]) * (b[3] - b[1])
                if ia > 0 and ab > 0 and ia / ab > COVER_RATIO and (
                        (a[2] - a[0]) * (a[3] - a[1])) > ab:
                    covered += 1
    return {"doc": doc, "page": page, "regions": len(regions),
            "region_ids": [str(r.get("region_id")) for r in regions], "texts": texts,
            "translated": translated, "untranslated": untrans,
            "cover": round(translated / texts, 4) if texts else 1.0,
            "max_box_w": round(max_w, 4), "max_box_area": round(max_area, 5),
            "max_box_area_meas": round(max_area_meas, 5),
            "wide_thin": wide_thin, "covered_pairs": covered, "out_of_region": oob,
            "snap": dict(snap), "errors": errs,
            "stage": res.get("stage"), "translation_error": res.get("translation_error")}


def main() -> int:
    s = load_settings()
    docs = (ROOT / "data" / "qa" / "translate50.txt").read_text(encoding="utf-8").split()
    n = 20
    for i, a in enumerate(sys.argv):
        if a == "--n":
            n = int(sys.argv[i + 1])
        elif a.startswith("--docs"):
            docs = sys.argv[i + 1].split(",")
            n = len(docs)
    # 分层：按领域轮转
    buckets: dict[str, list[str]] = defaultdict(list)
    for d in docs:
        buckets[d.split("/")[0]].append(d)
    pick, keys, i = [], sorted(buckets), 0
    while len(pick) < n and any(buckets[k] for k in keys):
        k = keys[i % len(keys)]
        if buckets[k]:
            pick.append(buckets[k].pop(0))
        i += 1
    rows, failures = [], []
    from zjnote.llm.client import LLM
    with LLM(s) as llm:
        for d in pick:
            pages = fig_pages(s, d)
            if not pages:
                rows.append({"doc": d, "pages": 0, "note": "该篇版面里没有图"})
                continue
            for p in pages:
                try:
                    st = measure(s, llm, d, p)
                except Exception as e:                       # noqa: BLE001
                    failures.append(f"{d} p{p}: 分析异常 {type(e).__name__}: {e}")
                    continue
                rows.append(st)
                if st["texts"] == 0:
                    failures.append(f"{d} p{p}: 图区 {st['regions']} 个但一处文字都没识别出来")
                    continue
                if st["cover"] < 0.95:
                    failures.append(f"{d} p{p}: 图内文字译出 {st['translated']}/{st['texts']}")
                if st["max_box_area_meas"] > MAX_BOX_AREA:
                    failures.append(f"{d} p{p}: 实测框面积 {st['max_box_area_meas']:.4f} 页² "
                                    f"> {MAX_BOX_AREA}")
                if len(st["region_ids"]) != len(set(st["region_ids"])):
                    failures.append(f"{d} p{p}: 重复 region_id {st['region_ids']}")
                if st["out_of_region"]:
                    failures.append(f"{d} p{p}: {st['out_of_region']} 个框越出图区")
    out = {"version": "1.19.0", "sampled_docs": len(pick), "pages": len(rows),
           "rows": rows, "failures": failures, "pass": not failures}
    (ROOT / "data" / "qa" / "spotcheck_figs.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# 图内文字专项抽查（v1.19.0，R18-②/⑤）", "",
             f"抽样 {len(pick)} 篇 / {len(rows)} 个图页；阈值：译出 ≥95%、单框面积 "
             f"≤{MAX_BOX_AREA} 页²、框不越出图区、region_id 不重复。", "",
             "| 文献 | 页 | 图区 | 文字 | 译出 | 覆盖 | 最大框面积 | 宽单行 | 覆盖对 | 越界 | snap |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if not r.get("texts") and r.get("note"):
            lines.append(f"| `{r['doc']}` | - | 0 | - | - | - | - | - |（{r['note']}）|")
            continue
        lines.append(f"| `{r['doc']}` | {r['page']} | {r['regions']} | {r['texts']} | "
                     f"{r['translated']} | {r['cover']:.1%} | {r['max_box_area']:.4f} | "
                     f"{r['wide_thin']} | {r['covered_pairs']} | {r['out_of_region']} | "
                     f"{r['snap']} |")
    lines += ["", f"**结论：{'PASS' if not failures else 'FAIL'}**（{len(failures)} 项）", ""]
    lines += [f"- {x}" for x in failures[:30]]
    (ROOT / "notes" / "reports" / "spotcheck_figs.md").write_text("\n".join(lines) + "\n",
                                                                 encoding="utf-8")
    print(json.dumps({"pass": not failures, "docs": len(pick), "pages": len(rows),
                      "failures": failures[:10]}, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
