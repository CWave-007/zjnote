#!/usr/bin/env python3
"""记录笔记"必须逐字保留的小节"基线（v1.19.0，R18-⑤ D4 / W49）。

为什么需要基线：笔记刷新会把 1389 篇 note.md 全部重写，只有基线快照（刷新前
的 sha256）才能证明"用户手改的小节没被动过"。基线一旦生成就**不再覆盖**
（`--force` 才重写，只在该轮刷新启动前使用一次）。

用法：
  python3 scripts/notes_keep_baseline.py            # 生成（已存在则拒绝）
  python3 scripts/notes_keep_baseline.py --force    # 重写基线
  python3 scripts/notes_keep_baseline.py --check    # 只核对，不写文件
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.core import store                   # noqa: E402
from zjnote.ingest import notes_gen as G        # noqa: E402

OUT = ROOT / "data" / "qa" / "notes_keep_baseline.json"
SAMPLE = 30


def doc_notes(settings) -> dict[str, Path]:
    conn = store.connect(settings)
    try:
        rows = conn.execute(
            "SELECT doc_id, note_path FROM documents WHERE note_path IS NOT NULL").fetchall()
    finally:
        conn.close()
    out = {}
    for did, np_ in rows:
        p = Path(np_)
        if p.is_file():
            out[did] = p
    return out


def snapshot(files: dict[str, Path]) -> dict:
    docs: dict[str, dict] = {}
    for did, p in sorted(files.items()):
        txt = p.read_text(encoding="utf-8", errors="replace")
        keep = G.keep_blocks(txt)
        secs = G.split_sections(G._body_of(txt))
        docs[did] = {
            "keep": {t: hashlib.sha256(b.encode("utf-8")).hexdigest() for t, b in keep},
            "gen": {t: len(b) for t, b in secs if G.is_generated(t)},
            "chars": len(txt),
            "mtime": int(p.stat().st_mtime),
        }
    keys = sorted(docs)
    step = max(1, len(keys) // SAMPLE)
    sample = keys[::step][:SAMPLE]
    return {"version": "1.19.0", "taken_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "docs": docs, "sample": sample}


def main() -> int:
    force = "--force" in sys.argv
    check_only = "--check" in sys.argv
    settings = load_settings()
    files = doc_notes(settings)
    if not files:
        print("找不到 note.md（note_path 为空？）")
        return 2
    if OUT.exists() and not force:
        base = json.loads(OUT.read_text(encoding="utf-8"))
        print(f"基线已存在（{base['taken_at']}，{len(base['docs'])} 篇），拒绝覆盖；--force 可重写")
        if not check_only:
            return 0
    snap = snapshot(files)
    if OUT.exists() and not force:
        base = json.loads(OUT.read_text(encoding="utf-8"))
        bad = [d for d in base["sample"]
               if base["docs"].get(d, {}).get("keep") != snap["docs"].get(d, {}).get("keep")]
        print(json.dumps({"sample": len(base["sample"]), "changed_keep": len(bad),
                          "changed_docs": bad[:5]}, ensure_ascii=False))
        return 0 if not bad else 1
    if check_only:
        print(json.dumps({"docs": len(snap["docs"]), "sample": len(snap["sample"])},
                         ensure_ascii=False))
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(snap, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    n_keep = sum(len(v["keep"]) for v in snap["docs"].values())
    print(json.dumps({"written": str(OUT), "docs": len(snap["docs"]),
                      "keep_sections": n_keep, "sample": len(snap["sample"]),
                      "sample_ids": snap["sample"][:5]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
