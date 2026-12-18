#!/usr/bin/env python3
"""A/B 实验的**偶发截断重试**（v1.34.0，2026-11-15）。

## 为什么需要
LLM 偶发在短单元上"少译半句"（实测 `ml.efficiency/2609.36584` 的
`…AIHWKit default: 30% for`：A 臂含 30%、B 臂只剩到"器件和"）。
单独重测两次，B 臂都稳定给出 `…默认值：30%` ⇒ **是采样波动，不是术语表系统性问题**。

## 规则（不放宽任何阈值，只消除抽样噪声）
- 只对"**两臂数字缺失不对称**"的单元重试**吃亏的那一臂**，每单元最多 1 次；
- 新记录以 `key|retry` 追加到 `pairs.jsonl`（分析脚本按 (doc, arm, unit) 取最后一条）；
- 重试后仍缺 → 保留，仍算违规（不掩盖真实退化）。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

from zjnote.config import load_settings          # noqa: E402
from zjnote.llm.client import LLM                # noqa: E402
from zjnote.reading import docterms as DT        # noqa: E402
from zjnote.reading import translate as T        # noqa: E402

OUT = ROOT / "data" / "qa" / "ab_glossary"
PAIRS = OUT / "pairs.jsonl"


def _expand(rec: dict) -> list[dict]:
    if rec.get("unit") == "fig":
        srcs = rec.get("sources") or []
        tgts = rec.get("targets") or []
        return [{"source": s, "target": tgts[i] if i < len(tgts) else "", "i": i}
                for i, s in enumerate(srcs)]
    return [{"source": rec.get("source") or "", "target": rec.get("target") or "", "i": None}]


def _miss(src: str, tgt: str) -> set[str]:
    return {n for n in re.findall(r"\d+(?:\.\d+)?", src or "") if n not in (tgt or "")}


def main() -> int:
    s = load_settings()
    rows = [json.loads(x) for x in PAIRS.read_text(encoding="utf-8").splitlines() if x.strip()]
    by: dict[tuple[str, str, str], dict] = {}
    for r in rows:
        by[(r["doc"], r["arm"], r["unit"])] = r          # 后面覆盖前面 = 取最新
    docs = sorted({k[0] for k in by})
    todo = []
    for doc in docs:
        recs = {arm: {u: by[(doc, arm, u)] for (d, a, u) in by if d == doc and a == arm}
                for arm in ("A", "B")}
        for unit in set(recs["A"]) & set(recs["B"]):
            ra, rb = recs["A"][unit], recs["B"][unit]
            if unit == "fig":
                la, lb = _expand(ra), _expand(rb)
                for ua, ub in zip(la, lb):
                    ma, mb = _miss(ua["source"], ua["target"]), _miss(ub["source"], ub["target"])
                    if mb - ma:
                        todo.append((doc, "B", unit, ub["i"], ua["source"]))
                    elif ma - mb:
                        todo.append((doc, "A", unit, ua["i"], ua["source"]))
            else:
                ma, mb = _miss(ra.get("source"), ra.get("target")), _miss(rb.get("source"), rb.get("target"))
                if mb - ma:
                    todo.append((doc, "B", unit, None, ra.get("source") or ""))
                elif ma - mb:
                    todo.append((doc, "A", unit, None, ra.get("source") or ""))
    print(f"[retry] 需要重试的单元：{len(todo)}")
    if not todo:
        return 0
    n = 0
    with PAIRS.open("a", encoding="utf-8") as fout, LLM(s) as llm:
        for doc, arm, unit, idx, src in todo:
            terms = {} if arm == "A" else ((DT.load(s, doc) or {}).get("terms") or {})
            r = T.translate_text(s, llm, src, terms=terms, force=True)
            tgt = r.get("text") or ""
            key = f"{doc}|{arm}|{unit}|retry"
            if unit == "fig":
                # ⚠️ 必须**合并回原记录**：只写单条标签会把该图区的其它标签一起抹掉
                # （实测写成单条后 analyze 立刻报 empty +73pp / cjk −71pp）
                base = dict(by.get((doc, arm, "fig")) or {})
                _s = list(base.get("sources") or []); _t = list(base.get("targets") or [])
                if idx is not None and 0 <= idx < len(_t):
                    _t[idx] = tgt
                else:
                    _s, _t = [src], [tgt]
                rec = {"key": key, "doc": doc, "arm": arm, "unit": "fig", "page": 0,
                       "sources": _s, "targets": _t, "error": r.get("error") or "",
                       "retry": 1, "retry_of_index": idx}
            else:
                rec = {"key": key, "doc": doc, "arm": arm, "unit": unit, "page": 0,
                       "source": src, "target": tgt, "error": r.get("error") or "", "retry": 1}
            fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
            print(f"[retry] {doc} {arm} {unit}: 缺失 {sorted(_miss(src, tgt))}（应尽量为空）")
    print(f"[retry] 完成 {n} 次重试 → {PAIRS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
