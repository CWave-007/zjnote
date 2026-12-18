#!/usr/bin/env python3
"""terms_backfill.py —— 给"有译文但没有本文术语"的页补术语并重译（第四十四轮 v1.44.2）。

## 背景

第四十四轮 B1 修好了"全文翻译前必须先建本文术语"，但**存量**没动：
实测全库有 **26 篇 / 232 页**是"先翻完了、术语表从来没建过"（B1 之前的产物）。
用户决策：只补这些页，不做全库重译。

## 做法（可断点、可预算）

1. `docterms.build_terms()`：每篇建一次术语表（失败重试 1 次）；
2. 对该篇**缺 `terms_sig` 的译文页**按页 `translate_and_save(force=True)` 重译（术语进 prompt）；
3. 逐篇记录：建词条数、重译页数、tokens 前后差值、失败原因；
4. `--limit-docs / --limit-pages` 支持小批量验证；结果落 `data/qa/round44/terms-backfill.json`。

用法：
  python3 scripts/terms_backfill.py --limit-docs 2 --limit-pages 6
  python3 scripts/terms_backfill.py                # 全量（26 篇 / 232 页）
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

OUT = ROOT / "data" / "qa" / "round44" / "terms-backfill.json"


def _docs_without_terms() -> list[tuple[str, str, int]]:
    """返回 [(doc_id, sidecar_dir_key, 页数)]：有译文、无 glossary 的文档。"""
    tr = {os.path.basename(p) for p in glob.glob(str(ROOT / "data" / "translations" / "*"))
          if os.path.isdir(p)}
    gl = {os.path.basename(p).replace(".json", "")
          for p in glob.glob(str(ROOT / "data" / "glossary" / "*.json"))}
    out = []
    for key in sorted(tr - gl):
        pages = sorted(glob.glob(str(ROOT / "data" / "translations" / key / "p*.json")))
        if not pages:
            continue
        doc_id = key.replace("__", "/", 1)
        out.append((doc_id, key, len(pages)))
    return out


def _tokens(conn: sqlite3.Connection) -> int:
    try:
        r = conn.execute("SELECT COALESCE(SUM(tokens_in+tokens_out),0) FROM llm_calls").fetchone()
        return int(r[0] or 0)
    except sqlite3.OperationalError:
        return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="补本文术语并重译缺术语的页")
    ap.add_argument("--limit-docs", type=int, default=0)
    ap.add_argument("--limit-pages", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="忽略 terms 是否已建，强制重建术语")
    _guard.add_allow_real(ap)
    _guard.add_apply(ap)
    a = ap.parse_args(argv)

    # P1-9b：默认 dry-run（只数出待补页）；--apply 才重译落盘，写真实库还要 --allow-real
    _guard.gate_write("terms_backfill", write=a.apply, allow_real=a.allow_real)

    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.llm.client import LLM
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr

    s = load_settings()
    docs = _docs_without_terms()
    if a.limit_docs:
        docs = docs[: a.limit_docs]
    if not a.apply:
        _pages = sum(n for _d, _k, n in docs)
        print(f"[dry-run] 待补术语并重译 {len(docs)} 篇 / {_pages} 页"
              f"（--limit-docs {a.limit_docs} · --limit-pages {a.limit_pages}）→ 不落盘；"
              f"加 --apply 才重译（写真实库还要 --allow-real）")
        return 0
    conn = store.connect(s)
    t0 = _tokens(conn)
    rep = {"docs": [], "pages_done": 0, "tokens_used": 0, "at": None, "errors": []}
    try:
        with LLM(s) as llm:
            for doc_id, key, n_pages in docs:
                row = {"doc_id": doc_id, "pages_total": n_pages, "terms": 0, "pages": [],
                       "ok": True}
                # ① 建术语
                try:
                    if a.force or not dt.load(s, doc_id):
                        r = dt.build_terms(s, llm, doc_id)
                        row["terms"] = len((r or {}).get("terms") or {}) or int((r or {}).get("count") or 0)
                except Exception as e:                       # noqa: BLE001
                    row["ok"] = False
                    row["error"] = f"terms: {type(e).__name__}: {str(e)[:120]}"
                    rep["docs"].append(row)
                    rep["errors"].append(row["error"])
                    continue
                # ② 重译缺 terms_sig 的页
                pages = sorted(glob.glob(str(ROOT / "data" / "translations" / key / "p*.json")))
                for p in pages:
                    if a.limit_pages and rep["pages_done"] >= a.limit_pages:
                        break
                    try:
                        d = json.loads(Path(p).read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    if d.get("terms_sig") and not a.force:
                        continue
                    page = int(d.get("page") or 1)
                    try:
                        res = tr.translate_and_save(s, llm, doc_id, page, force=True)
                        row["pages"].append({"page": page,
                                             "blocks": len((res or {}).get("blocks") or [])})
                        rep["pages_done"] += 1
                    except Exception as e:                   # noqa: BLE001
                        row["pages"].append({"page": page, "error": f"{type(e).__name__}: {str(e)[:80]}"})
                rep["docs"].append(row)
    finally:
        rep["tokens_used"] = _tokens(conn) - t0
        conn.close()
    import time
    rep["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    OUT = _guard.qa_dir("round44", "terms-backfill.json")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"docs={len(rep['docs'])} pages_done={rep['pages_done']} tokens={rep['tokens_used']}")
    for d in rep["docs"][:6]:
        print(f"  {d['doc_id'][:36]:36s} terms={d['terms']:3d} pages={len(d['pages'])} ok={d['ok']}")
    print("→", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
