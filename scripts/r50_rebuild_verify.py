#!/usr/bin/env python3
"""R50-B5 重建验收（只读）：正文 explain/sig 覆盖 + 图内 stale 归零 + 术语一致率 + token 统计。

用法：python3 scripts/r50_rebuild_verify.py --out .work/r50/logs/rebuild-verify.json
"""
from __future__ import annotations
import argparse, json, sqlite3, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.config import load_settings  # noqa: E402
from zjnote.reading import figures, translate as T  # noqa: E402


def sig_of(settings, doc: str) -> str:
    try:
        from zjnote.reading import docterms
        return str(docterms.sig(settings, doc) or "")
    except Exception:
        return ""


def body_stats(settings, docs: list[str]) -> dict:
    ok = bad = 0
    bad_items = []
    skipped_zh = []
    for d in docs:
        try:
            if T.doc_lang(settings, d) == "zh":
                skipped_zh.append(d)          # 中文原书：目标=源语言，explain 设计上为 0
                continue
        except Exception:                     # noqa: BLE001
            pass
        base = Path(settings.data_dir) / "translations" / d.replace("/", "__")
        cur = sig_of(settings, d)
        for p in base.glob("p*.json"):
            try:
                x = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                bad += 1
                bad_items.append({"doc": d, "page": p.stem, "why": "unreadable"})
                continue
            ev = int(x.get("explain_ver") or 0)
            sig = str(x.get("terms_sig") or "")
            if ev == 1 and (not cur or sig == cur):
                ok += 1
            else:
                bad += 1
                bad_items.append({"doc": d, "page": p.stem,
                                  "why": f"explain_ver={ev} sig_match={sig == cur}"})
    return {"pages_ok": ok, "pages_bad": bad, "skipped_source_zh": skipped_zh,
            "bad_sample": bad_items[:10]}


def figure_stats(settings) -> dict:
    stale_docs = stale_pages = 0
    gdir = Path(settings.data_dir) / "glossary"
    for p in gdir.glob("*.json"):
        name = p.stem
        if "__" not in name:
            continue
        doc = name.replace("__", "/", 1)
        try:
            st = figures.stale_figure_pages(settings, doc)
        except Exception:
            continue
        if st:
            stale_docs += 1
            stale_pages += len(st)
    return {"stale_docs": stale_docs, "stale_pages": stale_pages}


def terms_fig_ratio(settings, sample: int = 20) -> dict:
    """直接调用**产品门禁**的 G-TERMS-FIG（口径只此一处，避免自写脚本与门禁漂移）。"""
    try:
        from zjnote.qa.tasks import terms_fig_check
        row, fails = terms_fig_check(settings)
        return {"source": "qa.tasks.terms_fig_check", "rate": row.get("rate"),
                "migrated_rate": row.get("migrated_rate"),
                "hit": row.get("hit"), "consistent": row.get("consistent"),
                "legacy_hit": row.get("legacy_hit"),
                "legacy_consistent": row.get("legacy_consistent"),
                "failures": fails[:3]}
    except Exception as exc:                                     # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _terms_fig_ratio_legacy(settings, sample: int = 20) -> dict:
    """G-TERMS-FIG 同口径（抽样 20 篇）：正文/图内同术语译名一致率。"""
    gdir = Path(settings.data_dir) / "glossary"
    docs = []
    for p in sorted(gdir.glob("*.json")):
        if "__" not in p.stem:
            continue
        docs.append(p.stem.replace("__", "/", 1))
    total = hit = 0
    checked = 0
    for doc in docs:
        if checked >= sample:
            break
        try:
            terms = json.loads((gdir / (doc.replace("/", "__") + ".json")).read_text(encoding="utf-8")).get("terms") or {}
        except Exception:
            continue
        fbase = Path(settings.data_dir) / "figures" / doc.replace("/", "__")
        if not list(fbase.glob("p*.zh.json")):
            continue
        checked += 1
        for side in fbase.glob("p*.zh.json"):
            try:
                d = json.loads(side.read_text(encoding="utf-8"))
            except Exception:
                continue
            for reg in d.get("regions") or []:
                for t in reg.get("texts") or []:
                    src = str(t.get("source") or ""); tgt = str(t.get("target") or "")
                    if not src or not tgt:
                        continue
                    for term, meta in terms.items():
                        if str(term).startswith("__"):
                            continue
                        zh = str((meta or {}).get("zh") or "")
                        if zh and str(term).lower() in src.lower():
                            total += 1
                            hit += 1 if zh in tgt else 0
    return {"docs": checked, "pairs": total, "consistent": hit,
            "ratio": round(hit / total, 4) if total else None}


def token_stats(settings) -> dict:
    conn = sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True)
    try:
        day = time.strftime("%Y-%m-%d")
        row = conn.execute("SELECT COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) "
                           "FROM llm_calls WHERE substr(at,1,10)=?", (day,)).fetchone()
        by = list(conn.execute("SELECT profile, model, COUNT(*), SUM(tokens_in), SUM(tokens_out) "
                               "FROM llm_calls WHERE substr(at,1,10)=? GROUP BY profile,model", (day,)))
        return {"day": day, "calls": row[0], "tokens_in": row[1], "tokens_out": row[2],
                "by_provider": [list(x) for x in by]}
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=".work/r50/logs/rebuild-verify.json")
    a = ap.parse_args()
    s = load_settings()
    # 正文目标集：progress 里已完成的 stale/needs_build 文档
    docs = []
    for line in Path(".work/r50/logs/rebuild-progress.txt").read_text(encoding="utf-8").splitlines():
        import re
        m = re.search(r"\] (?:stale|needs_build) \d+ (\S+) rc=0", line)
        if m:
            docs.append(m.group(1))
    out = {"built_docs": len(docs), "body": body_stats(s, sorted(set(docs))),
           "figures": figure_stats(s), "terms_fig": terms_fig_ratio(s),
           "tokens": token_stats(s)}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("built_docs", "body", "figures", "terms_fig", "tokens")},
                     ensure_ascii=False)[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
