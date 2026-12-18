#!/usr/bin/env python3
"""清理 `documents.venue` 里的历史脏值（v1.19.0，R18-④ W48 不变量）。

第 9 轮全库扫描发现 29 条 venue 是**不是刊名**的串：
  · 25 条 `arXiv preprint`（早期 ingest 的占位串）
  · 1 条 `IEEE`（只有出版社，没有刊名）
  · 3 条 `Authorized licensed use limited to: Zhejiang Lab. Downloaded on …`（IEEE 版权页）
处理：先用首页文本重跑一遍抽取（新版 `extract` 能认出 OFC/IEEE ICC 页眉）；仍无合法刊名的，
统一还原为 `arXiv`（预印本），并在 meta 里记 `published.status="unknown"`。

用法：
  python3 scripts/fix_venue_junk.py            # dry-run
  python3 scripts/fix_venue_junk.py --apply
"""
from __future__ import annotations

import json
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


PREPRINT = ("arxiv", "arxiv preprint", "biorxiv", "medrxiv", "ssrn", "research square")


def is_preprint(v: str) -> bool:
    """预印本占位串不是"脏刊名"，只是显示名，归一成 `arXiv` 即可（不写 unknown）。"""
    return v.strip().lower() in PREPRINT or v.strip().lower().startswith("arxiv")


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("fix_venue_junk", write=apply_, allow_real=allow_real)
    s = load_settings()
    conn = store.connect(s, readonly=not apply_)  # dry-run 只读打开
    fixed, reverted, preprints = [], [], []
    try:
        rows = conn.execute("SELECT doc_id, venue, meta_json FROM documents").fetchall()
        for r in rows:
            v = str(r["venue"] or "").strip()
            if not v:
                continue
            if is_preprint(v):
                # 预印本占位串归一成显示名 `arXiv`（"arXiv preprint" 只是早期 ingest 的写法）
                if v != "arXiv":
                    if apply_:
                        conn.execute("UPDATE documents SET venue='arXiv' WHERE doc_id=?",
                                     (r["doc_id"],))
                        meta = json.loads(r["meta_json"] or "{}")
                        if str((meta.get("venue") or "")) != "arXiv":
                            meta["venue"] = "arXiv"
                            pdir = (Path(s.papers_dir) / r["doc_id"].split("/")[0]
                                    / r["doc_id"].split("/")[1])
                            if (pdir / "meta.json").exists():
                                (pdir / "meta.json").write_text(
                                    json.dumps(meta, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
                    preprints.append((r["doc_id"], v))
                continue
            if P.venue_ok(v):
                continue
            meta = json.loads(r["meta_json"] or "{}")
            title = meta.get("title") or ""
            txt = P._page1_text(s, r["doc_id"], conn)
            got = P.extract(txt, title) if len((txt or "").strip()) >= 80 else None
            if got and P.venue_ok(str(got.get("venue") or "")):
                got["venue"] = P.normalize_venue(str(got["venue"]), title)
                if apply_:
                    P._write_published(s, r["doc_id"], got, "text+recheck")
                fixed.append((r["doc_id"], v[:40], got["venue"]))
                continue
            if apply_:
                meta["published"] = {**(meta.get("published") or {}), "status": "unknown",
                                     "reject_reason": f"venue 不合法且首页无证据: {v[:40]}"}
                meta["venue"] = meta.get("venue_preprint") or "arXiv"
                pdir = Path(s.papers_dir) / r["doc_id"].split("/")[0] / r["doc_id"].split("/")[1]
                if (pdir / "meta.json").exists():
                    (pdir / "meta.json").write_text(
                        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                conn.execute("UPDATE documents SET venue=?, meta_json=? WHERE doc_id=?",
                             (meta["venue"], json.dumps(meta, ensure_ascii=False), r["doc_id"]))
            reverted.append((r["doc_id"], v[:50]))
        if apply_:
            conn.commit()
    finally:
        conn.close()
    print(json.dumps({"applied": apply_, "fixed": len(fixed), "reverted": len(reverted),
                      "preprint_normalized": len(preprints),
                      "fixed_detail": fixed[:12], "reverted_detail": reverted[:8]},
                     ensure_ascii=False, indent=1)[:2200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
