#!/usr/bin/env python3
r"""把《领域经典锚点清单》Markdown 编译成机器可读的 JSON（v1.27.0，S5 兜底数据）。

为什么要这一步：每日推荐的经典检索走 OpenAlex；**断网/被限流时不能瞎凑数**，也不能什么都不给。
清单里的 40 条锚点都是**已人工核验过**的（arXiv ID ↔ 标题 ↔ 一作 ↔ 日期），
所以它天然适合当"离线兜底种子库"——但 `classics.py` 不该去正则解析 Markdown。

用法：python3 scripts/anchor_list_build.py [--src notes/plans/2026-11-08-领域经典锚点清单.md]
产出：data/recommend/classics/anchors.json
      {"built_at": "...", "topics": {"ml.moe": [{"arxiv_id","title","authors","why","cites_hint","year"}...]}, ...}

解析规则（与清单书写格式一一对应）：
  · `## N. \`topic\` / \`topic2\`（说明）` → 该节后续表格的 topic 键（`/` 分隔的每个都挂一份）；
  · 表格行 `| 标题 | 一作 + 年 | arXiv:ID | 为何算经典 | 约 3.7k（OpenAlex…） |`；
  · arXiv 号取 `arXiv:xxxx.xxxxx`（也接受裸 ID）；非 arXiv 条目（`—`/空）跳过并计数。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SEC_RE = re.compile(r"^##\s*\d+\.\s*(.+)$")
TOPIC_RE = re.compile(r"`([a-z0-9_.\-]+(?:/[a-z0-9_.\-]+)?)`")
AX_RE = re.compile(r"(\d{4}\.\d{4,5})")
CITE_RE = re.compile(r"约?\s*([\d.]+)\s*([kK万])")


def parse_md(text: str) -> dict:
    topics: dict[str, list[dict]] = {}
    cur: list[str] = []
    for line in text.splitlines():
        m = SEC_RE.match(line.strip())
        if m:
            head = m.group(1)
            cur = []
            for chunk in re.split(r"[/、]", head):
                for t in TOPIC_RE.findall(chunk):
                    cur.append(t)
            # `ml.efficiency` / `ml.serving` 这类用 "/" 分隔的写法已在上面拆开
            continue
        if line.startswith("## ") and not SEC_RE.match(line.strip()):
            cur = []
            continue
        if not cur or not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        title, who, axcell, why = cells[0], cells[1], cells[2], cells[3]
        if title in ("标题",) or set(title) <= {"-", " ", ":"}:
            continue
        # ⚠️ **只认真正写在 `arXiv:` 后面（或整格就是裸 ID）的编号**。
        # 旧写法用的 `AX_RE.search(cell)` 会从 DOI 里切出假 arXiv 号——实测
        # `DOI:10.1145/3315508.3329973` 被切出 "5508.33299"、`DOI:10.1145/2785956.2787508`
        # 被切出 "5956.27875"（一造就是 4 条不存在的论文，直接违反零捏造）。
        ax = ""
        doi = ""
        cell = axcell.strip()
        m2 = re.search(r"arXiv:\s*(\d{4}\.\d{4,5})", cell)
        if m2:
            ax = m2.group(1)
        elif re.fullmatch(r"\d{4}\.\d{4,5}", cell):
            ax = cell
        elif cell.upper().startswith("DOI:"):
            dm = re.search(r"(10\.\d{4,9}/[^\s（）()]+)", cell)
            if dm:
                doi = dm.group(1).rstrip(".,;")
        else:
            continue                      # 既不是 arXiv 也不是 DOI → 不猜
        if ax:
            yy, mm = int(ax[:2]), int(ax[2:4])   # arXiv ID = YYMM.NNNNN
            if not (1 <= mm <= 12 and 7 <= yy <= 26):
                continue                  # 形态不合法 → 丢弃（不猜）
        if not ax and not doi:
            continue
        year = None
        ym = re.search(r"(19|20)\d{2}", who)
        if ym:
            year = int(ym.group(0))
        cites = None
        cm = CITE_RE.search(cells[4] if len(cells) > 4 else "")
        if cm:
            v = float(cm.group(1))
            mult = 1000 if cm.group(2) in ("k", "K") else 10000
            cites = int(v * mult)
        item = {"arxiv_id": ax, "doi": doi, "key": ax or doi, "title": title,
                "authors": who, "why": why[:200], "cites_hint": cites, "year": year}
        for t in cur:
            bucket = topics.setdefault(t, [])
            if all(x["key"] != item["key"] for x in bucket):
                bucket.append(item)
    return topics


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="notes/plans/2026-11-08-领域经典锚点清单.md")
    ap.add_argument("--out", default="data/recommend/classics/anchors.json")
    args = ap.parse_args()
    src = (ROOT / args.src) if not Path(args.src).is_absolute() else Path(args.src)
    text = src.read_text(encoding="utf-8")
    topics = parse_md(text)
    total = sum(len(v) for v in topics.values())
    out = {"built_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "src": str(src.relative_to(ROOT)),
           "topics": topics}
    dst = (ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    n_ax = sum(1 for v in topics.values() for x in v if x["arxiv_id"])
    n_doi = sum(1 for v in topics.values() for x in v if not x["arxiv_id"] and x["doi"])
    print(f"[anchors] {len(topics)} 个方向 / {total} 条锚点（arXiv {n_ax} · DOI {n_doi}）→ {dst}")
    for t, v in sorted(topics.items()):
        print(f"  {t:28s} {len(v)} 条 · " + ", ".join(x["key"] for x in v[:6]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
