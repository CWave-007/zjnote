#!/usr/bin/env python3
"""v1.54.0 大纲数据迁移审计（只读默认；--apply 仅归档无效当前稿）。

背景：v1.53.11 旧库里可能残留：
  · 旧无效大纲（valid=0）——当前仍占 `survey_outlines` 当前行，但 UI/预检会阻止成文；
  · 无 scope 的旧大纲（v1.54 前）——按整切片处理；
  · 切片篇数变化后的旧大纲（过期）——由 `outline_stale` 语义在 GET/编译/UI 提示；
  · 历史快照（`notes/surveys/outlines/<slug>/*.json`）——永不删除，用于审计/回滚。
本脚本**只审计**当前行与快照；`--apply` 仅对"当前行无效"做归档：确认快照存在后删除当前行
（快照保留，不覆盖任何有效稿、不调用 LLM、不重写有效稿）；默认 dry-run。
用法：python3 scripts/v154_outline_audit.py [--home DIR] [--apply] [--out FILE]
"""
from __future__ import annotations
import argparse, json, sqlite3, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="", help="库根（含 data/index.sqlite）；默认仓库根")
    ap.add_argument("--apply", action="store_true", help="归档无效当前行（仅当快照存在；默认只审计；必须同时 --allow-real）")
    ap.add_argument("--allow-real", action="store_true", help="允许写真实库（--apply 必填；防误操作）")
    ap.add_argument("--out", default="", help="JSON 输出路径")
    a = ap.parse_args()
    if a.apply and not a.allow_real:
        print("拒绝 --apply：会改真实库当前大纲行；请同时加 --allow-real（默认只读审计）", file=sys.stderr)
        return 2
    home = Path(a.home).resolve() if a.home else ROOT
    db = home / "data" / "index.sqlite"
    if not db.is_file():
        print(f"no db: {db}", file=sys.stderr); return 2
    sys.path.insert(0, str(ROOT))
    from zjnote.survey.outline import sanitize_outline, validate_outline_detailed
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = list(conn.execute("SELECT slug, valid, papers, outline_json, path, created_at FROM survey_outlines"))
    conn.close()
    out = {"home": str(home), "mode": "apply" if a.apply else "dry-run", "rows": [], "summary": {}}
    for slug, valid, papers, oj, path, created in rows:
        try: outline = json.loads(oj or "{}")
        except Exception: outline = {}
        groups = outline.get("groups") or []
        keys = [k for g in groups for k in (g.get("keys") or [])]
        scope = outline.get("scope")
        allowed = set(scope.get("keys") or []) if isinstance(scope, dict) and scope.get("keys") else set(keys)
        san, repairs = sanitize_outline(outline, allowed)
        ok, probs = validate_outline_detailed(san, allowed)
        snap = home / "notes" / "surveys" / "outlines" / slug
        snaps = sorted(snap.glob("*.json")) if snap.is_dir() else []
        rec = {"slug": slug, "db_valid": bool(valid), "papers": papers,
               "groups": len(groups), "keys": len(keys), "scope": bool(scope),
               "revalidate_ok": bool(ok), "problems": [p.get("msg") if isinstance(p, dict) else str(p) for p in probs][:6],
               "repairs_needed": len(repairs), "snapshots": len(snaps),
               "current_path": path, "snapshot_exists": bool(path and Path(path).is_file()),
               "created_at": created}
        rec["class"] = ("invalid" if (not valid or not ok) else
                        "legacy_no_scope" if not scope else "valid")
        if rec["class"] == "invalid" and a.apply:
            if rec["snapshot_exists"]:
                c = sqlite3.connect(db); c.execute("DELETE FROM survey_outlines WHERE slug=?", (slug,)); c.commit(); c.close()
                rec["archived"] = True
            else:
                rec["archived"] = False; rec["skip_reason"] = "缺快照，拒绝归档（不丢审计行）"
        out["rows"].append(rec)
    from collections import Counter
    out["summary"] = dict(Counter(r["class"] for r in out["rows"]))
    out["summary"]["total"] = len(out["rows"])
    out["summary"]["invalid_archived"] = sum(1 for r in out["rows"] if r.get("archived"))
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True); Path(a.out).write_text(txt + "\n", encoding="utf-8")
    print(txt)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
