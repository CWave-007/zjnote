#!/usr/bin/env python3
"""正式发表信息落库（v1.19.0，R18-④）：正则打底 + 脏刊名交给模型收敛。

为什么需要这一层：首页文本层里能抓到 **76** 条发表信息（旧口径只落了 12 条），但其中
约三分之一是"模板占位 / 标题粘连 / 排版断裂"的脏串，例如
  · `Proceedings of Make sure to enter the correct conference title …`（NeurIPS 模板占位）
  · `ICML 2022 [1]: https://proceedings.mlr.press/…`（引用脚注粘连）
  · `ISCA 2026. Analytical and Learning Performance Prediction Ding 1, Shiyou Qian`（标题粘连）
直接写进 `venue` 会污染引用，所以：
  1. 正则结果先过 `venue_ok`（长度/boilerplate/刊名词）；
  2. 脏刊名（含 URL、模板占位、冒号、>90 字、悬空虚词）→ 交给模型**只在原文证据内**收敛成
     规范刊名（`_llm_extract` 带证据子串校验，对不上原文直接丢弃）；
  3. 模型也给不出合法刊名 → **不写**（保持预印本，宁缺勿错）。

用法：
  python3 scripts/published_normalize.py                 # dry-run，打印将写入的条目
  python3 scripts/published_normalize.py --apply         # 落库（meta.json + 索引同步）
  python3 scripts/published_normalize.py --apply --ocr   # 连"首页无文本层"的 11 篇一起做
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import store               # noqa: E402
from zjnote.ingest import published as P    # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

TSV = ROOT / "data" / "qa" / "published_final.tsv"

DIRTY = re.compile(r"(https?://|make\s+sure\s+to\s+enter|\[1\]|:\s|\bvol\b|issn|doi:)", re.I)
# 结构性脏：模型也救不回来就直接丢弃（宁缺勿错）
STRUCT_BAD = re.compile(
    r"(https?://|make\s+sure\s+to\s+enter|\[1\]|"
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)"
    r"\s+\d{1,2}\s*[-–]\s*\d|"
    r"\b(?:university|institute\s+of\s+technology|department|email|@)\b)", re.I)
_MONTHS = r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"


def structurally_bad(v: str) -> bool:
    return bool(STRUCT_BAD.search(v)) or len(v.split()) > 12


def dirty(v: str) -> bool:
    return bool(DIRTY.search(v)) or len(v) > 90 or not P.venue_ok(v)


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("published_normalize", write=apply_, allow_real=allow_real)
    use_ocr = "--ocr" in sys.argv
    s = load_settings()
    conn = store.connect(s)
    stats = {"candidates": 0, "regex_hit": 0, "clean": 0, "dirty": 0, "llm_fixed": 0,
             "dropped": 0, "written": 0, "ocr": 0, "no_text": 0}
    lines: list[str] = []
    llm = None
    try:
        rows = conn.execute("SELECT doc_id, venue, meta_json FROM documents").fetchall()
        for r in rows:
            v_now = str(r["venue"] or "").strip()
            if v_now and "arxiv" not in v_now.lower():
                continue
            stats["candidates"] += 1
            meta = json.loads(r["meta_json"] or "{}")
            if str((meta.get("published") or {}).get("source")) == "manual":
                continue
            title = meta.get("title") or ""
            txt = P._page1_text(s, r["doc_id"], conn)
            if len((txt or "").strip()) < 80:
                if not use_ocr:
                    stats["no_text"] += 1
                    continue
                txt = P._page1_ocr(s, r["doc_id"])
                stats["ocr"] += 1
            if not (txt or "").strip():
                stats["no_text"] += 1
                continue
            got = P.extract(txt, title)
            if not got:
                continue
            stats["regex_hit"] += 1
            v = str(got.get("venue") or "")
            src = "text"
            if not dirty(v) and not structurally_bad(v):
                stats["clean"] += 1
            else:
                stats["dirty"] += 1
                if llm is None:
                    from zjnote.llm.client import LLM
                    llm = LLM(s).__enter__()
                fixed = P._llm_extract(s, llm, txt)
                if fixed and P.venue_ok(str(fixed.get("venue") or "")) and not dirty(
                        P.normalize_venue(str(fixed.get("venue") or ""), title)) and not (
                        structurally_bad(P.normalize_venue(str(fixed.get("venue") or ""), title))):
                    fixed["venue"] = P.normalize_venue(str(fixed["venue"]), title)
                    got = {**got, **{k: fixed[k] for k in ("venue", "year", "doi", "publisher")
                                     if fixed.get(k)}}
                    stats["llm_fixed"] += 1
                    src = "text+llm"
                elif (P.venue_ok(P.normalize_venue(v, title)) and len(v) <= 120
                      and not structurally_bad(P.normalize_venue(v, title))):
                    got["venue"] = P.normalize_venue(v, title)
                else:
                    stats["dropped"] += 1
                    lines.append("\t".join([r["doc_id"], "DROPPED", v[:110], "", "", "脏刊名且模型未收敛"]))
                    continue
            got["venue"] = P.normalize_venue(str(got["venue"]), title)
            lines.append("\t".join([r["doc_id"], src if apply_ else "PLAN",
                                    got["venue"], str(got.get("year") or ""),
                                    str(got.get("doi") or ""),
                                    (got.get("evidence") or "").replace("\t", " ")[:110]]))
            if apply_:
                P._write_published(s, r["doc_id"], got, src)
                stats["written"] += 1
    finally:
        conn.close()
        if llm is not None:
            try:
                llm.__exit__(None, None, None)
            except Exception:
                pass
    if lines:
        TSV.parent.mkdir(parents=True, exist_ok=True)
        TSV.write_text("doc_id\tsource\tvenue\tyear\tdoi\tevidence\n" + "\n".join(lines) + "\n",
                       encoding="utf-8")
    print(json.dumps({"applied": apply_, **stats}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
