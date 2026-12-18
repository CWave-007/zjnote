#!/usr/bin/env python3
"""v1.53.10 全库分类重落位回滚工具（默认 dry-run；谨慎执行）。

背景：`zjnote ingest classify --force` 只改 `doc_tax` + `papers/*/meta.json.tax`，
**不移动任何文件夹、不改 documents/chunks/collections/notes/survey_runs**。本工具用
重落位前的备份（`--backup`，含 `index.sqlite` + `doc_tax.json` + `survey_slices.json` +
`survey_outlines.json`）把这二者恢复；默认只做校验与影响清单，不写任何东西。

用法：
    python3 scripts/reclassify_rollback.py --backup .work/v153/backup/pre-reclass/<ts> --root .          # dry-run
    python3 scripts/reclassify_rollback.py --backup .work/v153/backup/pre-reclass/<ts> --root . --apply --yes

--apply 步骤（务必先停 zjnote 服务、并自行再备份当前 data/index.sqlite）：
  1) 复制 backup/index.sqlite → <root>/data/index.sqlite（删 -wal/-shm）；
  2) 以 backup/doc_tax.json 恢复每篇 papers/<domain>/<pid>/meta.json 的 `tax` 字段（其他字段不动）；
  3) 打印校验命令（不动文件夹）。
"""
from __future__ import annotations
import argparse, json, shutil, sqlite3, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup", required=True, help="pre-reclass 备份目录（含 index.sqlite + doc_tax.json）")
    ap.add_argument("--root", default=".", help="zjnote 库根（默认当前目录）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true", help="确认写入真实库（--apply 必带）")
    ap.add_argument("--yes", action="store_true", help="--apply 的确认开关")
    a = ap.parse_args(argv)
    b = Path(a.backup).resolve(); root = Path(a.root).resolve()
    db_backup = b / "index.sqlite"; tx_file = b / "doc_tax.json"
    if not db_backup.is_file() or not tx_file.is_file():
        print(f"✗ 备份不完整：缺 {db_backup} 或 {tx_file}"); return 2
    old_tax = {r["doc_id"]: r for r in json.loads(tx_file.read_text(encoding="utf-8"))}
    cur_db = root / "data" / "index.sqlite"
    cur_tax = {}
    if cur_db.is_file():
        conn = sqlite3.connect(f"file:{cur_db}?mode=ro", uri=True); conn.row_factory = sqlite3.Row
        cur_tax = {r["doc_id"]: dict(r) for r in conn.execute("SELECT * FROM doc_tax")}; conn.close()
    changed = [d for d in old_tax if d in cur_tax and any(old_tax[d].get(k) != cur_tax[d].get(k)
               for k in ("topic", "status", "discipline", "field", "confidence"))]
    meta_files = 0; missing = []
    for did in old_tax:
        try:
            dom, pid = did.split("/", 1)
        except ValueError:
            continue
        mp = root / "papers" / dom / pid / "meta.json"
        if not mp.is_file():
            missing.append(did); continue
        try:
            m = json.loads(mp.read_text(encoding="utf-8")) or {}
        except Exception:
            missing.append(did); continue
        if isinstance(m.get("tax"), dict):
            meta_files += 1
    print(json.dumps({"backup": str(b), "root": str(root), "backup_doc_tax": len(old_tax),
                      "current_doc_tax": len(cur_tax), "would_restore_docs": len(changed),
                      "meta_files_present": meta_files, "meta_missing": len(missing),
                      "backup_index_bytes": db_backup.stat().st_size,
                      "apply": bool(a.apply)}, ensure_ascii=False, indent=1))
    print("注：本重落位从未移动文件夹/改 documents；回滚只恢复 doc_tax + meta.json.tax（+ DB 备份）。")
    if not a.apply:
        print("（dry-run：未写任何文件；确认后加 --apply --yes；请先停服务并备份当前 DB）")
        return 0
    if not a.allow_real:
        print("✗ --apply 需要 --allow-real 确认（写入真实库）"); return 2
    if not a.yes:
        print("✗ --apply 需要 --yes 确认"); return 2
    # 1) 当前 DB 再留一份（防误操作）
    if cur_db.is_file():
        bak2 = cur_db.with_name(cur_db.name + ".pre-rollback")
        shutil.copy2(cur_db, bak2); print(f"当前 DB 已另存：{bak2}")
    shutil.copy2(db_backup, cur_db)
    for suf in ("-wal", "-shm"):
        p = Path(str(cur_db) + suf)
        if p.exists(): p.unlink()
    # 2) 恢复 meta.json.tax
    n = 0
    for did, row in old_tax.items():
        try:
            dom, pid = did.split("/", 1)
        except ValueError:
            continue
        mp = root / "papers" / dom / pid / "meta.json"
        if not mp.is_file():
            continue
        m = json.loads(mp.read_text(encoding="utf-8")) or {}
        try:
            topics = json.loads(row.get("topics_json") or "[]")
        except Exception:
            topics = []
        m["tax"] = {"discipline": row.get("discipline"), "field": row.get("field"),
                    "topic": row.get("topic"), "topics": topics, "status": row.get("status"),
                    "confidence": row.get("confidence"), "source": row.get("source") or "auto",
                    "reason": row.get("reason") or "", "updated": row.get("updated_at") or ""}
        tmp = mp.with_name(mp.name + ".tmp")
        tmp.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(mp); n += 1
    print(f"✓ 已恢复 index.sqlite（来自备份）与 {n} 篇 meta.json.tax；文件夹未移动。")
    print("校验：python3 -m zjnote ingest classify --dry-run  # 或启动服务确认综述/切片；原切片表随 DB 恢复")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
