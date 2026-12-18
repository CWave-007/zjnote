#!/usr/bin/env python3
"""选出 50 篇"代表文献"做全量翻译（v1.19.0，R18-⑥）。

口径（用户授权我自己定，但必须**可解释、可复跑**）：
  ① 先纳入**已确认正式发表**的高影响 venue（Nature/Science/SIGCOMM/EuroSys/NeurIPS/ASPLOS/OSDI…），
     最多 15 篇（按 venue 档次 + note.md 完整度排序）；
  ② 再按 **27 个学科方向分层**，每方向取 1–2 篇（该方向里 note.md 最长 = 精读最充分，其次年份最新）；
  ③ 余量给 OFC 2026 里精读最多的（note.md 长度 Top）；
  ④ 去重、截断到 50 篇，输出 `data/qa/translate50.txt` + 报告表。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

TOP_VENUE = ("nature", "science", "sigcomm", "eurosys", "neurips", "nips", "asplos", "osdi",
             "nsdi", "isca", "micro", "hpca", "sosp", "vldb", "sigmod", "kdd", "icml", "iclr",
             "cvpr", "aaai", "jmlr", "tpds", "jsac", "jlt", "optical fiber communication")
# 注意：**不把 OFC 短会议文算进"高影响"层**——库里 700+ 篇 3 页 OFC，
# 它们会把分层名额挤掉；图内文字/表格密集的长文才是本轮抽查重点（pages ≥ 6 优先）。


def main() -> int:
    s = load_settings()
    conn = _guard.sqlite_ro(Path(s.data_dir) / "index.sqlite")
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT doc_id, title, venue, year, paper_id FROM documents").fetchall()
    tax = {r["doc_id"]: dict(r) for r in conn.execute(
        "SELECT doc_id, topic, field FROM doc_tax").fetchall()}
    pages = {r["doc_id"]: int(r["n"]) for r in conn.execute(
        "SELECT doc_id, COUNT(*) n FROM page_layout GROUP BY doc_id")}
    conn.close()

    picks: list[dict] = []
    seen: set[str] = set()

    def note_len(doc: str) -> int:
        d, pid = doc.split("/", 1)
        p = Path(s.papers_dir) / d / pid / "note.md"
        try:
            return p.stat().st_size if p.exists() else 0
        except Exception:
            return 0

    def add(r, why: str) -> None:
        if r["doc_id"] in seen or len(picks) >= 50:
            return
        if pages.get(r["doc_id"], 0) < 1:
            return              # 没有版面（不可解析页）的跳过：翻不了也抽查不了
        seen.add(r["doc_id"])
        picks.append({"doc_id": r["doc_id"], "title": (r["title"] or "")[:70],
                      "venue": (r["venue"] or "")[:40], "year": r["year"],
                      "pages": pages.get(r["doc_id"], 0),
                      "topic": (tax.get(r["doc_id"]) or {}).get("topic") or "",
                      "note_kb": round(note_len(r["doc_id"]) / 1024, 1), "why": why})

    # ① 高影响正式发表（venue 命中且不是 arXiv）
    formal = [r for r in rows
              if r["venue"] and not str(r["venue"]).lower().startswith(("arxiv", "biorxiv"))
              and any(k in str(r["venue"]).lower() for k in TOP_VENUE)]
    formal.sort(key=lambda r: (-note_len(r["doc_id"]), r["doc_id"]))
    for r in formal[:15]:
        add(r, "高影响正式发表")

    # ② 27 方向分层（每方向 1–2 篇）
    from collections import defaultdict
    by_topic = defaultdict(list)
    for r in rows:
        t = (tax.get(r["doc_id"]) or {}).get("topic")
        if t:
            by_topic[t].append(r)
    for t in sorted(by_topic):
        group = sorted(by_topic[t],
                       key=lambda r: (-(pages.get(r["doc_id"], 0) >= 6),
                                      -note_len(r["doc_id"]), r["doc_id"]))
        for r in group[:2]:
            add(r, f"方向 {t}")
        if len(picks) >= 45:
            break

    # ③ 余量：OFC 里精读最多
    rest = sorted([r for r in rows if r["doc_id"] not in seen],
                  key=lambda r: (-(pages.get(r["doc_id"], 0) >= 8),
                                 -note_len(r["doc_id"]), r["doc_id"]))
    for r in rest:
        add(r, "精读最多（补足 50）")

    out = ROOT / "data" / "qa" / "translate50.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(p["doc_id"] for p in picks) + "\n", encoding="utf-8")
    topics = sorted({p["topic"] for p in picks if p["topic"]})
    print(json.dumps({"count": len(picks), "topics": len(topics),
                      "pages_total": sum(p["pages"] for p in picks),
                      "path": str(out)}, ensure_ascii=False))
    for p in picks:
        print(f"  {p['doc_id'][:44]:44s} {str(p['pages']):>3s}p "
              f"{str(p['year'] or ''):4s} {p['venue'][:26]:26s} "
              f"note {p['note_kb']:>5}KB  {p['why'][:20]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
