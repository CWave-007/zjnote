#!/usr/bin/env python3
"""图内文字 / 图卡 A/B 全量对比（v1.26.0，S8）。

用户要求（2026-11-07）：
  "库中**已经做过图内文字翻译的图**要重新刷新一遍翻译，然后做迭代前后的**全量对比**；
   图的抓取也在验收范围内……效果只增不减（图片正确抓取率提高、对图中文字内容的有效翻译量只增不减）。"

本工具只做**度量与对比**，不做重算（重算用 `scripts/figs_rebuild.py --force --tag <tag>`）。

用法：
  # 1) 基线（备份目录，重算前拍快照）
  python3 scripts/figtext_ab.py metrics --dir data/qa/figtext_ab/v126-before-figures \
      --out data/qa/figtext_ab/metrics_before.jsonl
  # 2) 重算后（当前 data/figures）
  python3 scripts/figtext_ab.py metrics --dir data/figures \
      --out data/qa/figtext_ab/metrics_after.jsonl
  # 3) 对比（含"只增不减"红线判定）
  python3 scripts/figtext_ab.py compare --before data/qa/figtext_ab/metrics_before.jsonl \
      --after data/qa/figtext_ab/metrics_after.jsonl --out data/qa/figtext_ab/compare.json

指标口径（与 `zjnote/reading/figures.py::renderable` 同一判据）：
  · texts_total / texts_renderable：图内文字条目（renderable = 前端会画成热区的那部分）
  · translated_n / translated_chars：**有中文译文**的条目数与中文字符数 —— "有效翻译量"
  · bound：manifest 里能绑定到图区的卡数（图片正确抓取率的分子）
  · figs：该页版面里的图卡数（分母；缺 manifest 时退回卡数）
  · reason / crop_mode：图区来源与裁图模式（用来识别"原本就是表格题注误判"的正确消失）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ZH = re.compile(r"[\u4e00-\u9fff]")


def _files(d: Path) -> list[Path]:
    return sorted(d.glob("*/p*.zh.json"))


def _sidecar_metrics(p: Path) -> dict:
    j = json.loads(p.read_text(encoding="utf-8"))
    doc = str(j.get("doc_id") or p.parent.name.replace("__", "/"))
    page = int(j.get("page") or 0)
    regs = j.get("regions") or []
    texts_total = texts_renderable = translated_n = 0
    translated_chars = 0          # 中文（有效翻译量）
    target_chars = 0              # 目标文本总字符（含专名/数字原样保留）
    passthrough = 0               # target == source（专名/刻度，算"已处理"不算"已译"）
    containers = sentences = ocr_only = 0
    reasons: dict[str, int] = {}
    crop_modes: dict[str, int] = {}
    rects: list[list[float]] = []
    areas: list[float] = []
    ink_keep: list[float] = []
    errors = 0
    for r in regs:
        reasons[str(r.get("reason") or "")] = reasons.get(str(r.get("reason") or ""), 0) + 1
        cm = (r.get("crop_meta") or {}).get("mode") or ""
        crop_modes[cm] = crop_modes.get(cm, 0) + 1
        if (r.get("crop_meta") or {}).get("ink_keep") is not None:
            ink_keep.append(float((r.get("crop_meta") or {}).get("ink_keep")))
        rect = r.get("rect") or {}
        try:
            _rr = [round(float(rect.get(k) or 0), 3) for k in ("x0", "y0", "x1", "y1")]
            rects.append(_rr)
            areas.append(max(0.0, _rr[2] - _rr[0]) * max(0.0, _rr[3] - _rr[1]))
        except Exception:
            pass
        if r.get("error") or (r.get("snap_stats") or {}).get("error"):
            errors += 1
        if "ocr-only" in str(r.get("reason") or ""):
            ocr_only += 1
        for t in (r.get("texts") or []):
            texts_total += 1
            src = str(t.get("source") or "")
            bp = t.get("box_page") or []
            ok = (any(ch.isascii() and ch.isalpha() for ch in src)
                  and isinstance(bp, list) and len(bp) == 4
                  and float(bp[2]) > float(bp[0]) and float(bp[3]) > float(bp[1]))
            if ok:
                texts_renderable += 1
            tgt = str(t.get("target") or "")
            if tgt.strip():
                translated_n += 1
                target_chars += len(tgt)
                if ZH.search(tgt):
                    translated_chars += len(ZH.findall(tgt))
                if tgt.strip() == src.strip():
                    passthrough += 1
            if t.get("container") is True:
                containers += 1
            if t.get("sentence") is True:
                sentences += 1
    man = j.get("manifest") or []
    bound = sum(1 for m in man if m.get("region_id"))
    figs = len(man)
    # v1.26.0：**抓图正确率**必须用"裁图本身可判定"的判据，不能用 bound/figs
    # （build_manifest 对每张卡都写 region_id，两者同源恒等 → 红线永远不降，等于没量）。
    # 判据：该页有裁图 PNG + `ink_keep`（非 asis 时）≥0.7 + 区域面积 ∈ [0.005, 0.6] + 无 sidecar error。
    capture_ok = 0
    for r in regs:
        rid = str(r.get("region_id") or "")
        rect = r.get("rect") or {}
        try:
            area = (float(rect.get("x1", 0)) - float(rect.get("x0", 0))) * \
                   (float(rect.get("y1", 0)) - float(rect.get("y0", 0)))
        except Exception:
            area = 0.0
        cm = r.get("crop_meta") or {}
        ink = cm.get("ink_keep")
        idx = rid.lstrip("r") or "0"
        png_ok = (p.parent / f"p{page}_{idx}.png").is_file()
        ok = png_ok and (0.005 <= area <= 0.6) and (ink is None or float(ink) >= 0.7) \
            and not (r.get("error") or (r.get("snap_stats") or {}).get("error"))
        if ok:
            capture_ok += 1
    return {
        "doc": doc, "page": page,
        "regions": len(regs), "figs": figs, "bound": bound, "capture_ok": capture_ok,
        "binding_missing": bool(j.get("binding_missing")),
        "texts_total": texts_total, "texts_renderable": texts_renderable,
        "translated_n": translated_n, "translated_chars": translated_chars,
        "target_chars": target_chars, "passthrough": passthrough,
        "containers": containers, "sentences": sentences, "ocr_only_regions": ocr_only,
        "reasons": reasons, "crop_modes": crop_modes, "rects": rects,
        "area_max": round(max(areas), 4) if areas else 0.0,
        "ink_keep_min": round(min(ink_keep), 4) if ink_keep else None,
        "errors": errors,
        "snap_version": j.get("snap_version"),
    }


def cmd_metrics(args) -> int:
    d = ROOT / args.dir if not Path(args.dir).is_absolute() else Path(args.dir)
    files = _files(d)
    if not files:
        print(f"✗ {d} 下没有 sidecar（*/p*.zh.json）")
        return 2
    out = Path(args.out) if Path(args.out).is_absolute() else ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with out.open("w", encoding="utf-8") as f:
        for p in files:
            try:
                row = _sidecar_metrics(p)
            except Exception as e:                                # noqa: BLE001
                row = {"doc": p.parent.name.replace("__", "/"), "page": 0,
                       "error": f"{type(e).__name__}: {e}"}
            rows.append(row)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    tot = {k: sum(int(r.get(k) or 0) for r in rows)
           for k in ("regions", "figs", "bound", "capture_ok", "texts_total", "texts_renderable",
                     "translated_n", "translated_chars", "target_chars", "passthrough", "errors")}
    pages_with_text = sum(1 for r in rows if r.get("translated_n"))
    print(json.dumps({"dir": str(d), "pages": len(rows), "pages_with_translation": pages_with_text,
                      **tot, "out": str(out)}, ensure_ascii=False, indent=1))
    return 0


def cmd_compare(args) -> int:
    def load(p):
        rows = {}
        for ln in Path(p).read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            r = json.loads(ln)
            rows[(r["doc"], int(r.get("page") or 0))] = r
        return rows

    b = load(args.before)
    a = load(args.after)
    only_b = sorted(set(b) - set(a))
    only_a = sorted(set(a) - set(b))
    common = sorted(set(a) & set(b))
    regress_txt: list[dict] = []
    regress_bound: list[dict] = []
    for k in common:
        rb, ra = b[k], a[k]
        if int(ra.get("translated_chars") or 0) < int(rb.get("translated_chars") or 0):
            regress_txt.append({
                "doc": k[0], "page": k[1],
                "chars": [rb.get("translated_chars"), ra.get("translated_chars")],
                "n": [rb.get("translated_n"), ra.get("translated_n")],
                "old_reasons": rb.get("reasons"), "new_reasons": ra.get("reasons"),
                "old_crop": rb.get("crop_modes"), "new_crop": ra.get("crop_modes"),
            })
        if int(ra.get("bound") or 0) < int(rb.get("bound") or 0):
            regress_bound.append({"doc": k[0], "page": k[1],
                                  "bound": [rb.get("bound"), ra.get("bound")],
                                  "old_reasons": rb.get("reasons"), "new_reasons": ra.get("reasons")})
    tot = {}
    for k in ("regions", "figs", "bound", "capture_ok", "texts_total", "texts_renderable",
              "translated_n", "translated_chars", "target_chars"):
        tb = sum(int(b[x].get(k) or 0) for x in common)
        ta = sum(int(a[x].get(k) or 0) for x in common)
        tot[k] = {"before": tb, "after": ta, "delta": ta - tb,
                  "pct": round((ta - tb) / tb * 100, 2) if tb else None}
    # 下降页分类（v1.26.0）：
    #   table_caption —— 旧区域全是表格题注锚定，收成表卡是本轮**预期**行为；
    #   duplicate_merged —— 旧版本同一张图被收了两个区域（矩形嵌套），新版本合并成一个：
    #                       条数下降是**去重**，不是丢内容（实测 2609.36938 p5: 90+94 → 94）；
    #   crop_shrunk —— 区域数不变但矩形变小（裁图收紧，可能切掉内容，需视觉判）；
    #   card_vanished —— 少了互不包含的区域（卡片真消失，需视觉判）；
    #   text_mix —— 区域数不变、矩形不变，只是识别出的文字条目不同。
    def _inside(a, b) -> bool:
        """a 是否被 b 基本包含（容差 0.01）。"""
        return (a[0] >= b[0] - 0.01 and a[1] >= b[1] - 0.01
                and a[2] <= b[2] + 0.01 and a[3] <= b[3] + 0.01)

    def _classify(doc: str, page: int) -> str:
        rb, ra = b[(doc, page)], a[(doc, page)]
        rs = rb.get("reasons") or {}
        if rs and all("table" in (k or "") for k in rs):
            return "table_caption"
        lb, la = rb.get("rects") or [], ra.get("rects") or []
        if len(la) < len(lb) and la:
            missing = [x for x in lb if not any(_inside(x, y) for y in la)]
            if not missing:
                return "duplicate_merged"
            return "card_vanished"
        if len(la) == len(lb):
            shrunk = any((x[2] - x[0]) * (x[3] - x[1]) < (y[2] - y[0]) * (y[3] - y[1]) - 0.002
                         for x, y in zip(la, lb))
            return "crop_shrunk" if shrunk else "text_mix"
        return "text_mix"

    drops = [r for r in regress_txt + regress_bound]
    seen = set()
    classified: list[dict] = []
    for r in drops:
        k = (r["doc"], r["page"])
        if k in seen:
            continue
        seen.add(k)
        r = dict(r)
        r["kind"] = _classify(*k)
        classified.append(r)
    expected = [r for r in classified if r["kind"] in ("table_caption", "duplicate_merged")]
    unexpected = [r for r in classified if r["kind"] not in ("table_caption", "duplicate_merged")]
    result = {
        "pages": {"before": len(b), "after": len(a), "common": len(common),
                  "only_before": len(only_b), "only_after": len(only_a)},
        "totals_common_pages": tot,
        "drops": {"n": len(classified),
                  "explained": {k: sum(1 for r in classified if r["kind"] == k)
                                for k in ("table_caption", "duplicate_merged")},
                  "unexpected": len(unexpected),
                  "by_kind": {k: sum(1 for r in classified if r["kind"] == k)
                              for k in sorted({r["kind"] for r in classified})}},
        "regress_text": regress_txt[:60],
        "regress_bound": regress_bound[:60],
        "unexpected": unexpected[:60],
        "only_before_sample": [{"doc": d, "page": p,
                                "old_reasons": b[(d, p)].get("reasons")} for d, p in only_b[:40]],
        "only_after_sample": [{"doc": d, "page": p,
                               "new_reasons": a[(d, p)].get("reasons")} for d, p in only_a[:40]],
    }
    out = Path(args.out) if Path(args.out).is_absolute() else ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

    print("== 全库图内文字 / 图卡 A/B 对比 ==")
    for k, v in tot.items():
        print(f"  {k:18s} {v['before']:>9} → {v['after']:>9}  Δ{v['delta']:+d}"
              f" ({v['pct'] if v['pct'] is not None else '-'}%)")
    print(f"  页数 before={len(b)} after={len(a)} common={len(common)}"
          f" only_before={len(only_b)} only_after={len(only_a)}")
    print(f"  下降页：{len(classified)}（已解释 {len(expected)} = "
          f"{sum(1 for r in classified if r['kind'] == 'table_caption')} 表格题注 + "
          f"{sum(1 for r in classified if r['kind'] == 'duplicate_merged')} 重复区域合并；"
          f"需判定 {len(unexpected)}）")
    for r in unexpected[:12]:
        print("    ! ", r["kind"], r["doc"], "p" + str(r["page"]),
              "chars", r.get("chars"), "bound", r.get("bound"), "n", r.get("n"))
    # 红线
    ok = (tot["translated_chars"]["after"] >= tot["translated_chars"]["before"]
          and tot["translated_n"]["after"] >= tot["translated_n"]["before"]
          and tot["capture_ok"]["after"] >= tot["capture_ok"]["before"]
          and not unexpected)
    print("  红线（有效翻译量/抓图正确数只增不减 + 无未解释下降）：", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("metrics", help="从某目录的 sidecar 算指标 → jsonl")
    m.add_argument("--dir", required=True)
    m.add_argument("--out", required=True)
    m.set_defaults(func=cmd_metrics)
    c = sub.add_parser("compare", help="对比两份指标 jsonl")
    c.add_argument("--before", required=True)
    c.add_argument("--after", required=True)
    c.add_argument("--out", required=True)
    c.set_defaults(func=cmd_compare)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
