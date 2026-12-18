#!/usr/bin/env python3
"""scripts/reader_probe.py —— 阅读器版式适配的量化探针（v1.37.0 / 第三十六轮 · R5）

## 为什么需要它（也是为什么要重做基线）

2026-11-16 我先随手抽了 300 页，得出"判单栏但正文左右双簇只有 2/58"，这个数是**错的**，
错在两处，必须记下来防止再犯：

1. **静默丢样本**：全库 15,519 页里 **10,700 页（69%）的 `blocks_json` 是空的**（版面按需构建，
   只有被打开/翻译过的页才落块）。脚本 `continue` 掉这些页 → 只在"已处理的 31%"里抽样，
   天然乐观，而且用户随手点开一篇新论文根本不在这个集合里。
   → 本脚本对每页调用 `layout.page_blocks()`（**按需构建/自愈**），抽到的页一定会被真正处理。
2. **检测器把要抓的病过滤掉了**：旧检测只统计 **宽度 ≤0.62 的块**，而"误判成单栏"的典型症状
   恰恰是**块横跨 gutter**（AgentSSL p1 的 b6 跨 `x[0.174,0.800]`）→ 被自己排除。
   → 本脚本判"双栏正文"用 **行（lines）** 的左右分布，**不用块**；"跨栏合并"单独作为一个指标统计。

## 指标（每页）

| 键 | 含义 | 期望方向 |
|---|---|---|
| `two_col_body` | 正文行里"左锚"与"右锚"各 ≥4 行、且占正文行 ≥50% → 该页正文是双栏 | 与 `kind` 对照，不一致即误判 |
| `kind` | 版面自报的单/双栏（`one`/`two`/`mixed`） | — |
| `cross_gutter_blocks` | 正文块里**横跨 gutter** 且宽度 >0.55 的块数（左右栏被并成一段） | **越低越好** |
| `col_unassigned` | 双栏页里 `col=-1` 的块数 | 越低越好 |
| `order_ok` | 同列内 `order` 单调（阅读顺序没串） | 越高越好 |
| `title_w` | 标题块宽度（归一化） | ≥0.55 视为完整 |
| `ref_before_refs` | `role=reference` 却出现在 `References/参考文献` 标题**之前**的块数 | 越低越好 |
| `table_on_text` | `role=table` 但内容是"≥3 个首字母大写词且无数字"的块数 | 越低越好 |
| `fig_crop_iou` | 有 `fig_rect_layout` 的页里，侧车 crop 与它的 IoU | ≥0.5 视为贴合 |

## 用法

    python3 scripts/reader_probe.py --sample 100 --pages 2 --out data/qa/reader_probe_base.json
    python3 scripts/reader_probe.py --sample 100 --pages 2 --rebuild --out ..._fix.json
    python3 scripts/reader_probe.py --diff data/qa/reader_probe_base.json data/qa/reader_probe_fix.json

`--rebuild`：按当前代码**强制重抽**该页版面（`lv+1`），用于修复前后同集对照。
纯本地，**零 LLM 调用**。
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
import time
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

REFS_RE = re.compile(r"^\s*(?:\d+\.?\s*)?(references|bibliography|参考文献)\s*$", re.I)
CAP_TOKEN = re.compile(r"^[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-\.]*$")


def _pick_docs(settings, sample: int) -> list[str]:
    """按领域分层抽样：每个领域轮转取，避免抽到单一方向。"""
    conn = _guard.sqlite_ro(settings.data_dir / "index.sqlite")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT doc_id, domain FROM documents"
            " WHERE has_pdf=1 ORDER BY domain, doc_id").fetchall()
    finally:
        conn.close()
    by_dom: dict[str, list[str]] = {}
    for r in rows:
        by_dom.setdefault(r["domain"], []).append(r["doc_id"])
    rnd = random.Random(137)
    for v in by_dom.values():
        rnd.shuffle(v)
    out: list[str] = []
    i = 0
    while len(out) < sample and any(by_dom.values()):
        for dom in sorted(by_dom):
            if by_dom[dom] and len(out) < sample:
                out.append(by_dom[dom].pop())
        i += 1
        if i > 10000:
            break
    return out


def _line_split(lines: list[dict]) -> dict:
    """用**行**判正文是不是双栏（这正是旧检测漏掉的地方）。"""
    body = [l for l in lines
            if float(l.get("y0") or 0) >= 0.25 and len(str(l.get("t") or "")) >= 15]
    if len(body) < 8:
        return {"body_lines": len(body), "left": 0, "right": 0, "two_col_body": False}
    left = sum(1 for l in body if float(l.get("x1") or 0) <= 0.55)
    right = sum(1 for l in body if float(l.get("x0") or 0) >= 0.45)
    two = left >= 4 and right >= 4 and (left + right) / len(body) >= 0.5
    return {"body_lines": len(body), "left": left, "right": right, "two_col_body": two}


def _page_metrics(settings, doc_id: str, page: int, *, rebuild: bool) -> dict:
    from zjnote.reading import layout as lay
    if rebuild:
        # 强制重抽这一页（真实入口是 rag.index.reflow_one_page；旧写法 build_page 不存在，
        # 会让"修复前/修复后"其实读到同一份数据 —— 这类静默失效必须在 A/B 前抓住）。
        try:
            from zjnote.rag import index as _idx
            _idx.reflow_one_page(settings, doc_id, page)
        except Exception as e:                                    # noqa: BLE001
            return {"doc": doc_id, "page": page,
                    "error": f"rebuild 失败 {type(e).__name__}: {str(e)[:80]}"}
    pb = lay.page_blocks(settings, doc_id, page, write=False)  # P1-9b：探针只读
    cols = pb.get("columns") or {}
    kind = (cols or {}).get("kind") or ""
    gutter = float((cols or {}).get("gutter") or (0.5 if kind == "two" else 0.0))
    blocks = pb.get("blocks") or []
    g = gutter if kind in ("two", "mixed") and gutter else 0.5

    # 原始行（判双栏正文只能靠行）
    try:
        conn = _guard.sqlite_ro(settings.data_dir / "index.sqlite")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT lines_json FROM page_layout WHERE doc_id=? AND page=?"
                           " ORDER BY lv DESC LIMIT 1", (doc_id, page)).fetchone()
        conn.close()
        lines = json.loads(row["lines_json"]) if row and row["lines_json"] else []
    except Exception:
        lines = []
    ls = _line_split(lines)

    body = [b for b in blocks if (b.get("role") in ("body", "reference")) and b.get("rect")]
    cross = [b for b in body
             if float(b["rect"]["x0"]) < g - 0.02 and float(b["rect"]["x1"]) > g + 0.02
             and (float(b["rect"]["x1"]) - float(b["rect"]["x0"])) > 0.55]
    unassigned = [b for b in blocks if b.get("col") in (-1, None)] if kind in ("two", "mixed") else []
    # 阅读顺序：同列内 order 单调
    order_ok = True
    for c in (0, 1):
        seq = [b for b in blocks if b.get("col") == c and b.get("rect")]
        ys = [float(b["rect"]["y0"]) for b in sorted(seq, key=lambda x: x.get("order") or 0)]
        if any(ys[i + 1] < ys[i] - 1e-6 for i in range(len(ys) - 1)):
            order_ok = False
    title = next((b for b in blocks if b.get("role") == "title" and b.get("rect")), None)
    title_w = round(float(title["rect"]["x1"]) - float(title["rect"]["x0"]), 3) if title else 0.0
    refs_idx = None
    for i, b in enumerate(blocks):
        if REFS_RE.match(str(b.get("text") or "").strip()):
            refs_idx = i
            break
    ref_before = 0
    for i, b in enumerate(blocks):
        if b.get("role") == "reference" and (refs_idx is None or i < refs_idx):
            ref_before += 1
    table_on_text = 0
    for b in blocks:
        if b.get("role") != "table":
            continue
        t = str(b.get("text") or "").strip()
        toks = t.split()
        caps = [x for x in toks if CAP_TOKEN.match(x.strip(",.∗*"))]
        if len(toks) >= 3 and len(caps) >= 3 and not re.search(r"\d", t):
            table_on_text += 1
    fig_iou = None
    try:
        sp = ROOT / "data" / "figures" / (doc_id.replace("/", "__")) / f"p{page}.zh.json"
        if sp.is_file():
            sd = json.loads(sp.read_text(encoding="utf-8"))
            for r in (sd.get("regions") or []):
                fr = ((r.get("crop_meta") or {}).get("fig_rect_layout") or {})
                cr = r.get("crop_rect") or {}
                if fr and cr:
                    x0 = max(fr.get("x0", 0), cr.get("x0", 0)); y0 = max(fr.get("y0", 0), cr.get("y0", 0))
                    x1 = min(fr.get("x1", 0), cr.get("x1", 0)); y1 = min(fr.get("y1", 0), cr.get("y1", 0))
                    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
                    a1 = max(1e-9, (fr.get("x1", 0) - fr.get("x0", 0)) * (fr.get("y1", 0) - fr.get("y0", 0)))
                    a2 = max(1e-9, (cr.get("x1", 0) - cr.get("x0", 0)) * (cr.get("y1", 0) - cr.get("y0", 0)))
                    fig_iou = round(inter / (a1 + a2 - inter), 3)
                    break
    except Exception:
        fig_iou = None
    return {"doc": doc_id, "page": page, "kind": kind, "gutter": round(g, 3),
            "lines": ls, "blocks": len(blocks),
            "cross_gutter_blocks": len(cross), "col_unassigned": len(unassigned),
            "order_ok": order_ok, "title_w": title_w,
            "ref_before_refs": ref_before, "table_on_text": table_on_text,
            "fig_crop_iou": fig_iou}


def _summary(rows: list[dict]) -> dict:
    n = len(rows) or 1
    mism = [r for r in rows if r["lines"].get("two_col_body") and r["kind"] == "one"]
    two_pages = [r for r in rows if r["lines"].get("two_col_body")]
    return {
        "pages": len(rows),
        "two_col_body_pages": len(two_pages),
        "kind_one_but_two_col": len(mism),
        "kind_mismatch_rate": round(len(mism) / max(1, len(two_pages)) * 100, 1),
        "pages_with_cross_gutter_blocks": sum(1 for r in rows if r["cross_gutter_blocks"] > 0),
        "cross_gutter_blocks_total": sum(r["cross_gutter_blocks"] for r in rows),
        "pages_with_unassigned_col": sum(1 for r in rows if r["col_unassigned"] > 0),
        "order_bad_pages": sum(1 for r in rows if not r["order_ok"]),
        "title_short_pages": sum(1 for r in rows if r["title_w"] and r["title_w"] < 0.55),
        "ref_before_refs_total": sum(r["ref_before_refs"] for r in rows),
        "table_on_text_total": sum(r["table_on_text"] for r in rows),
        "fig_pages": sum(1 for r in rows if r["fig_crop_iou"] is not None),
        "fig_iou_bad_pages": sum(1 for r in rows
                                 if r["fig_crop_iou"] is not None and r["fig_crop_iou"] < 0.5),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=100)
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--rebuild", action="store_true", help="强制重抽版面（修复前后对照用）")
    ap.add_argument("--out", default="data/qa/reader_probe.json")
    ap.add_argument("--diff", nargs=2, metavar=("BASE", "NEW"))
    args = ap.parse_args()

    if args.diff:
        b = json.loads(Path(args.diff[0]).read_text(encoding="utf-8"))
        n = json.loads(Path(args.diff[1]).read_text(encoding="utf-8"))
        print(f"{'指标':32} {'修复前':>10} {'修复后':>10}  方向")
        for k in b["summary"]:
            bv, nv = b["summary"][k], n["summary"].get(k)
            arrow = ""
            if isinstance(bv, (int, float)) and isinstance(nv, (int, float)) and k != "pages":
                worse = ("cross_gutter", "unassigned", "order_bad", "title_short", "ref_before",
                         "table_on_text", "iou_bad", "kind_mismatch")
                better = any(w in k for w in worse)
                arrow = "↓ 好" if (nv < bv and better) else ("↑ 好" if (nv > bv and not better) else
                          ("↑ 差" if (nv > bv and better) else "↓ 差" if (nv < bv) else "="))
            print(f"{k:32} {bv:>10} {nv:>10}  {arrow}")
        return 0

    from zjnote.config import load_settings
    s = load_settings()
    docs = _pick_docs(s, args.sample)
    rows: list[dict] = []
    t0 = time.time()
    for i, doc in enumerate(docs, 1):
        for pg in range(1, args.pages + 1):
            try:
                r = _page_metrics(s, doc, pg, rebuild=args.rebuild)
            except Exception as e:                                # noqa: BLE001
                rows.append({"doc": doc, "page": pg, "error": f"{type(e).__name__}: {str(e)[:80]}"})
                continue
            rows.append(r)
        if i % 10 == 0:
            print(f"  [{i}/{len(docs)}] {time.time()-t0:.0f}s", flush=True)
    ok = [r for r in rows if "error" not in r]
    out = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rebuild": bool(args.rebuild),
           "sample": args.sample, "pages": args.pages,
           "summary": _summary(ok), "errors": len(rows) - len(ok), "rows": rows}
    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["summary"], ensure_ascii=False, indent=1))
    print(f"耗时 {time.time()-t0:.0f}s → {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
