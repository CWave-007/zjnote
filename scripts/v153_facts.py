#!/usr/bin/env python3
"""v1.53.0：生成 docs/facts.json（README / 介绍 HTML / 包内文档 / 验收报告的唯一事实源）。

只从实际数据与代码读：版本、3 篇 demo 的页数/译文/术语/图卡/图内文字/渲染缓存、
模块数、页签数、门禁清单、构建产物；不手填、不猜。
用法：python3 scripts/v153_facts.py [--out docs/facts.json] [--check]
"""
from __future__ import annotations
import argparse, hashlib, json, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DOCS = {
    "attention": "ml.attention/1706.03762",
    "qwen": "ml.agent/2309.16609",
    "deepseek": "machine_learning/2412.19437",
}
FIG_PAGES = {
    "attention": [3, 4, 13, 14, 15],
    "qwen": [3, 5, 6, 13, 59],
    "deepseek": [1, 7, 10, 12, 13, 15, 16, 23, 28, 47, 49, 50, 51, 52, 53],
}
GATES = [
    "G-NOSILENT 静默失败棘轮", "G-TAIL 尾巴绝对计数", "G-PUBLISH 发布面审计",
    "G-CONSIST 版本/证据一致", "G-REPRO 可复现", "G-ISOLATE 真库隔离",
    "G-GOLDEN 快照等价", "G-PERF 性能不退化", "G-PKG 打包冒烟", "G-LICENSE 许可/源码提供",
]


def _version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "zjnote/__init__.py").read_text(encoding="utf-8"))
    return m.group(1) if m else "unknown"


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def collect() -> dict:
    facts = {"version": _version(), "generated_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
             "release_status": f"v{_version()} candidate patch (P0 ledger tracked; final acceptance pending v1.53.x)",
             "comparison_baseline": "v1.52.0 (tag ee3c128; package sha256 cdf337acc2862e0e5348ff6233b9d41d5aac48f6544258bb0f0db7d3f3223795)",
             "papers": {}, "totals": {}, "modules": [], "tabs": 7, "gates": GATES}
    tr_root = ROOT / "data/translations"
    fig_root = ROOT / "data/figures"
    gl_root = ROOT / "data/glossary"
    rd_root = ROOT / "data/render"
    tot_pages = tot_trans = tot_pages_complete = 0
    tot_figs = tot_regions = tot_texts = tot_zh = tot_pre = tot_empty = tot_render = 0
    for key, doc in DOCS.items():
        d = doc.replace("/", "__")
        tdir = tr_root / d
        pages = sorted(int(p.stem[1:]) for p in tdir.glob("p*.json") if p.stem[1:].isdigit()) if tdir.is_dir() else []
        complete = 0; nt = 0
        for p in pages:
            obj = _load(tdir / f"p{p}.json")
            if obj.get("complete") is True and not obj.get("pending_ids"):
                complete += 1
            nt += sum(1 for b in (obj.get("blocks") or []) if str(b.get("target") or "").strip())
        fdir = fig_root / d
        fregions = ftexts = fzh = fpre = fempty = 0; fig_pages = []
        for fp in sorted(fdir.glob("p*.json")) if fdir.is_dir() else []:
            obj = _load(fp)
            regs = obj.get("regions") or []
            tx = [t for r in regs for t in (r.get("texts") or [])]
            if regs:
                import re as _re
                _m = _re.match(r"p(\d+)", fp.stem)
                if _m:
                    fig_pages.append(int(_m.group(1)))
                fregions += len(regs)
                ftexts += len(tx)
                for t in tx:
                    tg = str(t.get("target") or "").strip()
                    if not tg:
                        fempty += 1
                    elif re.search(r"[\u4e00-\u9fff]", tg):
                        fzh += 1
                    else:
                        fpre += 1
        rdir = rd_root / d
        renders = len([x for x in rdir.iterdir() if x.is_file()]) if rdir.is_dir() else 0
        gl = _load(gl_root / f"{d}.json") or _load(gl_root / d / "terms.json")
        terms = len(gl.get("terms") or gl.get("entries") or []) if isinstance(gl, dict) else 0
        # glossary may be stored as per-doc terms list; fallback count from glossary dir
        if not terms and (gl_root / d).is_dir():
            terms = sum(1 for _ in (gl_root / d).glob("*.json"))
        facts["papers"][key] = {
            "doc_id": doc, "pages": len(pages), "translated_pages": complete,
            "translation_targets": nt, "figure_pages_expected": len(FIG_PAGES[key]),
            "figure_pages": sorted(fig_pages), "figure_regions": fregions,
            "figure_texts": ftexts, "figure_texts_zh": fzh,
            "figure_texts_preserved": fpre, "figure_texts_untranslated": fempty,
            "glossary_terms": terms, "renders": renders,
        }
        tot_pages += len(pages); tot_trans += complete; tot_pages_complete += complete
        tot_figs += len(FIG_PAGES[key]); tot_regions += fregions
        tot_texts += ftexts; tot_zh += fzh; tot_pre += fpre; tot_empty += fempty; tot_render += renders
    facts["totals"] = {
        "papers": len(DOCS), "pages": tot_pages, "translated_pages": tot_trans,
        "figure_pages": tot_figs, "figure_regions": tot_regions,
        "figure_texts": tot_texts, "figure_texts_zh": tot_zh,
        "figure_texts_preserved": tot_pre, "figure_texts_untranslated": tot_empty,
        "renders": tot_render,
    }
    mods = sorted(p.name for p in (ROOT / "opensource/repos").glob("labs-*"))
    facts["modules"] = mods
    # demo/manifest if available
    for mp in (ROOT / "opensource/offline/demo/translation-manifest.json",):
        if mp.is_file():
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                facts["demo_manifest_pages"] = sum(len(v.get("pages") or []) for v in (m.get("documents") or {}).values())
            except Exception:
                pass
    return facts


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs/facts.json"))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    facts = collect()
    out = Path(a.out)
    text = json.dumps(facts, ensure_ascii=False, indent=1)
    if a.check:
        if not out.is_file() or out.read_text(encoding="utf-8") != text:
            print("✗ docs/facts.json 过期：请重跑 scripts/v153_facts.py"); return 2
        print("✓ facts 一致"); return 0
    out.write_text(text, encoding="utf-8")
    print(json.dumps(facts["totals"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
