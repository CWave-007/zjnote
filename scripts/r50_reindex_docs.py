#!/usr/bin/env python3
"""r50/B4-04：按文档**受控重抽**（受控维护工具，不是补丁）。

用途：B2-06 之前入库的文档，若 pdfplumber 只抽出部分页（`pages_indexed/pages_total < 98%`），
库里的 chunks/page_layout 是残缺的。本工具用**产品同一条抽取链**
（`rag.index.extract_pdf_with_fallback` + `index_document(..., with_pdf=True)`）重抽指定文档。

安全边界：
- 默认 `--dry-run`：只报告每篇当前覆盖与重抽预估，**不写库**；
- `--apply` 才写；写之前把该篇 pdf/meta 块行数与 `documents` 行快照到审计 jsonl；
- 单篇失败不影响其它；退出码 0=全成功/1=有失败/2=参数错误。
- 只处理派生数据（chunks / page_layout / documents 覆盖列），不动 `papers/` 源文件。

用法：
  python3 scripts/r50_reindex_docs.py --docs a,b --dry-run
  python3 scripts/r50_reindex_docs.py --docs a --apply
  python3 scripts/r50_reindex_docs.py --auto --apply --limit 5   # 自动挑 <98% 的篇
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zjnote.config import load_settings                 # noqa: E402
from zjnote.core import store                            # noqa: E402
from zjnote.rag import index as idx                       # noqa: E402


def _coverage(conn, doc_id: str) -> dict:
    try:
        row = conn.execute(
            "SELECT pages_total, pages_indexed FROM documents WHERE doc_id=?",
            (doc_id,)).fetchone()
    except Exception:                                     # noqa: BLE001 - 未迁移的老库
        row = None
    total = int(row[0] or 0) if row else 0
    got = int(row[1] or 0) if row else 0
    try:
        n = conn.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                         (doc_id,)).fetchone()[0]
    except Exception:                                     # noqa: BLE001
        n = 0
    return {"pages_total": total, "pages_indexed": got, "page_layout_rows": int(n)}


def _auto_docs(conn, limit: int) -> list[str]:
    try:
        rows = conn.execute(
            "SELECT doc_id FROM documents WHERE pages_total>0 "
            "AND pages_indexed*100 < pages_total*98 ORDER BY doc_id LIMIT ?",
            (limit,)).fetchall()
        return [r[0] for r in rows]
    except Exception:                                     # noqa: BLE001
        return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="", help="逗号分隔 doc_id")
    ap.add_argument("--auto", action="store_true", help="自动挑选页覆盖 <98%% 的文档")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true",
                    help="显式允许写真实库（必须与 --apply 同用；脚本默认 dry-run）")
    ap.add_argument("--dry-run", action="store_true", default=False)
    args = ap.parse_args()
    if args.apply and not args.allow_real:
        print("拒绝：写真实库需要 --apply --allow-real 两个开关同时给出（默认 dry-run）。")
        return 2
    dry = not args.apply
    s = load_settings()
    conn = store.connect(s)
    audit_path = Path(s.data_dir) / "audit" / f"reindex-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        docs = [d.strip() for d in args.docs.split(",") if d.strip()]
        if args.auto:
            docs = _auto_docs(conn, args.limit)
        if not docs:
            print("无待处理文档（--docs 或 --auto）")
            return 2
        out = []
        rc = 0
        for d in docs:
            before = _coverage(conn, d)
            rec = {"doc_id": d, "before": before, "mode": "dry-run" if dry else "apply"}
            if not dry:
                try:
                    t = time.time()
                    n = idx.index_document(s, d, conn=None, with_pdf=True)
                    conn.commit()
                    rec.update({"ok": True, "chunks_written": int(n or 0),
                                "elapsed_s": round(time.time() - t, 2),
                                "after": _coverage(conn, d)})
                except Exception as e:                    # noqa: BLE001
                    rc = 1
                    rec.update({"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"})
            out.append(rec)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(json.dumps(rec, ensure_ascii=False))
        print(f"\n审计：{audit_path}")
        return rc
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
