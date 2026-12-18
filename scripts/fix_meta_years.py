#!/usr/bin/env python3
"""v1.51.0：修复 29 篇年份冲突（默认 dry-run；--apply 才写，逐篇备份）。"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import _guard  # noqa: E402
from zjnote.config import load_settings  # noqa: E402
from zjnote.core import files as F  # noqa: E402
from zjnote.ingest.year import normalize_year  # noqa: E402
from zjnote.ingest.enrich import page1_text  # noqa: E402


def _bibkey_new(key: str, old_year, new_year: int) -> str:
    if not key or new_year is None:
        return key
    # bibkey 里的年份可能本来就和 meta.year 不一致（实测 DeepSeek 2024 年论文
    # 的 key 却是 deepseekai2026...）；按任意 19xx/20xx 段替换成修正年。
    return re.sub(r"(?<!\d)(?:19|20)\d{2}(?!\d)", str(int(new_year)), str(key), count=1)


def _ref_fix(text: str, new_key: str, old_year, new_year: int) -> str:
    if not text:
        return text
    # 第一个条目 key + year 字段；只改这两个，其余手写字段保持
    text = re.sub(r"^@(\w+)\{([^,]+),", lambda m: f"@{m.group(1)}{{{new_key},", text, count=1, flags=re.M)
    if old_year is not None:
        text = re.sub(rf"(?m)^(\s*year\s*=\s*)\{{?{int(old_year)}\}}?,?", rf"\g<1>{{{new_year}}},", text, count=1)
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    _guard.add_apply(ap)
    _guard.add_allow_real(ap)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.apply and not a.allow_real:
        print("✗ 写真实库需要 --allow-real；先 --json 看 dry-run，确认后再加 --allow-real --apply", file=sys.stderr)
        return 2
    s = _guard.settings_for_script("fix_meta_years", write=a.apply,
                                   allow_real=a.allow_real,
                                   targets={"papers/meta.json", "ref.bib"})
    changes = []
    for mp in sorted(Path(s.papers_dir).rglob("meta.json")):
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        norm = normalize_year(meta)
        if norm.get("conflict") or norm.get("year") is None:
            try:
                _doc = f"{mp.parent.parent.name}/{mp.parent.name}"
                norm = normalize_year(meta, pdf_text=page1_text(s, _doc))
            except Exception:
                pass
        old = meta.get("year")
        new = norm.get("year")
        _old_n = int(old) if old is not None and str(old).isdigit() else None
        _invalid_ax = bool(norm.get("invalid_arxiv") and str(meta.get("arxiv") or "").strip())
        _clear_zero = (_old_n == 0 and new is None)
        bk_old = str(meta.get("bibkey") or "")
        _bm = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", bk_old)
        _bib_mismatch = bool(_bm and new is not None and int(_bm.group(1)) != int(new))
        if new in (None, 0, "0") and not _clear_zero:
            continue
        if (not _invalid_ax and not _clear_zero and not _bib_mismatch
                and _old_n == new and not norm.get("conflict")):
            continue
        if old is None and new is None:
            continue
        bk_new = _bibkey_new(bk_old, old, new) if new is not None else bk_old
        changes.append({"meta": str(mp), "doc": f"{mp.parent.parent.name}/{mp.parent.name}",
                        "old_year": old, "new_year": new, "old_bibkey": bk_old,
                        "new_bibkey": bk_new, "source": norm.get("source"),
                        "conflict": norm.get("conflict"),
                        "clear_invalid_arxiv": _invalid_ax,
                        "clear_zero_year": _clear_zero,
                        "bibkey_year_mismatch": _bib_mismatch})
        if not a.apply:
            continue
        # 备份：只备份被改文件，不覆盖已有备份
        bak = mp.with_name(mp.name + f".bak-v51-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(mp, bak)
        meta["year"] = new
        if _clear_zero:
            meta["year_source"] = "unknown"
        else:
            meta["year_source"] = norm.get("source") or "normalized"
        if _invalid_ax:
            meta["arxiv_invalid"] = str(meta.get("arxiv") or "")
            meta["arxiv"] = ""
        if norm.get("conflict"):
            meta["year_conflict"] = norm["conflict"]
        if bk_new:
            meta["bibkey"] = bk_new
        tmp = mp.with_name(mp.name + ".v51.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(mp)
        rb = mp.parent / "ref.bib"
        if rb.is_file() and bk_new:
            try:
                rb.write_text(_ref_fix(rb.read_text(encoding="utf-8"), bk_new, old, new),
                              encoding="utf-8")
            except Exception:
                pass
        # DB 同步
        try:
            d, pid = str(changes[-1]["doc"]).split("/", 1)
            conn = sqlite3.connect(str(s.db_path))
            conn.execute("UPDATE documents SET year=?, bibkey=?, meta_json=? WHERE doc_id=?",
                         (str(new) if new is not None else None, bk_new or None,
                          json.dumps(meta, ensure_ascii=False), f"{d}/{pid}"))
            conn.commit(); conn.close()
        except Exception as e:  # noqa: BLE001
            print(f"[warn] DB 同步失败 {mp}: {e}", file=sys.stderr)
    out = {"gate": "FIX-YEARS", "apply": bool(a.apply), "count": len(changes),
           "changes": changes}
    print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else
          f"year fixes: {len(changes)}" + ("" if not a.apply else " applied"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
