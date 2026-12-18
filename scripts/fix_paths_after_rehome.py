#!/usr/bin/env python3
"""迁移后路径列全量校对与修复（v1.19.0，R18-⑤）。

背景（第 9 轮实测）：`migrate rehome` 更新了 `doc_id/domain/paper_id/pdf_path/note_path/
chunks.source_path`，但**漏了两列**：
  · `native_ref` —— 全库 1389 行仍指旧目录 `<repo>/papers/<旧 domain>/<pid>`；
  · `pdf_path` —— 35 行是空串（文件其实都在，只是没写回）。
两列都不参与 `qa ui/browser` 的断言，只有"逐行对照磁盘"才会露出来。本脚本按磁盘真相重写。

用法：
  python3 scripts/fix_paths_after_rehome.py            # 只报告（dry-run）
  python3 scripts/fix_paths_after_rehome.py --apply    # 写库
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
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    apply = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("fix_paths_after_rehome", write=apply, allow_real=allow_real)
    s = load_settings()
    papers = Path(s.papers_dir)
    conn = store.connect(s, readonly=not apply)  # dry-run 只读打开
    stats = {"docs": 0, "native_ref_fix": 0, "pdf_fix": 0, "note_fix": 0,
             "no_dir": 0, "no_pdf": 0, "samples": []}
    try:
        rows = conn.execute("SELECT doc_id, domain, paper_id, native_ref, pdf_path, note_path,"
                            " has_pdf, has_note FROM documents").fetchall()
        for r in rows:
            stats["docs"] += 1
            pdir = papers / r["domain"] / r["paper_id"]
            if not pdir.is_dir():
                stats["no_dir"] += 1
                continue
            want_ref = str(pdir)
            pdf = pdir / "paper.pdf"
            note = pdir / "note.md"
            want_pdf = str(pdf) if pdf.is_file() else ""
            want_note = str(note) if note.is_file() else ""
            if not want_pdf and r["has_pdf"]:
                stats["no_pdf"] += 1
            sets, args = [], []
            if (r["native_ref"] or "") != want_ref:
                sets.append("native_ref=?"); args.append(want_ref); stats["native_ref_fix"] += 1
            if (r["pdf_path"] or "") != want_pdf:
                sets.append("pdf_path=?"); args.append(want_pdf); stats["pdf_fix"] += 1
            if want_note and (r["note_path"] or "") != want_note:
                sets.append("note_path=?"); args.append(want_note); stats["note_fix"] += 1
            if not sets:
                continue
            if len(stats["samples"]) < 5:
                stats["samples"].append({"doc_id": r["doc_id"], "sets": [x.split("=")[0] for x in sets],
                                         "pdf_path": want_pdf})
            if apply:
                conn.execute(f"UPDATE documents SET {', '.join(sets)} WHERE doc_id=?",
                             (*args, r["doc_id"]))
        if apply:
            conn.commit()
    finally:
        conn.close()
    print(json.dumps({"applied": apply, **stats}, ensure_ascii=False, indent=1)[:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
