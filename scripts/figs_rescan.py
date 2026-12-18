#!/usr/bin/env python3
"""图卡库刷新与差异报告（v1.25.0，S4）。

换代后库里的图卡会变（新增"题注救回"与"无题注"两类）。这个脚本**只做记录与核对**，
真正的重算发生在 `page_blocks` 冷路径（块缓存版本一变就会重算）。

产出：
  ① 每篇文档的卡数变化（对比 `data/qa/figbench/<baseline>.json` 的 per_doc）
  ② 新增卡按路径（cap / free）与 kind 的分布
  ③ 孤儿裁图（`data/figures/<doc>/p*.png` 里没有任何卡引用的文件）
用法：
  python3 scripts/figs_rescan.py --docs 20 --baseline dev_v1240.json
  python3 scripts/figs_rescan.py --all --baseline dev_v1240.json
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.qa import figbench                  # noqa: E402
from zjnote.reading import layout as L          # noqa: E402


def scan(settings, docs: list[str]) -> dict:
    added = Counter()
    kinds = Counter()
    per_doc = {}
    orphans = []
    for k, doc in enumerate(docs, 1):
        try:
            import pdfplumber

            from zjnote.core import files as F
            dom, pid = F.split_doc_id(doc)
            pdf = F.pdf_path(settings, dom, pid)
            if not pdf:
                continue
            with pdfplumber.open(str(pdf)) as d:
                npages = len(d.pages)
        except Exception:
            continue
        used = set()
        cards = 0
        new_cards = 0
        for pg in range(1, npages + 1):
            try:
                pb = L.page_blocks(settings, doc, pg)
            except Exception:
                continue
            for b in pb.get("blocks") or []:
                if b.get("unit") != "figure" or not b.get("fig"):
                    continue
                f = b["fig"]
                cards += 1
                ad = f.get("admit") or {}
                if ad:
                    new_cards += 1
                    added[str(ad.get("path"))] += 1
                kinds[str(f.get("kind") or "?")] += 1
                if f.get("img"):
                    used.add(str(f["img"]))
        figdir = Path(settings.data_dir) / "figures" / doc.replace("/", "__")
        if figdir.is_dir():
            for p in sorted(figdir.glob("p*_*.png")):
                if p.name not in used:
                    orphans.append(f"{doc}/{p.name}")
        per_doc[doc] = {"pages": npages, "cards": cards, "new_cards": new_cards}
        if k % 5 == 0:
            print(f"  … {k}/{len(docs)} 篇 · 卡 {cards}", flush=True)
    return {"per_doc": per_doc, "added_by_path": dict(added),
            "kinds": dict(kinds), "orphans": orphans}


def main() -> int:
    docs_n, baseline = 20, "dev_v1240.json"
    use_all = "--all" in sys.argv
    for a in sys.argv[1:]:
        if a.startswith("--docs="):
            docs_n = int(a.split("=", 1)[1])
        if a.startswith("--baseline="):
            baseline = a.split("=", 1)[1]
    s = load_settings()
    dev = figbench.dev_docs(s)
    docs = dev if use_all else dev[:docs_n]
    print(f"[rescan] {len(docs)} 篇（{'全部' if use_all else f'前 {docs_n} 篇'}）", flush=True)
    out = scan(s, docs)
    bp = figbench.baseline_path(s, "v1.24.0")
    if not bp.is_file():
        bp = Path(s.data_dir) / "qa" / "figbench" / baseline
    if bp.is_file():
        base = (json.loads(bp.read_text(encoding="utf-8")).get("reports") or {}).get("dev") or {}
        old = base.get("per_doc") or {}
        changed = {d: (old.get(d, {}).get("cards"), v["cards"])
                   for d, v in out["per_doc"].items() if d in old and old[d].get("cards") != v["cards"]}
        out["baseline_cards"] = sum(int((old.get(d) or {}).get("cards") or 0) for d in out["per_doc"])
        out["changed_docs"] = {k: {"before": v[0], "after": v[1]} for k, v in list(changed.items())[:60]}
        out["changed_n"] = len(changed)
    print(json.dumps({"docs": len(out["per_doc"]),
                      "cards": sum(v["cards"] for v in out["per_doc"].values()),
                      "new_cards": sum(v["new_cards"] for v in out["per_doc"].values()),
                      "baseline_cards": out.get("baseline_cards"),
                      "changed_docs": out.get("changed_n"),
                      "added_by_path": out["added_by_path"],
                      "kinds": out["kinds"],
                      "orphans": len(out["orphans"])}, ensure_ascii=False, indent=1))
    dst = Path(s.data_dir) / "qa" / "figs_rescan" / "diff.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", dst)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
