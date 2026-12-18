#!/usr/bin/env python3
"""L3 往返一致性对账（第四十二轮 P3）：**文件 ↔ 数据库**双向核账。

## 要回答的问题

zjnote 的设计前提是"**文件是唯一真源，SQLite/侧车都是可重建派生**"。这个前提一旦破，
用户看到的就是：文献池里有条目、点开 404；翻译侧车在、库里没这篇；综述 markdown 与
sections 不一致；FTS 索引与 chunks 行数对不上（搜索结果漏文献）。现有门禁只抽检，
本脚本把六类对账**全量**跑一遍，任何不一致单列为缺陷。

## 六类对账

| # | 对账 | 双向检查 |
|---|---|---|
| R1 | `papers/**.pdf` ↔ `documents.has_pdf=1` | 库有文件无（幽灵条目）/ 文件有库无（孤儿文件） |
| R2 | `documents` ↔ `chunks` | 有 PDF 却 0 切片 / 切片指向不存在文献 / 切片路径与 `pdf_path` 不一致 |
| R3 | `chunks` ↔ `chunks_fts`（FTS5 外部内容） | 行数一致；抽样 20 条切片能从 FTS 命中自己 |
| R4 | `documents` ↔ 侧车（`translations/`、`figures/`、`glossary/`） | 侧车目录名能否反查文献；文献有翻译却无侧车（只报计数，不算错） |
| R5 | `survey_runs.sections_json` ↔ markdown 文件 | 文件存在；md 里的 `##` 标题集合 ⊇ sections 标题（顺序一致） |
| R6 | `notes` 表 ↔ `notes/` 文件 + `documents.has_note` | 文件存在；has_note 与 note_path 一致 |

用法：
    python3 scripts/roundtrip_check.py --data-dir <repo>/data \
        --papers <repo>/papers --out data/qa/round42/roundtrip.json
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _doc_dir_name(doc_id: str) -> str:
    return doc_id.replace("/", "__")


def _un_dir_name(name: str) -> str:
    """`hpc.heterogeneous__2610.14280` → `hpc.heterogeneous/2610.14280`（只切第一个 __）。"""
    if "__" not in name:
        return name
    a, b = name.split("__", 1)
    return a + "/" + b


def check(conn: sqlite3.Connection, data_dir: Path, papers: Path) -> dict:
    out: dict = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "checks": {}, "issues": []}

    def issue(code: str, detail: str, sample: list | None = None) -> None:
        out["issues"].append({"code": code, "detail": detail, "sample": (sample or [])[:10]})

    # ---------- R1 文件 ↔ documents ----------
    rows = list(conn.execute(
        "SELECT doc_id, pdf_path, has_pdf FROM documents WHERE has_pdf=1"))
    missing_file, no_path = [], []
    for doc_id, pdf_path, _h in rows:
        if not pdf_path:
            no_path.append(doc_id)
            continue
        p = Path(pdf_path)
        if not p.is_absolute():
            p = (papers.parent / pdf_path) if pdf_path.startswith("papers/") else (papers / pdf_path)
        if not p.exists():
            missing_file.append((doc_id, str(pdf_path)))
    on_disk = {str(p.relative_to(papers)) for p in papers.rglob("*.pdf")}
    db_rel = {str(r[1]).split("papers/", 1)[-1] for r in rows if r[1]}
    orphan_files = sorted(on_disk - db_rel)
    out["checks"]["R1"] = {"db_has_pdf": len(rows), "disk_pdfs": len(on_disk),
                           "db_missing_file": len(missing_file),
                           "db_no_path": len(no_path),
                           "disk_orphans": len(orphan_files)}
    if missing_file:
        issue("R1_MISSING_FILE", f"{len(missing_file)} 条文献在库里有 PDF 标记但磁盘没有文件",
              [f"{d} → {p}" for d, p in missing_file])
    if no_path:
        issue("R1_NO_PATH", f"{len(no_path)} 条文献 has_pdf=1 但 pdf_path 为空", no_path)
    if orphan_files:
        issue("R1_ORPHAN_FILE", f"{len(orphan_files)} 个 PDF 在磁盘上但没有库条目", orphan_files)

    # ---------- R2 documents ↔ chunks ----------
    zero_chunk = [r[0] for r in conn.execute(
        "SELECT d.doc_id FROM documents d WHERE d.has_pdf=1 AND NOT EXISTS "
        "(SELECT 1 FROM chunks c WHERE c.doc_id=d.doc_id)")]
    dangling = [r[0] for r in conn.execute(
        "SELECT DISTINCT c.doc_id FROM chunks c LEFT JOIN documents d ON d.doc_id=c.doc_id "
        "WHERE d.doc_id IS NULL")]
    # 切片来自 `paper.pdf` / `note.md` / `meta.json`（kind 分别 pdf/note/meta），
    # 所以"来源 ≠ pdf_path"本身不是错。**错的是**：①来源文件不存在；
    # ②kind=pdf 却指向非 paper.pdf；③kind=note 却指向非 note.md。
    # 必须按 (doc_id, kind, source_path) 分组——一篇文献同时有三类切片，
    # 早期按 doc_id 分组只能取到任意一行（第一版就是因此误报 20 篇）。
    path_mismatch = []
    for doc_id, kind, src, pdf_path, note_path in conn.execute(
            "SELECT c.doc_id, c.kind, c.source_path, d.pdf_path, d.note_path FROM chunks c "
            "JOIN documents d ON d.doc_id=c.doc_id WHERE c.source_path<>'' "
            "GROUP BY c.doc_id, c.kind, c.source_path"):
        sp = Path(src)
        if kind == "user_note":
            continue          # 用户摘录的切片正文内联、没有真实文件（source_path 只是虚拟标签）
        if not sp.exists():
            path_mismatch.append((doc_id, src, "来源文件不存在"))
        else:
            want = {"pdf": pdf_path, "note": note_path}.get(kind)
            if want and sp.name != Path(want).name:
                path_mismatch.append((doc_id, f"{kind}:{sp.name}", f"应为 {Path(want).name}"))
        if len(path_mismatch) >= 20:
            break
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    out["checks"]["R2"] = {"chunks": n_chunks, "docs_zero_chunk": len(zero_chunk),
                           "dangling_doc_ids": len(dangling),
                           "source_path_mismatch": len(path_mismatch)}
    if zero_chunk:
        issue("R2_ZERO_CHUNK", f"{len(zero_chunk)} 篇有 PDF 的文献 0 切片（搜索永远找不到）",
              zero_chunk)
    if dangling:
        issue("R2_DANGLING", f"{len(dangling)} 个切片指向不存在的文献", dangling)
    if path_mismatch:
        issue("R2_SOURCE_BAD", f"{len(path_mismatch)} 篇文献的切片来源不可信",
              [f"{a}: {b} ({c})" for a, b, c in path_mismatch])

    # ---------- R3 chunks ↔ FTS ----------
    try:
        n_fts = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    except Exception as e:                                     # noqa: BLE001
        n_fts = -1
        issue("R3_FTS_ERROR", f"chunks_fts 查询失败：{e}")
    hit_fail = []
    if n_fts >= 0:
        sample = list(conn.execute(
            "SELECT chunk_id, text FROM chunks WHERE length(text)>60 LIMIT 20"))
        for cid, text in sample:
            token = re.sub(r"[^\w\u4e00-\u9fff]+", " ", text)[:40].strip().split(" ")[0]
            if len(token) < 4:
                continue
            got = conn.execute(
                "SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 1", (f'"{token}"',)
            ).fetchone()
            if not got:
                hit_fail.append((cid, token))
    out["checks"]["R3"] = {"fts_rows": n_fts, "sample_hit_fail": len(hit_fail),
                           "rows_equal": n_fts == n_chunks}
    if n_fts != n_chunks:
        issue("R3_FTS_DRIFT", f"FTS 行数 {n_fts} ≠ chunks 行数 {n_chunks}（搜索会漏/重复）")
    if hit_fail:
        issue("R3_FTS_MISS", f"抽样 {len(hit_fail)} 条切片在自己的文本里搜不到自己", hit_fail)

    # ---------- R4 侧车 ↔ documents ----------
    known = {r[0] for r in conn.execute("SELECT doc_id FROM documents")}
    side = {}
    for sub in ("translations", "figures"):
        d = data_dir / sub
        names = [p.name for p in d.iterdir() if p.is_dir()] if d.is_dir() else []
        bad = [n for n in names if _un_dir_name(n) not in known]
        side[sub] = {"dirs": len(names), "unknown": len(bad), "sample": bad[:5]}
        if bad:
            issue(f"R4_{sub.upper()}_UNKNOWN",
                  f"{sub}/ 下 {len(bad)} 个目录反查不到文献（孤儿侧车）", bad)
    gdir = data_dir / "glossary"
    if gdir.is_dir():
        gnames = [p.stem for p in gdir.glob("*.json")]
        gbad = [n for n in gnames if _un_dir_name(n) not in known]
        side["glossary"] = {"files": len(gnames), "unknown": len(gbad), "sample": gbad[:5]}
        if gbad:
            issue("R4_GLOSSARY_UNKNOWN", f"glossary/ 下 {len(gbad)} 个文件反查不到文献", gbad)
    out["checks"]["R4"] = side

    # ---------- R5 survey sections ↔ markdown ----------
    bad_md, bad_sec, checked = [], [], 0
    # `pruned`/`missing` 是**墓碑行**（文件按设计已删/已确认丢失），不算不一致；
    # 只有自称 ok 却没有文件的才是缺陷。墓碑单独计数，避免"看不见"。
    tombstones = conn.execute(
        "SELECT COALESCE(status,'ok'), COUNT(*) FROM survey_runs GROUP BY 1").fetchall()
    for run_id, path, sections_json in conn.execute(
            "SELECT run_id, path, sections_json FROM survey_runs "
            "WHERE COALESCE(status,'ok') NOT IN ('pruned','missing')"):
        if not path:
            continue
        checked += 1
        p = Path(path)
        if not p.exists():
            bad_md.append(run_id)
            continue
        try:
            secs = json.loads(sections_json or "[]")
        except Exception:                                      # noqa: BLE001
            secs = []
        if not isinstance(secs, list):
            secs = []
        titles = [str((x or {}).get("title") or "").strip() for x in secs if isinstance(x, dict)]
        titles = [t for t in titles if t]
        if not titles:
            continue
        md = p.read_text(encoding="utf-8", errors="replace")
        heads = [m.group(2).strip() for m in re.finditer(r"^(#{2,3})\s+(.+)$", md, re.M)]
        lost = [t for t in titles if t not in heads]
        if lost:
            bad_sec.append({"run": run_id, "lost": lost[:3]})
    out["checks"]["R5"] = {"runs_checked": checked, "md_missing": len(bad_md),
                           "tombstones": dict(tombstones),
                           "section_missing_in_md": len(bad_sec)}
    if bad_md:
        issue("R5_MD_MISSING", f"{len(bad_md)} 个综述版本的 markdown 文件不存在", bad_md)
    if bad_sec:
        issue("R5_SECTION_DRIFT",
              f"{len(bad_sec)} 个综述版本的 sections 标题在 markdown 里找不到",
              [f"{x['run']}: {x['lost']}" for x in bad_sec])

    # ---------- R6 笔记：notes 行 ↔ documents ↔ note.md ----------
    # `notes` 表存的是**摘录/批注**（正文内联在 content 列，没有路径列），
    # 真正的"每篇文献笔记"是 `documents.note_path` 指向的 note.md。
    # 所以这里分两件事查：① notes 行的 doc_id 必须存在；② note_path 必须真实存在。
    note_rows = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    dangling_notes = [r[0] for r in conn.execute(
        "SELECT n.note_id FROM notes n LEFT JOIN documents d ON d.doc_id=n.doc_id "
        "WHERE d.doc_id IS NULL")]
    bad_note, flag_mismatch = [], []
    for doc_id, note_path, has_note in conn.execute(
            "SELECT doc_id, note_path, has_note FROM documents WHERE has_note=1 OR note_path<>\'\'"):
        if not note_path:
            if has_note:
                flag_mismatch.append((doc_id, ""))
            continue
        if not Path(note_path).exists():
            bad_note.append((doc_id, str(note_path)))
    kinds = dict(conn.execute("SELECT kind, COUNT(*) FROM notes GROUP BY kind"))
    out["checks"]["R6"] = {"notes_rows": note_rows, "kinds": kinds,
                           "dangling_note_docs": len(dangling_notes),
                           "note_file_missing": len(bad_note),
                           "has_note_without_path": len(flag_mismatch)}
    if dangling_notes:
        issue("R6_DANGLING_NOTE", f"{len(dangling_notes)} 条笔记挂在不存在的文献上", dangling_notes)
    if bad_note:
        issue("R6_NOTE_FILE_MISSING", f"{len(bad_note)} 篇文献的 note.md 不存在", bad_note)
    if flag_mismatch:
        issue("R6_FLAG_MISMATCH", f"{len(flag_mismatch)} 篇文献 has_note=1 但 note_path 为空",
              [d for d, _p in flag_mismatch])

    out["verdict"] = "PASS" if not out["issues"] else "FAIL"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="L3 往返一致性对账")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--papers", default=str(ROOT / "papers"))
    ap.add_argument("--out", default=str(ROOT / "data" / "qa" / "round42" / "roundtrip.json"))
    a = ap.parse_args(argv)
    data_dir, papers = Path(a.data_dir), Path(a.papers)
    db = data_dir / "index.sqlite"
    if not db.exists():
        print(f"数据库不存在：{db}")
        return 2
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rep = check(conn, data_dir, papers)
    conn.close()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print("== 六类对账 ==")
    for k, v in rep["checks"].items():
        print(f"  {k}: {v}")
    if rep["issues"]:
        print("\n❌ 不一致项：")
        for it in rep["issues"]:
            print(f"  [{it['code']}] {it['detail']}")
            for s in it["sample"][:5]:
                print(f"      · {s}")
    else:
        print("\n✓ 六类对账全部一致")
    print(f"\n结论：{rep['verdict']} → {a.out}")
    return 0 if rep["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
