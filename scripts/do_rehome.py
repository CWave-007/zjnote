#!/usr/bin/env python3
"""真实库一次性迁移（v1.19.0，R18-⑤）：备份 → plan → apply → db → cache → bib → verify。

每步打印 JSON 并 flush；任何一步失败立刻停下并打印回滚指引（不自动回滚，避免二次破坏）。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.ingest import rehome as RH      # noqa: E402


def say(tag, obj):
    print(f"[{time.strftime('%H:%M:%S')}] {tag}: "
          + json.dumps(obj, ensure_ascii=False)[:700], flush=True)


def main() -> int:
    s = load_settings()
    dbp = Path(s.data_dir) / "index.sqlite"
    bk = ROOT / "archive" / "v1.19.0-backup"
    bk.mkdir(parents=True, exist_ok=True)
    target = bk / "index-before.sqlite"
    if not target.exists():
        t0 = time.time()
        src = sqlite3.connect(str(dbp))
        dst = sqlite3.connect(str(target))
        src.backup(dst)
        dst.close()
        src.close()
        say("backup", {"path": str(target), "mb": round(target.stat().st_size / 1e6, 1),
                       "secs": round(time.time() - t0, 1)})
    else:
        say("backup", {"path": str(target), "reused": True})

    plan = RH.plan(s)
    say("plan", {k: v for k, v in plan.items() if k not in ("topics", "duplicates")})
    if not plan.get("ok"):
        say("STOP", {"why": "plan 有未解决冲突", "detail": plan.get("unresolved_collisions")})
        return 2

    ap = RH.apply(s, batch=200)
    say("apply", ap)
    if not ap.get("ok"):
        say("STOP", {"why": "apply 有失败目录", "rollback": "zjnote ingest rehome rollback"})
        return 3

    dbr = RH.db(s)
    say("db", dbr)
    if not dbr.get("ok"):
        say("STOP", {"why": "DB 事务失败（已回滚 DB 事务）",
                     "recover": "cp archive/v1.19.0-backup/index-before.sqlite data/index.sqlite"
                                " && zjnote ingest rehome rollback"})
        return 4

    ca = RH.cache(s)
    say("cache", ca)
    bi = RH.bib(s)
    say("bib", bi)

    # 轻量自检（完整 V-M 见 qa tails / verify 脚本）
    conn = sqlite3.connect(str(dbp))
    conn.row_factory = sqlite3.Row
    docs = conn.execute("SELECT doc_id, domain, paper_id, pdf_path FROM documents").fetchall()
    bad_dir = [r["doc_id"] for r in docs
               if not (Path(s.papers_dir) / r["domain"] / r["paper_id"]).is_dir()]
    bad_pdf = [r["doc_id"] for r in docs
               if r["pdf_path"] and not Path(r["pdf_path"]).exists()]
    old_dom = [r["doc_id"] for r in docs
               if r["domain"] in ("dc-network", "model-perf", "optical-interconnect")]
    conn.close()
    say("selfcheck", {"docs": len(docs), "missing_dir": len(bad_dir), "missing_pdf": len(bad_pdf),
                      "old_domain_left": len(old_dom), "examples": bad_dir[:3]})
    ok = not bad_dir and not old_dom
    say("DONE", {"ok": ok})
    return 0 if ok else 5


if __name__ == "__main__":
    raise SystemExit(main())
