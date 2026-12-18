#!/usr/bin/env python3
"""v1.53.0：用 zjnote 自身管线（fitz + 已配置 figure_ocr/translate 路由）重生成 25 图页。

- 只调用 `zjnote.reading.figures.analyze_page`（= /doc/figures 同一条底层链路）；
- 不使用 dsh/官方 agent 模型补数据；不直接写 sidecar（由 zjnote 自己落盘/裁图）；
- 逐页记录：regions/texts/译出数/耗时/失败；失败页可重跑（幂等 force）。
用法：python3 scripts/v153_regen_figures.py [--only deepseek|qwen|attention] [--pages 1,7] [--concurrency 1]
"""
from __future__ import annotations
import argparse, json, sys, time, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PAGES = {
    "attention": ("ml.attention/1706.03762", [3, 4, 13, 14, 15]),
    "qwen": ("ml.agent/2309.16609", [3, 5, 6, 13, 59]),
    "deepseek": ("machine_learning/2412.19437", [1, 7, 10, 12, 13, 15, 16, 23, 28, 47, 49, 50, 51, 52, 53]),
}

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--pages", default="")
    ap.add_argument("--out", default=".work/v153/regen-figures.json")
    a = ap.parse_args(argv)
    from zjnote.config import load_settings
    from zjnote.llm.client import LLM
    from zjnote.reading import figures
    s = load_settings()
    todo = []
    only = [x.strip() for x in a.only.split(",") if x.strip()]
    for key, (doc, ps) in PAGES.items():
        if only and key not in only:
            continue
        if a.pages:
            want = [int(x) for x in a.pages.split(",") if x.strip()]
            ps = [p for p in ps if p in want]
        todo += [(key, doc, p) for p in ps]
    out = []
    t0 = time.time()
    with LLM(s) as llm:
        for key, doc, p in todo:
            t = time.time()
            rec = {"paper": key, "doc": doc, "page": p}
            try:
                r = figures.analyze_page(s, llm, doc, p, force=True, translate=True, persist=True)
                regs = r.get("regions") or []
                tx = [t2 for rr in regs for t2 in (rr.get("texts") or [])]
                rec.update({"ok": True, "stage": r.get("stage"), "regions": len(regs), "texts": len(tx),
                            "zh": sum(1 for t2 in tx if str(t2.get("target") or "").strip()),
                            "ms": round((time.time() - t) * 1000)})
            except Exception as e:
                rec.update({"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}",
                            "ms": round((time.time() - t) * 1000)})
                traceback.print_exc()
            out.append(rec)
            print(json.dumps(rec, ensure_ascii=False), flush=True)
            Path(a.out).write_text(json.dumps({"elapsed_s": round(time.time() - t0, 1), "pages": out},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE", len(out), "elapsed", round(time.time() - t0, 1), flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
