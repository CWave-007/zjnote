#!/usr/bin/env python3
"""正式发表信息扫描（v1.19.0，R18-④）——可控、可续跑、带明细报告。

比 `zjnote ingest published` 更适合"全库扫一遍看清楚"：
  · 先只用**首页文本层**（`page_layout` 行，零成本、毫秒级），不做 OCR；
  · `--ocr` 才给没有文本层的篇目渲染首页做本地 OCR；
  · `--llm` 才在"有发表线索但正则没成形"时调模型（带证据子串校验）；
  · 默认 dry-run，`--apply` 才写 meta.json + 索引；
  · 明细落 `data/qa/published_pass.tsv`（doc_id / 结果 / 刊名 / 证据），便于人工抽查。

用法：
  python3 scripts/published_pass.py                  # dry-run，只跑文本层
  python3 scripts/published_pass.py --ocr --apply    # 完整跑并落库
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import store               # noqa: E402
from zjnote.ingest import published as P    # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

TSV = ROOT / "data" / "qa" / "published_pass.tsv"


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("published_pass", write=apply_, allow_real=allow_real)
    use_ocr = "--ocr" in sys.argv
    use_llm = "--llm" in sys.argv
    limit = 0
    for a in sys.argv:
        if a.startswith("--limit="):
            limit = int(a.split("=", 1)[1])
    s = load_settings()
    conn = store.connect(s)
    stats = {"candidates": 0, "text": 0, "ocr": 0, "no_text": 0, "hit": 0,
             "written": 0, "llm": 0, "llm_hit": 0, "rejected_junk": 0}
    lines: list[str] = []
    llm = None
    try:
        rows = conn.execute("SELECT doc_id, venue, meta_json FROM documents").fetchall()
        cands = []
        for r in rows:
            v = str(r["venue"] or "").strip()
            if v and "arxiv" not in v.lower() and v.lower() not in ("", "biorxiv"):
                continue
            cands.append(r)
        if limit:
            cands = cands[:limit]
        stats["candidates"] = len(cands)
        for r in cands:
            did = r["doc_id"]
            meta = json.loads(r["meta_json"] or "{}")
            if str((meta.get("published") or {}).get("source")) == "manual":
                continue
            title = meta.get("title") or ""
            txt = P._page1_text(s, did, conn)
            src = "text"
            if len((txt or "").strip()) < 80:
                if not use_ocr:
                    stats["no_text"] += 1
                    continue
                txt = P._page1_ocr(s, did)
                src = "ocr"
                stats["ocr"] += 1
            else:
                stats["text"] += 1
            if not (txt or "").strip():
                stats["no_text"] += 1
                continue
            got = P.extract(txt, title)
            if got and not P.venue_ok(str(got.get("venue") or "")):
                stats["rejected_junk"] += 1
                got = None
            if not got and use_llm and re.search(
                    r"doi|©|\(c\)|publish|accept|proceedings|conference|journal", txt, re.I):
                if llm is None:
                    from zjnote.llm.client import LLM
                    llm = LLM(s).__enter__()
                stats["llm"] += 1
                got = P._llm_extract(s, llm, txt)
                if got:
                    stats["llm_hit"] += 1
                    src = src + "+llm"
            if not got:
                continue
            stats["hit"] += 1
            lines.append("\t".join([did, src, str(got.get("venue") or ""),
                                    str(got.get("year") or ""), str(got.get("doi") or ""),
                                    (got.get("evidence") or "").replace("\t", " ")[:120]]))
            if apply_:
                P._write_published(s, did, got, src)
                stats["written"] += 1
    finally:
        conn.close()
        if llm is not None:
            try:
                llm.__exit__(None, None, None)
            except Exception:
                pass
    if lines:
        TSV.parent.mkdir(parents=True, exist_ok=True)
        prev = TSV.read_text(encoding="utf-8") if TSV.exists() and apply_ else ""
        head = "" if prev else "doc_id\tsource\tvenue\tyear\tdoi\tevidence\n"
        TSV.write_text(prev + head + "\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"applied": apply_, **stats}, ensure_ascii=False))
    for ln in lines[:30]:
        print("  " + ln[:150])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
