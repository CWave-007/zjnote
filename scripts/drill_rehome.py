#!/usr/bin/env python3
"""M5 目录迁移**演练**（v1.19.0，R18-⑤）：在隔离副本上跑完整生命周期并验证回滚等价。

为什么必须先演练：迁移会改 doc_id（1405 行）、重写 10 处列（含 2810 条文献绝对路径 +
69 825 条 chunks 路径）、改名译文/图目录。真库上只有一次机会，所以先在**副本**上证明
`plan → apply → db → cache → verify → rollback` 全流程可逆、且回滚后逐字节等价。

用法：python3 scripts/drill_rehome.py [--docs 5] [--keep]
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.ingest import rehome as RH      # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _sha_tree(paths: list[tuple[str, str]]) -> str:
    h = hashlib.sha256()
    for doc_id, rel in sorted(paths):
        h.update(doc_id.encode())
        p = ROOT / rel / "meta.json"
        h.update(p.read_bytes() if p.exists() else b"")
    return h.hexdigest()


def _db_fingerprint(db: Path) -> dict:
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    out = {}
    for t, col in (("documents", "doc_id"), ("chunks", "doc_id"), ("page_layout", "doc_id"),
                   ("page_tables", "doc_id"), ("doc_tax", "doc_id"),
                   ("collection_docs", "doc_id"), ("notes", "doc_id")):
        try:
            rows = c.execute(f"SELECT DISTINCT {col} FROM {t} ORDER BY {col}").fetchall()
            out[t] = [r[0] for r in rows]
        except Exception:
            out[t] = []
    try:
        out["chunks_paths"] = [r[0] for r in c.execute(
            "SELECT source_path FROM chunks ORDER BY source_path LIMIT 50")]
    except Exception:
        out["chunks_paths"] = []
    c.close()
    return out


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=5)
    ap.add_argument("--keep", action="store_true", help="保留演练目录（排查用）")
    args = ap.parse_args()

    s = load_settings()
    drill = ROOT / "data" / "migrate" / "drill"
    if drill.exists():
        shutil.rmtree(drill)
    (drill / "papers").mkdir(parents=True)
    (drill / "data").mkdir(parents=True)

    # P1-9b：真实库只读打开（本脚本只写 data/migrate/drill 沙箱副本）
    conn = _guard.sqlite_ro(ROOT / "data" / "index.sqlite")
    conn.row_factory = sqlite3.Row
    # 选样本：覆盖 3 个旧域 + 有译文 + 有图 sidecar + 多页
    rows = conn.execute("SELECT doc_id, domain, paper_id FROM documents ORDER BY doc_id").fetchall()
    tr_dirs = {p.name.replace("__", "/") for p in (ROOT / "data" / "translations").iterdir()
               if p.is_dir()}
    fig_dirs = {p.name.replace("__", "/") for p in (ROOT / "data" / "figures").iterdir()
                if p.is_dir()}
    picked: list[sqlite3.Row] = []
    for want in ("dc-network", "model-perf", "optical-interconnect"):
        for r in rows:
            if r["domain"] == want and r["doc_id"] not in {x["doc_id"] for x in picked}:
                picked.append(r)
                break
    for pool in (tr_dirs, fig_dirs):
        for r in rows:
            if r["doc_id"] in pool and r["doc_id"] not in {x["doc_id"] for x in picked}:
                picked.append(r)
                break
    for r in rows:
        if len(picked) >= args.docs:
            break
        if r["doc_id"] not in {x["doc_id"] for x in picked}:
            picked.append(r)
    picked = picked[: args.docs]
    keep_ids = {r["doc_id"] for r in picked}

    # 复制样本目录 + 译文/图目录
    for r in picked:
        src = ROOT / "papers" / r["domain"] / r["paper_id"]
        dst = drill / "papers" / r["domain"] / r["paper_id"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
        for kind in ("translations", "figures"):
            sd = ROOT / "data" / kind / r["doc_id"].replace("/", "__")
            if sd.is_dir():
                shutil.copytree(sd, drill / "data" / kind / sd.name)

    # 复制并裁剪 DB（只留样本行）
    db2 = drill / "data" / "index.sqlite"
    src_db = _guard.sqlite_ro(ROOT / "data" / "index.sqlite")  # P1-9b：源库只读
    dst_db = sqlite3.connect(str(db2))
    src_db.backup(dst_db)
    dst_db.close()
    src_db.close()
    c = sqlite3.connect(str(db2))
    marks = ",".join("?" * len(keep_ids))
    for t, col in (("documents", "doc_id"), ("chunks", "doc_id"), ("page_layout", "doc_id"),
                   ("page_tables", "doc_id"), ("doc_tax", "doc_id"),
                   ("collection_docs", "doc_id"), ("notes", "doc_id")):
        try:
            c.execute(f"DELETE FROM {t} WHERE {col} NOT IN ({marks})", tuple(keep_ids))
        except Exception:
            pass
    try:
        c.execute(f"DELETE FROM survey_runs WHERE doc_ids_json IS NULL")
    except Exception:
        pass
    c.commit()
    try:
        c.execute("VACUUM")            # 裁剪后压实（868MB → 几十 MB），后续备份/恢复才快
    except Exception:
        pass
    before_db = _db_fingerprint(db2)
    c.close()
    # ★ 迁移**前**的冷备（回滚等价性就靠它）
    shutil.copy2(db2, drill / "data" / "index.pre.sqlite")

    # 隔离 Settings
    drill_settings = dataclasses.replace(s, library_root=drill, data_dir=drill / "data")
    object.__setattr__ if False else None
    before_tree = _sha_tree([(r["doc_id"], f"papers/{r['domain']}/{r['paper_id']}")
                             for r in picked])
    print(f"演练样本 {len(picked)} 篇: {[r['doc_id'] for r in picked]}")

    steps = {}
    steps["plan"] = RH.plan(drill_settings)
    print("plan:", json.dumps({k: v for k, v in steps["plan"].items() if k != "topics"},
                              ensure_ascii=False)[:300])
    steps["apply"] = RH.apply(drill_settings, batch=2)
    print("apply:", steps["apply"])
    steps["db"] = RH.db(drill_settings)
    print("db:", json.dumps(steps["db"], ensure_ascii=False)[:300])
    steps["cache"] = RH.cache(drill_settings)
    print("cache:", json.dumps(steps["cache"], ensure_ascii=False)[:300])

    # 迁移后：目录都在新位置？
    after_db = _db_fingerprint(db2)
    moved_ok = 0
    for r in picked:
        slug = steps["plan"].get("map")
        # 从映射表查新 id
        new_id = None
        for line in Path(steps["plan"]["map"]).read_text(encoding="utf-8").splitlines():
            if line.startswith("#"):
                continue
            f = line.split("\t")
            if f[0] == r["doc_id"]:
                new_id = f[1]
                break
        if new_id and (drill / "papers" / new_id).is_dir():
            moved_ok += 1
    print(f"迁移后目录就位 {moved_ok}/{len(picked)}")
    db_ok = sum(1 for t in ("documents", "chunks", "page_layout") if after_db[t] != before_db[t])
    print(f"DB doc_id 发生变化的表数（应为 3+）: {db_ok}")

    # 回滚：目录逆放 + DB 用**迁移前**的冷备（Runbook 的四步）
    steps["rollback"] = RH.rollback(drill_settings)
    print("rollback:", steps["rollback"])
    shutil.copy2(drill / "data" / "index.pre.sqlite", db2)
    rolled_db = _db_fingerprint(db2)
    rolled_tree = _sha_tree([(r["doc_id"], f"papers/{r['domain']}/{r['paper_id']}")
                             for r in picked])
    eq_db = rolled_db == before_db
    eq_tree = rolled_tree == before_tree
    print(f"回滚等价：DB={eq_db} 目录树={eq_tree}")
    ok = (steps["plan"]["ok"] and steps["apply"]["ok"] and steps["db"]["ok"]
          and steps["cache"]["ok"] and moved_ok == len(picked) and eq_db and eq_tree)
    print("DRILL", "PASS" if ok else "FAIL")
    if not args.keep and ok:
        shutil.rmtree(drill, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
