#!/usr/bin/env python3
"""段落/水印质量审计：统计"碎片开头""标题含正文""题注表格与正文同块"等缺陷。

用法：python3 scripts/audit_para.py [--docs a,b,c] [--pages 1-3] [--json out.json]
不带 --docs 时用默认 10 篇抽样（两篇锚点 + 8 篇 arXiv 语料）。
"""
from __future__ import annotations
import json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / ".pylibs"))
from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import layout                # noqa: E402

DEF = ["dc-network/2610.02240", "dc-network/2609.30914", "dc-network/2401.02669",
       "model-perf/1908.06649", "model-perf/2205.14135", "model-perf/2311.18677",
       "dc-network/2609.15889", "dc-network/2610.24328", "model-perf/2401.16492",
       "dc-network/2603.03736"]
FRAG = re.compile(r"^[\W_]{0,2}[a-zA-Z0-9\]]\s")     # 单字符(可带符号) 打头
HEAD_IN = re.compile(r"(?<![A-Za-z])(?:[IVX]{1,5}\.|[A-Z]\.|\d+\)|[a-z]\))\s+[A-Z][a-z]")


def audit(settings, doc: str, pages: int = 3) -> dict:
    frag = head_in = mixed_role = blocks = 0
    samples: list[str] = []
    total = int(layout.page_blocks(settings, doc, 1, with_cont=False).get("pages") or 0)
    for pg in range(1, min(pages, total) + 1):
        for b in layout.page_blocks(settings, doc, pg)["blocks"]:
            t = (b.get("text") or "").strip()
            if b["role"] not in ("body", "heading") or len(t) < 40:
                continue
            blocks += 1
            if FRAG.match(t[:4]) and not t[:1].isupper():
                frag += 1
                if len(samples) < 3:
                    samples.append(f"p{pg} {b['block_id']} FRAG {t[:50]!r}")
            if b["role"] == "heading" and HEAD_IN.search(t[12:]):
                head_in += 1
                if len(samples) < 6:
                    samples.append(f"p{pg} {b['block_id']} HEAD-IN {t[:60]!r}")
            if b["role"] == "heading" and re.search(r"[a-z]{3,}\s+[a-z]{3,}\s+[a-z]{3,}\.", t):
                mixed_role += 1
    return {"doc": doc, "blocks": blocks, "frag_start": frag,
            "heading_with_body": head_in, "heading_like_body": mixed_role,
            "samples": samples}


def main(argv):
    docs, pages, out = DEF, 3, None
    for i, a in enumerate(argv):
        if a == "--docs" and i + 1 < len(argv):
            docs = [x.strip() for x in argv[i + 1].split(",") if x.strip()]
        if a == "--pages" and i + 1 < len(argv):
            pages = int(argv[i + 1].split("-")[0])
        if a == "--json" and i + 1 < len(argv):
            out = argv[i + 1]
    s = load_settings()
    rows = [audit(s, d, pages) for d in docs]
    tot = {k: sum(r[k] for r in rows) for k in ("blocks", "frag_start", "heading_with_body")}
    print(f"{'文档':<24}{'块':>5}{'碎片开头':>9}{'标题含正文':>11}")
    for r in rows:
        print(f"{r['doc']:<24}{r['blocks']:>5}{r['frag_start']:>9}{r['heading_with_body']:>11}")
    print(f"{'合计':<24}{tot['blocks']:>5}{tot['frag_start']:>9}{tot['heading_with_body']:>11}")
    for r in rows:
        for smp in r["samples"][:2]:
            print(f"   {r['doc'][-12:]} {smp}")
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON:", out)


if __name__ == "__main__":
    main(sys.argv[1:])
