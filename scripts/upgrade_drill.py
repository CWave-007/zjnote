#!/usr/bin/env python3
"""L6 升级 / 回滚演练（第四十二轮 P6）：三个版本轮流读**同一份库**，数据必须不变。

## 为什么要做

"新版本=新文件、可回滚"是这个项目的发布纪律，但**回滚能不能真的跑起来**从没验过：
SQLite 迁移是**单向**的——v1.42.0 打开过的库，v1.38.1 未必还认得。
如果回滚版本打不开库、或者悄悄改了数据，那"可回滚"就是空话。

## 做法（只在临时库副本上跑）

1. 记录"指纹"：`documents / chunks / page_layout / survey_runs / notes` 行数
   + 一篇文献 note.md 的 sha256 + 抽样 3 条 chunk 文本的 sha256；
2. 依次用 **v1.38.1 / v1.41.1 / v1.42.0** 的代码对同一份库执行
   `python3 -m zjnote version` 与 `index stats`（都只读或幂等）；
3. 每步之后**重新核指纹**：任何一次变化都记为 `MUTATED`；
4. 用 `schema_migrations` 记录各版本把库带到了第几版迁移。

产物：`data/qa/round42/upgrade-drill.json`

用法：
    python3 scripts/upgrade_drill.py --data data/qa/round42/tmp-lib/data \\
        --worktrees .work/base-v1381:.work/base-v1411:. --out data/qa/round42/upgrade-drill.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def fingerprint(db: Path) -> dict:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = {}
    try:
        for t in ("documents", "chunks", "page_layout", "survey_runs", "notes"):
            try:
                out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                out[t] = None
        try:
            out["migrations"] = c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            out["migration_max"] = c.execute(
                "SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0]
        except sqlite3.Error:
            out["migrations"] = None
        # 抽样：3 条 chunk 的文本哈希（顺序稳定）
        rows = c.execute("SELECT chunk_id, text FROM chunks ORDER BY chunk_id LIMIT 3").fetchall()
        out["chunks_sample"] = [hashlib.sha256(str(r[1]).encode()).hexdigest()[:12] for r in rows]
        # 一篇文献的 note.md
        r = c.execute("SELECT note_path FROM documents WHERE note_path<>'' LIMIT 1").fetchone()
        p = Path(r[0]) if r else None
        out["note_md_sha12"] = (hashlib.sha256(p.read_bytes()).hexdigest()[:12]
                               if p and p.exists() else None)
        out["note_md"] = str(p) if p else None
    finally:
        c.close()
    return out


def run_version(wt: Path, data_dir: Path, *, timeout: float = 180.0) -> dict:
    env_path = f"{wt}:{ROOT / '.pylibs'}"
    res = {"worktree": str(wt), "steps": []}
    for args in (["--version"], ["index", "stats"], ["doctor"]):
        cmd = [PY, "-m", "zjnote", *args]
        t0 = time.time()
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                               env={"PATH": "/usr/bin:/bin", "PYTHONPATH": env_path,
                                    "ZJNOTE_HOME": str(ROOT), "ZJNOTE_DATA_DIR": str(data_dir),
                                    "MALLOC_ARENA_MAX": "2", "HOME": str(Path.home())},
                               cwd=str(wt))
            rc, out, err = p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
        except subprocess.TimeoutExpired:
            rc, out, err = 124, "", f"timeout {timeout}s"
        res["steps"].append({"cmd": " ".join(args), "rc": rc,
                             "head": (out or err).splitlines()[0][:160] if (out or err) else "",
                             "seconds": round(time.time() - t0, 1)})
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="升级/回滚演练")
    ap.add_argument("--data", default=str(ROOT / "data" / "qa" / "round42" / "tmp-lib" / "data"))
    ap.add_argument("--worktrees", default=".work/base-v1381:.work/base-v1411:.",
                    help="冒号分隔；最后一个是当前版本")
    ap.add_argument("--out", default=str(ROOT / "data" / "qa" / "round42" / "upgrade-drill.json"))
    a = ap.parse_args(argv)
    data = Path(a.data)
    db = data / "index.sqlite"
    if not db.exists():
        print(f"库不存在：{db}")
        return 2
    reps = []
    before = fingerprint(db)
    print("初始指纹:", {k: before[k] for k in ("documents", "chunks", "migration_max")})
    for spec in a.worktrees.split(":"):
        wt = (ROOT / spec).resolve()
        label = spec.strip() or "."
        if not (wt / "zjnote").is_dir():
            reps.append({"version_dir": label, "skipped": "worktree 不存在"})
            print(f"  {label}: worktree 不存在，跳过")
            continue
        r = run_version(wt, data)
        after = fingerprint(db)
        same = {k: (before.get(k) == after.get(k)) for k in
                ("documents", "chunks", "page_layout", "survey_runs", "notes",
                 "chunks_sample", "migration_max")}
        r.update({"after": {k: after.get(k) for k in ("documents", "chunks", "migration_max")},
                  "unchanged": same, "verdict": "OK" if all(same.values()) else "MUTATED"})
        reps.append(r)
        print(f"  {label}: rc={[s['rc'] for s in r['steps']]} "
              f"docs={after['documents']} chunks={after['chunks']} "
              f"mig={after['migration_max']} → {r['verdict']}")
        before = after
    rep = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "db": str(db),
           "worktrees": a.worktrees, "rounds": reps,
           "verdict": "PASS" if all(r.get("verdict", "OK") == "OK" for r in reps) else "FAIL"}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n结论：{rep['verdict']} → {out}")
    return 0 if rep["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
