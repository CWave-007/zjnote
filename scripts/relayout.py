#!/usr/bin/env python3
"""对指定文献重做版面抽取（不重跑全库）。

用法：python3 scripts/relayout.py <doc_id> [doc_id2 ...] [--all-lv8] [--workers 2]

只重抽 `page_layout` + 该页 chunks，并用当前 LAYOUT_VERSION 落库；
--all-lv8 表示"所有 lv 低于当前版本的库内文献"（用于基线升级）。
"""
from __future__ import annotations
import sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings                    # noqa: E402
from zjnote.core import store                              # noqa: E402
from zjnote.rag import index as rag                        # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402



def relayout(settings, doc_id: str) -> dict:
    conn = store.connect(settings)
    try:
        r = conn.execute("SELECT pdf_path FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
        if not r or not r["pdf_path"]:
            return {"doc": doc_id, "pages": 0, "error": "no pdf"}
        res = rag.extract_pdf(str(r["pdf_path"]))
        if not res.get("pages"):
            return {"doc": doc_id, "pages": 0, "error": "extract failed: " + "; ".join(res.get("warnings") or [])[:160]}
        conn.execute("DELETE FROM page_layout WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM chunks WHERE doc_id=? AND kind='pdf'", (doc_id,))
        for pdata in res["pages"]:
            rag._write_page(conn, doc_id, pdata)
            for c in rag.chunk_lines(pdata["lines"]):
                c.update({"kind": "pdf", "source_type": "pdf", "page": pdata["page"]})
                rag._insert_chunk(conn, doc_id, str(r["pdf_path"]), c)
        conn.commit()
        return {"doc": doc_id, "pages": len(res["pages"])}
    finally:
        conn.close()


def main(argv):
    # P1-9b：默认 dry-run（只列出待重抽篇目）；--apply 才重抽落库，写真实库还要 --allow-real
    apply_ = "--apply" in argv
    allow_real = "--allow-real" in argv
    _guard.gate_write("relayout", write=apply_, allow_real=allow_real)
    settings = load_settings()
    docs = [a for a in argv if not a.startswith("--")]
    if "--all-lv8" in argv:
        conn = store.connect(settings, readonly=not apply_)  # dry-run 只读打开
        docs = [r[0] for r in conn.execute(
            "SELECT DISTINCT doc_id FROM page_layout WHERE lv < ? ORDER BY doc_id",
            (rag.LAYOUT_VERSION,)).fetchall()]
        conn.close()
    if not docs:
        print("没有需要重抽的文献"); return 1
    print(f"重抽 {len(docs)} 篇（LAYOUT_VERSION={rag.LAYOUT_VERSION}）")
    if not apply_:
        print(f"[dry-run] 将重抽 {len(docs)} 篇的版面（LAYOUT_VERSION={rag.LAYOUT_VERSION}）→ 不落盘；"
              f"加 --apply 才写库（写真实库还要 --allow-real）")
        return 0
    bad = 0
    t0 = time.time()
    for i, d in enumerate(docs, 1):
        r = relayout(settings, d)
        bad += 1 if r.get("error") else 0
        print(f"  [{i}/{len(docs)}] {d}: pages={r['pages']} {r.get('error') or ''}", flush=True)
    print(f"完成 {len(docs)} 篇，失败 {bad}，耗时 {time.time()-t0:.1f}s")
    return 0 if not bad else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
