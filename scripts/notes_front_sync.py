#!/usr/bin/env python3
"""note.md 的 YAML front-matter 与 meta.json 对齐（v1.19.0 收口）。

为什么需要：笔记刷新（08:15–09:2x）与"正式发表升级"（08:20–08:30）并行跑，
先刷的笔记把旧的 `venue: arXiv` 写进了 front-matter，后升级的 62 篇就出现
"meta 已是会议、note 头部还写 arXiv"。只重写 YAML 头，**不动正文一个字**。

用法：python3 scripts/notes_front_sync.py [--apply]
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
from zjnote.ingest import notes_gen as G    # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

FIELDS = ("id", "title", "domain", "authors", "year", "venue", "bibkey", "doi", "tags")


def want_front(meta: dict, doc_id: str) -> dict:
    tags = meta.get("tags") or []
    if isinstance(tags, list):
        tags = ", ".join(str(t) for t in tags)
    authors = meta.get("authors") or []
    if isinstance(authors, list):
        authors = ", ".join(str(a) for a in authors[:6])
    return {
        "id": meta.get("id", doc_id.split("/")[-1]),
        "title": meta.get("title", ""),
        "domain": meta.get("domain", doc_id.split("/")[0]),
        "authors": authors,
        "year": meta.get("year", ""),
        "venue": meta.get("venue", ""),
        "bibkey": meta.get("bibkey", ""),
        "doi": meta.get("doi", ""),
        "tags": f"[{tags}]",
    }


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("notes_front_sync", write=apply_, allow_real=allow_real)
    s = load_settings()
    conn = store.connect(s)
    rows = conn.execute("SELECT doc_id, domain, paper_id, note_path FROM documents"
                       " WHERE note_path IS NOT NULL AND note_path!=''").fetchall()
    conn.close()
    changed = 0
    samples = []
    for r in rows:
        np_ = Path(r["note_path"])
        mp = Path(s.papers_dir) / r["domain"] / r["paper_id"] / "meta.json"
        if not np_.is_file() or not mp.exists():
            continue
        try:
            meta = json.loads(mp.read_text(encoding="utf-8", errors="replace") or "{}")
        except Exception:
            continue
        txt = np_.read_text(encoding="utf-8", errors="replace")
        if not txt.startswith("---"):
            continue
        parts = txt.split("---", 2)
        if len(parts) < 3:
            continue
        head, body = parts[1], parts[2]
        want = want_front(meta, r["doc_id"])
        new_lines = []
        seen = set()
        for line in head.splitlines():
            m = re.match(r"^(\w+):\s?(.*)$", line)
            if m and m.group(1) in want:
                k = m.group(1)
                seen.add(k)
                new_lines.append(f"{k}: {want[k]}")
            else:
                new_lines.append(line)
        for k in FIELDS:
            if k not in seen:
                new_lines.append(f"{k}: {want[k]}")
        new_head = "\n".join(new_lines)
        if new_head.strip() == head.strip():
            continue
        changed += 1
        if len(samples) < 5:
            samples.append({"doc": r["doc_id"], "venue": want["venue"][:40]})
        if apply_:
            np_.write_text("---" + new_head + "---" + body, encoding="utf-8")
    print(json.dumps({"applied": apply_, "notes": len(rows), "changed": changed,
                      "samples": samples}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
