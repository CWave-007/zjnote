#!/usr/bin/env python3
"""R52：补齐缺 `ref.bib` 的文献（派生物修复，不动 PDF/元数据）。

背景：2026-12-10 有 2 篇经"修链路径"入库（index_document + 翻译，未走完整 import_pdf），
漏了入库即写 `ref.bib` 那一步，`bib/domains/*.bib` 导出会静默漏掉它们（`qa tasks` W81-d 抓到）。
本脚本用**同一个 BibTeX 渲染器**（`cite.render_one`）补齐；只写缺失文件，不覆盖用户手改条目。

用法：
    python3 scripts/r52_refbib_repair.py                 # dry-run（默认）
    python3 scripts/r52_refbib_repair.py --apply --allow-real
    python3 scripts/r52_refbib_repair.py --apply --allow-real --doc ml.agent/2612.13627
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true")
    ap.add_argument("--doc", default="")
    a = ap.parse_args()
    if a.apply and not a.allow_real:
        print("拒绝：--apply 需要同时给 --allow-real（真库写入保护）", file=sys.stderr)
        return 2
    from zjnote.config import load_settings
    from zjnote.core import cite, files as F
    from zjnote.core import store
    s = load_settings()
    conn = store.connect(s, readonly=True)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT doc_id, title FROM documents ORDER BY added DESC")]
    finally:
        conn.close()
    if a.doc:
        rows = [r for r in rows if r["doc_id"] == a.doc]
    todo = []
    for r in rows:
        did = r["doc_id"]
        d, pid = F.split_doc_id(did)
        p = F.paper_dir(s, d, pid) / "ref.bib"
        if p.is_file():
            continue
        todo.append((did, p))
    print(json.dumps({"scanned": len(rows), "missing": len(todo),
                      "docs": [t[0] for t in todo]}, ensure_ascii=False))
    if not a.apply:
        return 0
    audit = Path(s.data_dir) / "audit" / f"refbib-repair-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    ok = fail = 0
    for did, path in todo:
        try:
            cite._CACHE.pop(did, None)
            bib = cite.render_one(s, did, "bibtex")
            if not (bib and bib.lstrip().startswith("@")):
                raise ValueError("渲染结果不是 BibTeX 条目")
            F.atomic_write(path, bib + "\n")
            ok += 1
            rec = {"doc_id": did, "wrote": str(path), "bytes": len(bib)}
        except Exception as e:                                   # noqa: BLE001
            fail += 1
            rec = {"doc_id": did, "error": f"{type(e).__name__}: {e}"}
        with audit.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(json.dumps(rec, ensure_ascii=False))
    print(json.dumps({"applied": ok, "failed": fail, "audit": str(audit)}, ensure_ascii=False))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
