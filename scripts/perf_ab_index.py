#!/usr/bin/env python3
"""端点时延 A/B：**摘掉/戴回** `idx_documents_list`，判定覆盖索引对某端点有没有影响。

为什么需要：`baseline_snapshot` 的基线是"某一天某台机器"的记录。换环境后
`settings_page.warm_median` 这类绝对值会整体漂移（本轮实测 0.026 → 0.034），
拿它判"退化"会把**环境差异**误判成**代码退化**。
真正的对照只能是"同一时刻、同一进程、只差一个变量"——这个脚本就是做这件事。

用法：
  python3 scripts/perf_ab_index.py                       # 默认测 settings / cache / papers
  python3 scripts/perf_ab_index.py --eps /api/v1/settings --n 15

输出：每个端点 有索引 / 无索引 的中位与极值、差值、以及区间是否重叠。
只读请求；索引摘掉后会立刻戴回（`finally` 保证，异常也不留后遗症）。
"""
from __future__ import annotations

import argparse
import sqlite3
import statistics
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

IDX_SQL = ("CREATE INDEX IF NOT EXISTS idx_documents_list ON documents("
           "doc_id, domain, paper_id, title, year, venue, status, tags_json, bibkey,"
           " added, has_pdf, has_note)")
DEFAULT_EPS = ["/api/v1/settings", "/api/v1/cache?task=&limit=20", "/api/v1/papers?per=40"]


def _bench(base: str, ep: str, n: int):
    url = base + ep
    urllib.request.urlopen(url, timeout=120).read()          # warmup，丢弃
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        urllib.request.urlopen(url, timeout=120).read()
        ts.append((time.perf_counter() - t) * 1000)
    return {"median": statistics.median(ts), "min": min(ts), "max": max(ts)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--eps", default=",".join(DEFAULT_EPS))
    ap.add_argument("--n", type=int, default=9)
    ap.add_argument("--db", default="")
    a = ap.parse_args()
    eps = [e for e in a.eps.split(",") if e]
    db = Path(a.db) if a.db else ROOT / "data" / "index.sqlite"
    base = f"http://127.0.0.1:{a.port}"
    on = {ep: _bench(base, ep, a.n) for ep in eps}
    conn = sqlite3.connect(str(db), timeout=60)
    try:
        conn.execute("DROP INDEX IF EXISTS idx_documents_list")
        conn.commit()
        time.sleep(1.0)
        off = {ep: _bench(base, ep, a.n) for ep in eps}
    finally:
        conn.execute(IDX_SQL)                                # **必须戴回**
        conn.commit()
        conn.close()
    print(f"{'endpoint':38s} {'有索引':>9s} {'无索引':>9s} {'delta':>8s} {'区间重叠':>8s}")
    bad = 0
    for ep in eps:
        o, f = on[ep], off[ep]
        overlap = not (o["max"] < f["min"] or f["max"] < o["min"])
        delta = o["median"] - f["median"]
        print(f"{ep:38s} {o['median']:8.1f} {f['median']:8.1f} {delta:+7.1f} "
              f"{'YES' if overlap else 'NO':>8s}   [{o['min']:.1f},{o['max']:.1f}] vs "
              f"[{f['min']:.1f},{f['max']:.1f}]")
        if not overlap and delta > max(2.0, 0.05 * f["median"]):
            bad += 1
    print("\n索引对上述端点无显著影响" if not bad else f"\n⚠️ {bad} 个端点变慢（区间不重叠）")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
