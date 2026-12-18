#!/usr/bin/env python3
"""迁移后清理尾巴（v1.19.0，R18-⑤）：归档旧综述的索引行 + 孤立缓存目录。

发现（verify_rehome 报出）：
  · `chunks` 里有 **45 个 `survey/<slug>`** 的 doc_id —— 那是旧综述 markdown 的索引行；
    旧切片已归档下线（R18-③），这些索引行属于"旧逻辑"的残留，应删除（正文文件保留）。
  · `data/translations` 里有 2 个目录不属于任何现存文献：`1`（脏目录）与
    `dc-network__2401.02669`（重复副本已去重）→ 移到 `data/duplicates/`，**不删**。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    if "--help" in sys.argv or "-h" in sys.argv:
        print((__doc__ or "").strip())
        print("\n用法: python3 scripts/cleanup_after_rehome.py [--apply] [--allow-real]   （默认 dry-run；--allow-real 才允许写真实库）")
        return 0
    # P1-9b：默认 dry-run（只打印影响面）；--apply 才落盘，写真实库还要 --allow-real
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    s = load_settings()
    conn = _guard.sqlite_rw(Path(s.data_dir) / "index.sqlite", script="cleanup_after_rehome",
                            write=apply_, allow_real=allow_real)
    conn.row_factory = sqlite3.Row
    ids = {r[0] for r in conn.execute("SELECT doc_id FROM documents")}
    live_slugs = {r[0] for r in conn.execute("SELECT slug FROM survey_slices")}
    orph = [r[0] for r in conn.execute(
        "SELECT DISTINCT doc_id FROM chunks WHERE doc_id NOT IN (SELECT doc_id FROM documents)")]
    killed = 0
    kept = []
    for did in orph:
        if did.startswith("survey/"):
            slug = did.split("/", 1)[1]
            if slug not in live_slugs:            # 归档旧综述 → 索引行删除（正文文件仍在）
                if apply_:
                    conn.execute("DELETE FROM chunks WHERE doc_id=?", (did,))
                killed += 1
            else:
                kept.append(did)
        else:
            kept.append(did)
    # FTS 触发器会同步；确认没有残留
    conn.commit()
    left = [r[0] for r in conn.execute(
        "SELECT DISTINCT doc_id FROM chunks WHERE doc_id NOT IN (SELECT doc_id FROM documents)")]
    # 孤立译文目录 → data/duplicates/
    dup_tr = Path(s.data_dir) / "duplicates" / "translations"
    moved = []
    for p in (Path(s.data_dir) / "translations").iterdir():
        if p.is_dir() and p.name.replace("__", "/") not in ids:
            if apply_:
                dup_tr.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dup_tr / p.name))
            moved.append(p.name)
    # 孤立图目录同样处理（只记录，不动：图目录里可能有裁图）
    fg_orphan = [p.name for p in (Path(s.data_dir) / "figures").iterdir()
                 if p.is_dir() and p.name.replace("__", "/") not in ids]
    out = {"applied": apply_, "survey_chunks_deleted": killed, "chunks_left_orphan": left[:5],
           "chunks_left_n": len(left), "translation_dirs_moved": moved,
           "figure_dirs_orphan": fg_orphan[:6], "figure_dirs_orphan_n": len(fg_orphan)}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if not apply_:
        print(f"[dry-run] 将删除 {killed} 个综述残留索引行、移动 {len(moved)} 个孤立译文目录；"
              f"加 --apply（写真实库还要 --allow-real）才落盘")
        return 0
    ok = not left
    print("CLEAN", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
