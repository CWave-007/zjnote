#!/usr/bin/env python3
"""classify_domain.py —— 关键词规则分域（零成本、可解释）。

规则真源：docs/2026-10-19-分类关键词.md（markdown 表格：domain | 权重 | 模式）。
输入 title/abstract/category → (domain, score, matched_rules)。
最高分为 0 → (None, 0, [])，由调用方决定兜底域。

用法：
  python3 classify_domain.py --title "..." --abstract "..." --category cs.NI
"""
from __future__ import annotations

import argparse
import re
from functools import lru_cache
from pathlib import Path

import common

KEYWORDS_PATH = Path(__file__).resolve().parent.parent / "docs" / "2026-10-19-分类关键词.md"

# arXiv category 兜底映射（规则全 miss 时）
CATEGORY_MAP = {
    ("cs.LG", "cs.CL", "cs.AI", "cs.CV", "stat.ML"): "model-perf",
    ("cs.NI", "cs.DC", "cs.PF", "cs.AR"): "dc-network",
    ("physics.optics", "eess.SP", "cond-mat.mes-hall"): "optical-interconnect",
}


@lru_cache(maxsize=1)
def _rules() -> list[tuple[str, int, re.Pattern, str]]:
    rows = []
    if not KEYWORDS_PATH.exists():
        return rows
    for line in KEYWORDS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("|") or "domain" in line or set(line) <= set("|-: "):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 3:
            continue
        dom, w, pat = cells[0], cells[1], cells[2]
        try:
            rows.append((dom, int(w), re.compile(pat, re.I), pat))
        except (ValueError, re.error):
            continue
    return rows


def classify(title: str = "", abstract: str = "", category: str = "") -> tuple[str | None, int, list[str]]:
    text = f"{title}\n{abstract}"
    scores: dict[str, int] = {}
    matched: list[str] = []
    for dom, w, rx, pat in _rules():
        if rx.search(text):
            scores[dom] = scores.get(dom, 0) + w
            matched.append(f"{dom}:{w}:{pat}")
    if scores:
        best = max(sorted(scores), key=scores.get)
        if scores[best] > 0:
            return best, scores[best], matched
    # 规则全 miss → arXiv category 兜底
    for group, dom in CATEGORY_MAP.items():
        if category in group:
            return dom, 0, [f"category:{category}"]
    return None, 0, []


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--title", default="")
    p.add_argument("--abstract", default="")
    p.add_argument("--category", default="")
    args = p.parse_args(argv)
    dom, score, matched = classify(args.title, args.abstract, args.category)
    print(dom or "[待分类]", score)
    for m in matched:
        print("  ", m)
    return 0 if dom else 1


if __name__ == "__main__":
    raise SystemExit(main())
