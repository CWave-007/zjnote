#!/usr/bin/env python3
"""逐段覆盖体检（v1.13.0，T15）：**不开 Chrome**，把"每页应有几张卡、每张卡有没有译文"算清楚。

为什么要它：用户看到的"缺段"有两个来源——
  ① 块被判成 `role=junk` → CSS 隐藏（译文在、卡片没了）；
  ② 块根本没译文（翻译链路漏块）。
两者都必须在**视觉验收之前**先用机械口径查干净，否则视觉专员只能看到"少了几段"，说不清原因。

判定口径（每块一个 status）：
  translated  有 target/sentences[].target
  skipped     显式不译且有原因（table/code/reference/公式噪声…）
  missing     应有译文却没有 → **红**
另外单独统计：
  hidden      role=junk 但正文 ≥40 字（会被 CSS 藏掉）→ **红**
  figs/tables 该页应出的图卡/表卡数量（供视觉验收对数）

用法：
  `PYTHONPATH=.pylibs:. python3 scripts/qa_para_coverage.py`                    # 默认四篇锚点 × 3 页
  `... --doc dc-network/2609.30914 --pages 1,2,4 --json out.json`
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from zjnote.config import load_settings
from zjnote.core import store
from zjnote.reading import layout as L

ROOT = Path(__file__).resolve().parent.parent

# §9.1 的四篇锚点（2 单栏 + 2 双栏）× 3 页
ANCHORS = [
    ("dc-network/2610.02240", [1, 7, 5], "单栏 A"),
    ("model-perf/2501.07451", [1, 44, 4], "单栏 B"),
    ("dc-network/2609.30914", [1, 8, 4], "双栏 A"),
    ("dc-network/2401.02669", [1, 7, 3], "双栏 B"),
]

SKIP_OK = {"table", "code", "reference"}


def _translation(settings, doc_id: str, page: int) -> dict:
    safe = doc_id.replace("/", "__")
    p = settings.data_dir / "translations" / safe / f"p{page}.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def ensure_translated(settings, doc_id: str, page: int, *, target: str = "zh") -> dict:
    """把这一页**先翻出来**再体检（阅读器打开页面时也是这么走的）。

    为什么必须显式翻：解析器的"缺译"有两种含义——(a) 链路漏块（真 bug）；
    (b) 这一页压根没被打开过（还没翻）。不先翻就分不清，会把"没翻过"当"漏块"报红。
    """
    from zjnote.llm.client import LLM
    from zjnote.reading import layout as _layout
    from zjnote.reading import translate as translate_mod
    try:
        blocks = _layout.page_blocks(settings, doc_id, page)["blocks"]
        with LLM(settings) as llm:
            res = translate_mod.translate_page(settings, llm, doc_id, page,
                                               target=target, blocks=blocks) or {}
        translate_mod.write_sidecar(settings, doc_id, page, res)   # 与 API 端点同一落盘路径
        return res
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def _inside_figure(settings, doc_id: str, page: int, rect: dict) -> bool:
    """块是否落在图区里（图内文字由**图卡热区**承载，不该再单独出卡）。"""
    try:
        from zjnote.reading import figures as _fig
        regs = _fig.detect_regions(settings, doc_id, page) or []
    except Exception:
        regs = []
    if not rect:
        return False
    cx = (float(rect.get("x0", 0)) + float(rect.get("x1", 1))) / 2
    cy = (float(rect.get("y0", 0)) + float(rect.get("y1", 1))) / 2
    for r in regs:
        if (float(r.get("x0", 0)) <= cx <= float(r.get("x1", 1))
                and float(r.get("y0", 0)) <= cy <= float(r.get("y1", 1))):
            return True
    return False


def check_page(settings, doc_id: str, page: int) -> dict:
    pb = L.page_blocks(settings, doc_id, page)
    blocks = [b for b in (pb.get("blocks") or []) if not b.get("junk")]
    tr = _translation(settings, doc_id, page)
    tmap = {b.get("block_id"): b for b in (tr.get("blocks") or [])}
    rows = []
    for b in blocks:
        t = tmap.get(b["block_id"]) or {}
        target = str(t.get("target") or "").strip()
        if not target:
            target = " ".join(str(s.get("target") or "").strip()
                              for s in (t.get("sentences") or [])).strip()
        role = str(b.get("role") or "body")
        skip = t.get("skip_reason") or ""
        text = str(b.get("text") or "")
        if target:
            status = "translated"
        elif skip:
            status = "skipped"
        elif role in SKIP_OK:
            status = "skipped"                      # 角色天然不译（表格/代码/参考文献）
        elif len(text) < 12:
            status = "skipped"                      # 碎片（页码/标记）不算缺译
        else:
            status = "missing"
        rows.append({"block": b["block_id"], "role": role, "status": status,
                     "skip": skip, "n": len(text), "head": text[:48],
                     "fig": bool(b.get("unit") == "figure"),
                     "tbl": bool(b.get("tbl")),
                     "hidden_junk": (role == "junk" and len(text) >= 40
                                     and not _inside_figure(settings, doc_id, page,
                                                            b.get("rect") or {})),
                     "in_figure": _inside_figure(settings, doc_id, page, b.get("rect") or {})
                     if role == "junk" and len(text) >= 40 else False})
    return {
        "doc_id": doc_id, "page": page, "blocks": len(blocks),
        "translated": sum(1 for r in rows if r["status"] == "translated"),
        "skipped": sum(1 for r in rows if r["status"] == "skipped"),
        "missing": sum(1 for r in rows if r["status"] == "missing"),
        "hidden": sum(1 for r in rows if r["hidden_junk"]),
        "figs": sum(1 for r in rows if r["fig"]),
        "tables": sum(1 for r in rows if r["tbl"]),
        "rows": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default="")
    ap.add_argument("--pages", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--translate", action="store_true",
                    help="体检前先把这些页翻出来（否则会把“没翻过”误报成“漏块”）")
    a = ap.parse_args()
    s = load_settings()
    tasks = ([(a.doc, [int(x) for x in a.pages.split(",") if x.strip()], "自定义")]
             if a.doc and a.pages else ANCHORS)
    out = []
    for doc, pages, label in tasks:
        for pg in pages:
            try:
                if a.translate:
                    tr = ensure_translated(s, doc, pg)
                    if tr.get("error"):
                        print(f"[WARN] {doc} p{pg} 翻译失败：{tr['error']}")
                r = check_page(s, doc, pg)
            except Exception as e:
                r = {"doc_id": doc, "page": pg, "error": f"{type(e).__name__}: {e}"}
            r["label"] = label
            out.append(r)
            if "error" in r:
                print(f"[{label}] {doc} p{pg}: ERROR {r['error']}")
                continue
            flag = "OK " if (r["missing"] == 0 and r["hidden"] == 0) else "RED"
            print(f"[{flag}] {label:7} {doc:26} p{pg:<3} 块 {r['blocks']:>2} · 译 {r['translated']:>2} "
                  f"· 跳 {r['skipped']:>2} · 缺 {r['missing']:>2} · 藏 {r['hidden']:>2} "
                  f"· 图 {r['figs']} · 表 {r['tables']}")
            for row in r["rows"]:
                if row["status"] == "missing" or row["hidden_junk"]:
                    print(f"      ! {row['block']} {row['role']:9} {row['status']:9} "
                          f"skip={row['skip']!r} n={row['n']} | {row['head']!r}")
    tot = {"pages": len([x for x in out if "error" not in x]),
           "blocks": sum(x.get("blocks", 0) for x in out),
           "translated": sum(x.get("translated", 0) for x in out),
           "missing": sum(x.get("missing", 0) for x in out),
           "hidden": sum(x.get("hidden", 0) for x in out),
           "figs": sum(x.get("figs", 0) for x in out),
           "tables": sum(x.get("tables", 0) for x in out)}
    print(f"合计：页 {tot['pages']} · 块 {tot['blocks']} · 有译文 {tot['translated']} "
          f"· 缺译 {tot['missing']} · 隐藏 {tot['hidden']} · 图 {tot['figs']} · 表 {tot['tables']}")
    # V24：覆盖率（有译文 /(有译文+缺译)）必须 ≥98%，且隐藏块必须为 0
    denom = tot["translated"] + tot["missing"]
    cov = (tot["translated"] / denom) if denom else 1.0
    print(f"V24 覆盖率 {cov*100:.1f}%（阈值 ≥98%）· 隐藏块 {tot['hidden']}（阈值 0）")
    tot["coverage"] = round(cov, 4)
    tot["v24_pass"] = bool(cov >= 0.98 and tot["hidden"] == 0)
    if a.json:
        Path(a.json).write_text(json.dumps({"summary": tot, "pages": out},
                                           ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON →", a.json)
    return 0 if tot["missing"] == 0 and tot["hidden"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
