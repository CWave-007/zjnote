#!/usr/bin/env python3
"""补写综述版本 manifest（v1.22.0，R21-①）。

背景：早期轮次的版本只写了 `.../vNNN-....md`，没有同名 `.json` manifest（实测 38 个）。
`survey_integrity.py` 已把这类标成"旧口径无清单（正文可读）"——正文能读，但
**门禁 W56 要求"可见版本 md + manifest 齐全"**，且 `delete_run`/`prune` 会成对处理两个文件。

做法（**不编造**）：manifest 的全部字段都来自 `survey_runs` 那一行本身
（run_id / slug / seq / mode / profile / model / prompt_version / spec_hash /
input_fingerprint / parent_run / info / metrics / problems / paper_keys / doc_ids / created_at），
即"把数据库里已有的事实写成文件"；数据库里没有的两项（`allowed` 白名单集合、`info` 细节）
显式写 `null` 并打 `"backfilled": true` + `"backfill_note"`，不假装是当时产出的原件。

> 第四十三轮（D32）起，构造函数搬到 `zjnote/survey/runs.build_manifest_from_row()`，
> 与 `zjnote survey repair-md` 共用；本脚本保留为**批量体检/补写**入口。

用法：
  python3 scripts/survey_backfill_manifest.py           # 只体检（dry-run）
  python3 scripts/survey_backfill_manifest.py --apply   # 真写文件
产物：data/qa/survey_manifest_backfill.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import files as F          # noqa: E402
from zjnote.core import store               # noqa: E402
from zjnote.survey import runs as _runs      # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _loads(s, default):
    try:
        return json.loads(s) if s else default
    except Exception:
        return default


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("survey_backfill_manifest", write=apply_, allow_real=allow_real)
    s = load_settings()
    conn = store.connect(s)
    written, todo, bad = 0, [], []
    try:
        rows = conn.execute(
            "SELECT run_id, slug, seq, mode, profile, model, prompt_version, spec_hash,"
            " input_fingerprint, parent_run, sections_json, metrics_json, problems_json,"
            " path, created_at, doc_ids_json, paper_keys_json, COALESCE(status,'ok') AS st"
            " FROM survey_runs ORDER BY slug, seq").fetchall()
        for r in rows:
            md = Path(str(r["path"] or ""))
            js = md.with_suffix(".json")
            if not md.is_file():
                continue                     # 正文都没有：那是 missing，交给 survey_integrity
            if js.is_file():
                continue
            man = _runs.build_manifest_from_row(r)
            todo.append({"run_id": r["run_id"], "path": str(js)})
            if apply_:
                try:
                    F.atomic_write_json(js, man)
                    written += 1
                except Exception as exc:      # noqa: BLE001
                    bad.append(f"{r['run_id']}: {type(exc).__name__}: {exc}")
    finally:
        conn.close()
    res = {"applied": apply_, "candidates": len(todo), "written": written, "errors": bad,
           "examples": todo[:5]}
    out = ROOT / "data" / "qa" / "survey_manifest_backfill.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "examples"}, ensure_ascii=False))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
