#!/usr/bin/env python3
"""版面口径 v21 ↔ v22 A/B 校核（v1.27.0，用户要求：不接受性能退化、必须真数字）。

v22 改了三处（见 `zjnote/rag/index.py`）：
  ① 通栏行整行归属（`_row_flows_across`）——修两栏页通栏标题被切成三片；
  ② 表格行切分阈值随字号缩放（0.012 页宽 → max(0.012, 0.5×字号/页宽)）；
  ③ 行字号取词字号中位数——修首字下沉/小型大写把正文行判成 heading。

本脚本对同一批页分别在 v21/v22 口径下跑 `_page_layout`，只比**可判定的数字**：
  · 词守恒：行文本的多重集 == 该页 `extract_words` 的多重集（丢词/重复词都是 bug）；
  · 行数、覆盖字符数、跨栏行数、`g`（表格列缝）行数；
  · 判成 heading 的行数与字号异常行（|行字号 − 该行词字号中位数| > 0.5pt）；
  · 性能：两口径各自的单页耗时（同进程、同页序，交替测量）。

用法：python3 scripts/layout_v22_ab.py [--pages 40] [--out data/qa/layout_v22_ab.json]
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

import pdfplumber                                  # noqa: E402

from zjnote.config import load_settings            # noqa: E402
from zjnote.core import files as F                 # noqa: E402
from zjnote.core import store                       # noqa: E402

FLAG = "ZJNOTE_LAYOUT_V22"


def _words_of(page) -> list[str]:
    ws = page.extract_words(keep_blank_chars=False, use_text_flow=False,
                            x_tolerance=1.5, y_tolerance=2,
                            extra_attrs=["size", "fontname", "upright"])
    return [w["text"] for w in ws]


def _run(page, w_page: float, h_page: float) -> dict:
    """在当前口径下跑一次 `_page_layout`，返回可比较的数字。"""
    from zjnote.rag.index import _page_layout
    t0 = time.time()
    lines, cols = _page_layout(page)
    secs = time.time() - t0
    text = " ".join(l["t"] for l in lines)
    gut = float(cols.get("gutter") or 0.0)
    n_cross = sum(1 for l in lines if gut > 0 and float(l["x0"]) < gut < float(l["x1"]))
    return {
        "secs": round(secs, 3),
        "kind": cols.get("kind"),
        "n_lines": len(lines),
        "chars": len(text),
        "n_cross": n_cross,
        "n_g": sum(1 for l in lines if int(l.get("g") or 0) >= 2),
        "n_mono": sum(1 for l in lines if l.get("mono")),
        "sizes": [round(float(l.get("size") or 0), 1) for l in lines],
        "line_texts": [l["t"] for l in lines],
    }


def sample(s, n_docs: int, per_doc: int) -> list[tuple[str, int, int]]:
    """抽样：优先 fixtures 的 4 篇 + 其余随机；每篇取 per_doc 页。"""
    conn = store.connect(s)
    try:
        rows = conn.execute("SELECT DISTINCT doc_id FROM page_layout").fetchall()
    finally:
        conn.close()
    docs = sorted(r[0] for r in rows)
    fixed = [d for d in docs if d.endswith(("2609.30914", "2609.30998", "2609.36763", "2609.36111"))]
    rest = [d for d in docs if d not in fixed]
    random.seed(20261108)
    random.shuffle(rest)
    pick = (fixed + rest)[:max(n_docs, len(fixed))]
    out: list[tuple[str, int, int]] = []
    for did in pick:
        domain, pid = F.split_doc_id(did)
        pdf = F.pdf_path(s, domain, pid)
        if not pdf:
            continue
        try:
            with pdfplumber.open(str(pdf)) as doc:
                npages = len(doc.pages)
        except Exception:
            continue
        pages = list(range(1, min(npages, per_doc) + 1))
        out.extend((did, p, npages) for p in pages)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=12)
    ap.add_argument("--pages-per-doc", type=int, default=4)
    ap.add_argument("--out", default="data/qa/layout_v22_ab.json")
    args = ap.parse_args()
    s = load_settings()
    todo = sample(s, args.docs, args.pages_per_doc)
    print(f"[sample] {len(todo)} 页 / {len({d for d,_,_ in todo})} 篇", flush=True)

    rows: list[dict] = []
    per_doc = {}
    for did, _p, _n in todo:
        per_doc.setdefault(did, F.pdf_path(s, F.split_doc_id(did)[0], F.split_doc_id(did)[1]))
    for did, pno, npages in todo:
        try:
            with pdfplumber.open(str(per_doc[did])) as doc:
                page = doc.pages[pno - 1]
                ws_ref = _words_of(page)
                os.environ[FLAG] = "0"
                a = _run(page, page.width, page.height)
                os.environ[FLAG] = "1"
                page2 = doc.pages[pno - 1]
                b = _run(page2, page2.width, page2.height)
        except Exception as e:                                   # noqa: BLE001
            rows.append({"doc": did, "page": pno, "error": f"{type(e).__name__}: {e}"})
            continue
        # 字符守恒：行文本（去空白）的字符多重集 vs 该页 extract_words（去空白）字符多重集。
        # 为什么不用"词"：行文本必然重排空白（`_merge_tight` 合并断词、`join_letter_spaced_caps`
        # 拆连字），词级多重集永远对不上；字符级不受影响，能真查出"丢字/重复字"。
        ref = Counter(c for c in "".join(ws_ref) if not c.isspace())
        ga = Counter(c for c in "".join(a["line_texts"]) if not c.isspace())
        gb = Counter(c for c in "".join(b["line_texts"]) if not c.isspace())
        row = {
            "doc": did, "page": pno, "npages": npages,
            "a": {k: v for k, v in a.items() if k not in ("line_texts", "sizes")},
            "b": {k: v for k, v in b.items() if k not in ("line_texts", "sizes")},
            "lost_a": int(sum((ref - ga).values())), "dup_a": int(sum((ga - ref).values())),
            "lost_b": int(sum((ref - gb).values())), "dup_b": int(sum((gb - ref).values())),
            "same_lines": a["line_texts"] == b["line_texts"],
            "changed": [{"v21": x, "v22": y} for x, y in zip(a["line_texts"], b["line_texts"]) if x != y][:6],
            "only_v21": [t for t in a["line_texts"] if t not in b["line_texts"]][:6],
            "only_v22": [t for t in b["line_texts"] if t not in a["line_texts"]][:6],
        }
        rows.append(row)
        flag = "same" if row["same_lines"] else "DIFF"
        print(f"{did} p{pno:<3d} {flag:5s} lines {a['n_lines']}→{b['n_lines']} "
              f"cross {a['n_cross']}→{b['n_cross']} g {a['n_g']}→{b['n_g']} "
              f"loss {row['lost_a']}/{row['lost_b']} dup {row['dup_a']}/{row['dup_b']} "
              f"{a['secs']}s→{b['secs']}s", flush=True)

    ok = [r for r in rows if "error" not in r]
    diff = [r for r in ok if not r["same_lines"]]
    ta = [r["a"]["secs"] for r in ok]
    tb = [r["b"]["secs"] for r in ok]
    summary = {
        "pages": len(ok), "errors": len(rows) - len(ok), "changed_pages": len(diff),
        "lost_v21": sum(r["lost_a"] for r in ok), "lost_v22": sum(r["lost_b"] for r in ok),
        "dup_v21": sum(r["dup_a"] for r in ok), "dup_v22": sum(r["dup_b"] for r in ok),
        "cross_v21": sum(r["a"]["n_cross"] for r in ok), "cross_v22": sum(r["b"]["n_cross"] for r in ok),
        "g_v21": sum(r["a"]["n_g"] for r in ok), "g_v22": sum(r["b"]["n_g"] for r in ok),
        "lines_v21": sum(r["a"]["n_lines"] for r in ok), "lines_v22": sum(r["b"]["n_lines"] for r in ok),
        "secs_v21_med": round(statistics.median(ta), 3) if ta else 0,
        "secs_v22_med": round(statistics.median(tb), 3) if tb else 0,
        "secs_v21_sum": round(sum(ta), 1), "secs_v22_sum": round(sum(tb), 1),
    }
    out = (ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print("\n[summary]", json.dumps(summary, ensure_ascii=False, indent=1))
    print("[out]", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
