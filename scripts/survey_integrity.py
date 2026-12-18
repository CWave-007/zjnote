#!/usr/bin/env python3
"""综述版本文件完整性体检与修复（v1.22.0，R21-②）。

背景（用户第 1 条）：`survey_runs` 里 281 行，实测 **md 缺失 18、manifest(json) 缺失 56**。
旧 `cleanup_runs()` 把旧版本文件删了却**不标状态** → 下拉列表照样列出，点开是空。

三类结局：
  · `ok`       —— md + manifest 都在；
  · `restored` —— 归档目录 `data/survey_archive/<slug>/` 里有副本 → 拷回并标 `status='restored'`；
  · `missing`  —— 找不到副本 → 标 `status='missing'`，**从所有列表隐藏**（`list_runs`/`list_slugs` 会过滤）。

用法：
  python3 scripts/survey_integrity.py                 # 只体检
  python3 scripts/survey_integrity.py --apply         # 修复（拷回归档 + 写状态）
  python3 scripts/survey_integrity.py --purge-missing # 删掉 missing 行（**不可恢复**，用户决策：删不留副本）
产物：data/qa/survey_integrity.json + notes/reports/survey_integrity.md
"""
from __future__ import annotations

import json
import shutil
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
    apply_ = "--apply" in sys.argv or "--purge-missing" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("survey_integrity", write=apply_, allow_real=allow_real)
    purge = "--purge-missing" in sys.argv
    s = load_settings()
    arch = Path(s.data_dir) / "survey_archive"
    conn = store.connect(s, readonly=not apply_)  # dry-run 只读打开
    rows = conn.execute("SELECT run_id, slug, path, status, mode, chosen, pinned"
                        " FROM survey_runs").fetchall()
    ok = restored = missing = no_manifest = 0
    detail = []
    try:
        for r in rows:
            md = Path(str(r["path"] or ""))
            js = md.with_suffix(".json")
            if md.is_file() and js.is_file():
                ok += 1
                continue
            # v1.22.0：**正文在 = 用户能读**。早期版本没有 `.json` 清单（老口径），
            # 这不是缺陷，单独计数，不进"缺失"。真正不可读的只有 **md 缺失**。
            if md.is_file() and not js.is_file():
                no_manifest += 1
                continue
            # 归档副本：data/survey_archive/<slug>/<同名文件>
            cand_md = arch / r["slug"] / md.name
            cand_js = arch / r["slug"] / js.name
            can_restore = md.is_file() or cand_md.is_file()
            if apply_ and can_restore:
                try:
                    md.parent.mkdir(parents=True, exist_ok=True)
                    if not md.is_file() and cand_md.is_file():
                        shutil.copy2(cand_md, md)
                    if not js.is_file() and cand_js.is_file():
                        shutil.copy2(cand_js, js)
                except Exception:
                    pass
            if md.is_file() and js.is_file():
                restored += 1
                if apply_:
                    conn.execute("UPDATE survey_runs SET status='restored' WHERE run_id=?",
                                 (r["run_id"],))
                detail.append({"run_id": r["run_id"], "state": "restored" if apply_ else "restorable",
                               "md": md.is_file(), "json": js.is_file()})
            else:
                missing += 1
                if apply_:
                    # 缺文件又不该出现在界面：标 missing 并把 chosen/pinned 清掉（保留行做审计）
                    conn.execute("UPDATE survey_runs SET status='missing', chosen=0"
                                 " WHERE run_id=? AND COALESCE(pinned,0)=0", (r["run_id"],))
                detail.append({"run_id": r["run_id"], "state": "missing",
                               "md": md.is_file(), "json": js.is_file()})
        if purge:
            # v1.22.0（R21-②）：确认不可恢复后**直接删行**（用户决策"清理掉就真删，不留副本"）。
            n = conn.execute("DELETE FROM survey_runs WHERE COALESCE(status,'')='missing'").rowcount
            res_purged = int(n or 0)
        if apply_:
            conn.commit()
    finally:
        conn.close()
    res = {"applied": apply_, "runs": len(rows), "ok": ok, "restored": restored,
           "no_manifest": no_manifest, "missing": missing,
           "purged": locals().get("res_purged", 0), "detail": detail[:40]}
    _qa = _guard.qa_dir()
    _qa.mkdir(parents=True, exist_ok=True)
    (_qa / "survey_integrity.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# 综述版本文件完整性（v1.22.0）", "",
             f"- 版本行 **{len(rows)}** · 完整 {ok} · 可恢复/已恢复 {restored}"
             f" · 旧口径无清单（正文可读）{no_manifest} · **真缺失 {missing}**", ""]
    for d in detail[:30]:
        lines.append(f"- `{d['run_id']}` → {d['state']}（md={d['md']} json={d['json']}）")
    _rep = _guard.notes_dir("reports")
    _rep.mkdir(parents=True, exist_ok=True)
    (_rep / "survey_integrity.md").write_text("\n".join(lines) + "\n",
                                                                   encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "detail"}, ensure_ascii=False))
    return 0 if (missing == 0 or apply_) else 1


if __name__ == "__main__":
    raise SystemExit(main())
