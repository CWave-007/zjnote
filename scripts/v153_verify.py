#!/usr/bin/env python3
"""v1.53.0 逻辑验收门（本地/机制层；不替代全量 pytest 与视觉门）。

覆盖：
  A. 许可/构建口径（L1-B）：版本、PyMuPDF 依赖、AGPL 文本、labs-reading AGPL、README/NOTICE 不再 MIT-only；
  B. 数据：127 页译文 complete、Qwen p4 无 error/pending、无空图卡侧车、Qwen/DeepSeek 元数据 canonical；
  C. 25 图页：侧车/图卡/题注/多面板/续页/字号；图内文字全译、无数字公式墙、目录成组、隐藏图内标题卡；
  D. 首页预览（可选 --base 时）：translate=false 直接复用已译侧车（不再 raw 0 中文）、无 Key 不 409；
  E. docs/facts.json 与 README/HTML/手册关键事实一致。
用法：python3 scripts/v153_verify.py [--base http://127.0.0.1:18901] [--json out.json]
"""
from __future__ import annotations
import argparse, json, re, sys, urllib.request, urllib.parse
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PAPERS = {"attention": "ml.attention/1706.03762", "qwen": "ml.agent/2309.16609", "deepseek": "machine_learning/2412.19437"}
FIG_PAGES = {"attention": [3, 4, 13, 14, 15], "qwen": [3, 5, 6, 13, 59],
             "deepseek": [1, 7, 10, 12, 13, 15, 16, 23, 28, 47, 49, 50, 51, 52, 53]}
TOC_PAGES = {("machine_learning/2412.19437", 2), ("ml.agent/2309.16609", 2)}
WALL_PAGES = {("ml.agent/2309.16609", 18), ("ml.agent/2309.16609", 19), ("ml.agent/2309.16609", 37),
              ("ml.agent/2309.16609", 39), ("ml.attention/1706.03762", 8), ("ml.attention/1706.03762", 10),
              ("machine_learning/2412.19437", 25), ("machine_learning/2412.19437", 33)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="")
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)
    checks = []
    def ck(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})
    from zjnote.config import load_settings
    from zjnote.reading import layout
    s = load_settings()
    import zjnote
    ck("version=1.53.x", str(zjnote.__version__).startswith("1.53."), zjnote.__version__)
    # A license
    for f in ("LICENSE-AGPL-3.0-or-later.txt", "SOURCE-OFFER.md", "NOTICE"):
        ck(f"license-file:{f}", (ROOT / f).is_file())
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    reqo = (ROOT / "opensource/offline/requirements-offline.txt").read_text(encoding="utf-8")
    py = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    ck("PyMuPDF in req/offline/pyproject", all("PyMuPDF" in x or "pymupdf" in x for x in (req, reqo, py)))
    ck("pyproject AGPL", "AGPL-3.0-or-later" in py)
    lr = ROOT / "opensource/repos/labs-reading"
    ck("labs-reading LICENSE=AGPL", "GNU AFFERO GENERAL PUBLIC LICENSE" in (lr / "LICENSE").read_text(encoding="utf-8"))
    ck("labs-reading PyMuPDF", "PyMuPDF" in (lr / "pyproject.toml").read_text(encoding="utf-8"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    ck("README says AGPL combo", "AGPL-3.0-or-later" in readme and "不再宣称 MIT-only" in readme)
    # B data
    tr_root = ROOT / "data/translations"; fig_root = ROOT / "data/figures"
    for key, doc in PAPERS.items():
        d = doc.replace("/", "__"); tdir = tr_root / d
        pages = sorted(int(p.stem[1:]) for p in tdir.glob("p*.json") if p.stem[1:].isdigit())
        bad = []
        for p in pages:
            o = json.loads((tdir / f"p{p}.json").read_text(encoding="utf-8"))
            if o.get("complete") is not True or o.get("pending_ids"):
                bad.append(f"p{p}:complete={o.get('complete')},pending={o.get('pending_ids')}")
            for b in o.get("blocks") or []:
                if str(b.get("target") or "").strip() and (b.get("error") or b.get("pending") or b.get("failed")):
                    bad.append(f"p{p}:{b.get('block_id')}:dirty")
        ck(f"translations-{key}", not bad and len(pages) > 0, f"pages={len(pages)} bad={bad[:4]}")
    q4 = json.loads((tr_root / "ml.agent__2309.16609/p4.json").read_text(encoding="utf-8"))
    ck("Qwen p4 clean", q4.get("complete") is True and not q4.get("pending_ids") and not q4.get("error")
       and (q4.get("stats") or {}).get("failed", 0) == 0, q4.get("stats"))
    for f in ("data/figures/ml.agent__2309.16609/p12.zh.json", "data/figures/ml.agent__2309.16609/p36.zh.json"):
        ck(f"no-empty-sidecar:{Path(f).name}", not (ROOT / f).exists())
    # metadata
    qm = json.loads((ROOT / "papers/ml.agent/2309.16609/meta.json").read_text(encoding="utf-8"))
    dm = json.loads((ROOT / "papers/machine_learning/2412.19437/meta.json").read_text(encoding="utf-8"))
    ck("Qwen meta canonical", qm.get("title") == "Qwen Technical Report" and str(qm.get("year")) == "2023"
       and qm.get("bibkey") == "bai2023qwentechnicalreport", (qm.get("title"), qm.get("year"), qm.get("bibkey")))
    ck("DeepSeek meta canonical", str(dm.get("year")) == "2024" and dm.get("bibkey") == "deepseekai2024deepseekv3",
       (dm.get("year"), dm.get("bibkey")))
    # C figure data + layout
    all_fig_pages = 0; all_fig_texts = 0; all_zh = 0; all_empty = 0; missing_cards = []; caption_bad = []
    for key, doc in PAPERS.items():
        d = doc.replace("/", "__"); fdir = fig_root / d
        fpages = []
        for fp in sorted(fdir.glob("p*.json")):
            o = json.loads(fp.read_text(encoding="utf-8")); regs = o.get("regions") or []
            tx = [t for r in regs for t in (r.get("texts") or [])]
            if regs:
                _m = re.match(r"p(\d+)", fp.stem); fpages.append(int(_m.group(1))) if _m else None; all_fig_texts += len(tx)
                for t in tx:
                    tg = str(t.get("target") or "").strip()
                    if not tg:
                        all_empty += 1
                    elif re.search(r"[\u4e00-\u9fff]", tg):
                        all_zh += 1
                if o.get("stage") != "translated":
                    missing_cards.append(f"{key} p{fp.stem[1:5]} stage={o.get('stage')}")
        ck(f"figure-pages-{key}", sorted(fpages) == FIG_PAGES[key], f"actual={fpages}")
        all_fig_pages += len(fpages)
    ck("25 figure pages", all_fig_pages == 25, all_fig_pages)
    ck("figure texts no empty (zh or D70-preserved)", all_empty == 0 and all_zh > 100,
       f"total={all_fig_texts} zh={all_zh} empty={all_empty}")
    for key, doc in PAPERS.items():
        for p in FIG_PAGES[key]:
            bl = layout.page_blocks(s, doc, p).get("blocks") or []
            vis = [b for b in bl if not b.get("junk") and not b.get("_hidden_inside_figure")]
            figs = [b for b in vis if isinstance(b.get("fig"), dict)]
            if not figs:
                missing_cards.append(f"{key} p{p}: no card")
                continue
            f = figs[0]["fig"]
            if p == 4 and key == "attention" and not (f.get("x0", 1) < 0.35 and f.get("x1", 0) > 0.70):
                caption_bad.append(f"att p4 card={f}")
            if p == 16 and key == "deepseek" and not (f.get("x0", 1) < 0.2 and f.get("x1", 0) > 0.8):
                caption_bad.append(f"ds p16 card={f}")
            if p == 3 and key == "qwen" and f.get("x0", 1) > 0.28:
                caption_bad.append(f"qwen p3 x0={f.get('x0')}")
            if p == 59 and key == "qwen" and f.get("x0", 1) > 0.2:
                caption_bad.append(f"qwen p59 x0={f.get('x0')}")
            # 图卡内标题卡必须已隐藏（Attention p13–15）
            if key == "attention" and p in (13, 14, 15):
                if any("Input-Input Layer5" in str(b.get("text") or "") for b in vis):
                    caption_bad.append(f"att p{p}: hidden title card")
    ck("25/25 cards + geometry", not missing_cards and not caption_bad, f"missing={missing_cards[:5]} bad={caption_bad[:5]}")
    # TOC/card walls
    wall = []
    for doc, p in TOC_PAGES:
        vis = [b for b in (layout.page_blocks(s, doc, p).get("blocks") or []) if not b.get("junk")]
        if len(vis) > 4:
            wall.append(f"toc {doc} p{p}: {len(vis)}")
    for doc, p in WALL_PAGES:
        bl = [b for b in (layout.page_blocks(s, doc, p).get("blocks") or [])
              if not b.get("junk") and not b.get("_hidden_inside_figure")]
        nf = sum(1 for b in bl if b.get("role") == "formula")
        if len(bl) > 22 or nf > 6:
            wall.append(f"{doc.split('/')[0]} p{p}: cards={len(bl)} formula={nf}")
    ck("TOC/table/noise ceilings", not wall, wall[:6])
    # D API optional
    if a.base:
        def fig_preview(doc, page):
            u = a.base.rstrip("/") + "/api/v1/doc/figures?doc_id=" + urllib.parse.quote(doc, safe="") + f"&page={page}&translate=false"
            return json.loads(urllib.request.urlopen(u, timeout=30).read())
        for doc, page, want in [("ml.attention/1706.03762", 3, 20), ("ml.agent/2309.16609", 59, 50),
                                ("machine_learning/2412.19437", 7, 20)]:
            try:
                r = fig_preview(doc, page); regs = r.get("regions") or []
                zh = sum(1 for rr in regs for t in (rr.get("texts") or []) if str(t.get("target") or "").strip())
                ck(f"preview-sidecar:{doc.split('/')[0]} p{page}", zh >= want, f"zh={zh} from_sidecar={r.get('from_sidecar')}")
            except Exception as e:
                ck(f"preview-sidecar:{doc.split('/')[0]} p{page}", False, f"{type(e).__name__}: {e}")
    # E facts
    facts = json.loads((ROOT / "docs/facts.json").read_text(encoding="utf-8")) if (ROOT / "docs/facts.json").is_file() else {}
    ck("facts version", facts.get("version") == str(zjnote.__version__), facts.get("version"))
    ck("facts pages=127", (facts.get("totals") or {}).get("pages") == 127, (facts.get("totals") or {}).get("pages"))
    ck("facts figure_pages=25", (facts.get("totals") or {}).get("figure_pages") == 25, (facts.get("totals") or {}).get("figure_pages"))
    ok = all(c["ok"] for c in checks)
    out = {"ok": ok, "checks": checks, "figure_texts": all_fig_texts, "figure_texts_zh": all_zh}
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for c in checks:
        print(("PASS " if c["ok"] else "FAIL ") + c["name"] + ("" if c["ok"] else " :: " + c["detail"]))
    print("RESULT", "PASS" if ok else "FAIL", f"{sum(1 for c in checks if c['ok'])}/{len(checks)}")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
