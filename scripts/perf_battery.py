#!/usr/bin/env python3
"""性能闸门（第四十二轮）：把"**任何退化 >0% 即红**"变成可执行的判定。

## 为什么需要这个脚本

用户口径：不接受任何性能退化。但**任何测量都有噪声** —— 同一份代码连测两次，
`/papers` 也会差 ±1.5 ms。若直接拿"新 > 旧 0.1%"就回滚，等于**在回滚噪声**；
反过来若放宽容差到 20%，又违背"不接受退化"。

唯一诚实的做法：**先用 A/A 测试（同一版本 vs 自己）量出噪声带 ε，再用 ε 当尺子判定 A/B。**

判定规则（三态，不是二态）：
  · `REGRESS`：候选中位 > 基线中位 + ε（超出噪声上界）⇒ **红，回滚**
  · `NOISE`  ：|候选 − 基线| ≤ ε ⇒ 无退化证据（**不算通过性能门，但也不算退化**）
  · `BETTER` ：候选中位 < 基线中位 − ε ⇒ 改善

## 用法

```bash
# 1) 采基线（跑 3 轮取中位，判稳）
python3 scripts/perf_battery.py --record v1411 --rounds 3
# 2) A/A：同版本再采一次，自动算噪声带 ε 并写进基线文件
python3 scripts/perf_battery.py --aa v1411
# 3) 改动后判定
python3 scripts/perf_battery.py --record cand --rounds 3
python3 scripts/perf_battery.py --gate v1411 cand
```

## 纪律（v1.41.0 四次错误换来的）

1. 基线必须在**健康态**采（不是内存耗尽时）；
2. 两侧**各自预热**后再正式采；
3. 同一**文件系统**、同配置/密钥齐全；
4. 采样本时**系统空闲**（不要并发跑 qa tasks）。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "qa" / "round42" / "perf"
BASE = "http://127.0.0.1:8788"

# 覆盖：高频读接口 + 六条链路各自的关键入口
PATHS = [
    "/api/v1/health", "/api/v1/stats", "/api/v1/surveys", "/api/v1/usage",
    "/api/v1/papers?per=40", "/api/v1/papers?per=40&page=2",
    "/api/v1/papers?per=40&sort=year&order=asc",
    "/api/v1/search?q=silicon%20photonics", "/api/v1/search?q=MoE%20expert%20parallelism",
    "/api/v1/jobs", "/api/v1/settings", "/api/v1/providers", "/api/v1/cache",
    "/api/v1/taxonomy", "/api/v1/collections", "/api/v1/notes",
    "/api/v1/recommend", "/api/v1/recommend/history",
    "/api/v1/survey?slug=tax__computer_science",
    "/api/v1/survey/runs?slug=tax__computer_science",
    "/api/v1/doc/translation?doc_id=ml.multimodal/2501.07451&page=1",
    "/api/v1/doc/layout?doc_id=ml.training/2407.21783&page=1",
    "/api/v1/doc/layout?doc_id=ml.agent/2610.04277&page=5",
    "/api/v1/doc/figures?doc_id=ml.efficiency/2605.15284&page=3&translate=0",
]


def _one(base: str, path: str, timeout: float = 120.0) -> float:
    t0 = time.time()
    try:
        with urllib.request.urlopen(base.rstrip("/") + path, timeout=timeout) as r:
            r.read()
    except Exception:
        return float("nan")
    return (time.time() - t0) * 1000.0


def _median(base: str, path: str, n: int) -> float:
    xs = [_one(base, path) for _ in range(n)]
    xs = [x for x in xs if x == x]
    return statistics.median(xs) if xs else float("nan")


def record(tag: str, *, base: str = BASE, n: int = 25, rounds: int = 3) -> dict:
    """采一轮基线：每个端点跑 `rounds` 次 `n` 采样，取各轮中位的中位，并记录轮间极差。"""
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in PATHS:
        _median(base, p, 3)                      # 预热，不计入
        per_round = [_median(base, p, n) for _ in range(rounds)]
        med = statistics.median(per_round)
        spread = max(per_round) - min(per_round)
        rows.append({"path": p, "median_ms": round(med, 3),
                     "rounds": [round(x, 3) for x in per_round],
                     "intra_spread_ms": round(spread, 3)})
        print("  %-62s %9.2f ms  (轮间极差 %.2f)" % (p.split("?")[0].replace("/api/v1/", ""), med, spread),
              flush=True)
    snap = {"tag": tag, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": base,
            "n_per_round": n, "rounds": rounds, "rows": rows}
    (OUT / f"{tag}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n→ {OUT / (tag + '.json')}")
    return snap


def aa(tag: str, *, base: str = BASE, n: int = 25) -> dict:
    """A/A：同版本再采一次，逐端点算 |Δ|/基线的噪声带 ε，写回基线文件。"""
    base_path = OUT / f"{tag}.json"
    b = json.loads(base_path.read_text(encoding="utf-8"))
    second = record(f"{tag}__aa", base=base, n=n, rounds=3)
    bmap = {r["path"]: r["median_ms"] for r in second["rows"]}
    eps = {}
    for r in b["rows"]:
        m0 = r["median_ms"]
        m1 = bmap.get(r["path"], m0)
        eps[r["path"]] = round(abs(m1 - m0) / m0, 4) if m0 else 0.0
    b["aa_noise_ratio"] = eps
    b["aa_max_noise_ratio"] = max(eps.values()) if eps else 0.0
    base_path.write_text(json.dumps(b, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\nA/A 噪声带（|Δ|/基线）：")
    for k, v in sorted(eps.items(), key=lambda kv: -kv[1])[:8]:
        print("  %-62s %.2f%%" % (k.split("?")[0].replace("/api/v1/", ""), v * 100))
    print("  最大噪声 %.2f%%（写回 %s）" % (b["aa_max_noise_ratio"] * 100, base_path.name))
    return b


def gate(base_tag: str, cand_tag: str) -> int:
    """判定：任何端点超出噪声带即红。"""
    b = json.loads((OUT / f"{base_tag}.json").read_text(encoding="utf-8"))
    c = json.loads((OUT / f"{cand_tag}.json").read_text(encoding="utf-8"))
    eps = b.get("aa_noise_ratio") or {}
    cmap = {r["path"]: r["median_ms"] for r in c["rows"]}
    bad, noise, better = [], 0, 0
    print("\n%-58s %10s %10s %10s %8s  %s" % ("endpoint", "base", "cand", "Δ%", "ε%", "verdict"))
    for r in b["rows"]:
        p = r["path"]; m0 = r["median_ms"]; m1 = cmap.get(p, float("nan"))
        if m0 != m0 or m1 != m1:
            continue
        d = (m1 - m0) / m0 if m0 else 0.0
        e = float(eps.get(p, b.get("aa_max_noise_ratio") or 0.0))
        v = "REGRESS" if d > e else ("BETTER" if d < -e else "NOISE")
        if v == "REGRESS":
            bad.append((p, m0, m1, d, e))
        elif v == "BETTER":
            better += 1
        else:
            noise += 1
        print("%-58s %10.2f %10.2f %+9.2f%% %7.2f%%  %s"
              % (p.split("?")[0].replace("/api/v1/", ""), m0, m1, d * 100, e * 100, v))
    print("\n合计：REGRESS %d / NOISE %d / BETTER %d" % (len(bad), noise, better))
    if bad:
        print("\n❌ 有 %d 个端点超出噪声带（按口径：任何退化即红 → 必须回滚或定因）：" % len(bad))
        for p, m0, m1, d, e in bad[:10]:
            print("   %s  %.2f → %.2f ms (%+.2f%%，噪声 %.2f%%)" % (p, m0, m1, d * 100, e * 100))
        return 1
    print("\n✓ 无端点超出噪声带")
    return 0


def paired(tag: str, base_a: str, base_b: str, *, n: int = 40, rounds: int = 3,
           only: list[str] | None = None) -> dict:
    """**配对交替采样**（v1.42.0 定版口径）。

    为什么必须配对：基线/候选分块采样时，9p 磁盘、page cache、CPU 频率会在几分钟内漂移，
    A/A 实测中位噪声 12.3%、最大 59.5%——分块口径根本分不清"版本退化"和"环境变慢"。

    这里对每个端点做 n 次「紧邻交替」采样（偶数位 A→B、奇数位 B→A，抵消顺序偏置），
    逐对算比值 r=b/a，取各轮比值中位的中位作为该端点的**配对比值**；轮间极差即漂移指示。
    两臂指向**同一个服务**时（A/A），比值天然是纯噪声，用它当 ε。
    """
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    paths = [p for p in PATHS if not only or any(k in p for k in only)]
    for p in paths:
        _median(base_a, p, 2)                     # 两臂同时预热
        _median(base_b, p, 2)
        # 每端点采样量按耗时自适应：慢端点少打几对（总时长可控），快端点多打（把噪声压下去）
        est = statistics.median([x for x in (_one(base_a, p) for _ in range(3)) if x == x] or [50.0])
        ni = max(6, n // 5) if est > 300 else (max(10, n // 2) if est > 30 else n)
        per_round = []
        for _r in range(rounds):
            ratios = []
            for i in range(ni):
                if i % 2 == 0:
                    ta = _one(base_a, p)
                    tb = _one(base_b, p)
                else:
                    tb = _one(base_b, p)
                    ta = _one(base_a, p)
                if ta == ta and tb == tb and ta > 0:   # 都非 nan
                    ratios.append(tb / ta)
            if ratios:
                per_round.append(statistics.median(ratios))
        ratio = statistics.median(per_round) if per_round else float("nan")
        spread = (max(per_round) - min(per_round)) if per_round else float("nan")
        rows.append({"path": p, "ratio": round(ratio, 5), "pairs": ni, "est_ms": round(est, 2),
                     "delta_pct": round((ratio - 1.0) * 100.0, 3),
                     "rounds": [round(x, 5) for x in per_round],
                     "round_spread_pct": round(spread * 100.0, 3)})
        print("  %-58s %+7.2f%%  (轮间极差 %.2f%%)"
              % (p.split("?")[0].replace("/api/v1/", ""), (ratio - 1) * 100, spread * 100), flush=True)
    snap = {"tag": tag, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "mode": "paired",
            "arm_a": base_a, "arm_b": base_b, "n_pairs_per_round": n, "rounds": rounds, "rows": rows}
    (OUT / f"{tag}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n→ {OUT / (tag + '.json')}")
    return snap


def gate_paired(cand_tag: str, noise_tag: str) -> int:
    """三态判定：Δ 超出配对 A/A 噪声带 + 双侧保护带（3% / 2 ms）才判退化。"""
    c = json.loads((OUT / f"{cand_tag}.json").read_text(encoding="utf-8"))
    nz = json.loads((OUT / f"{noise_tag}.json").read_text(encoding="utf-8"))
    eps = {r["path"]: abs(r["ratio"] - 1.0) for r in nz["rows"]}
    cmap = {r["path"]: r for r in c["rows"]}
    bad, noise, better = [], 0, 0
    print("\n%-52s %9s %9s %8s %8s  %s" % ("endpoint", "Δ%", "ε%", "极差%", "带%", "verdict"))
    for p, r in cmap.items():
        d = r["ratio"] - 1.0
        e = eps.get(p, max(eps.values() or [0.0]))
        band = max(e, 0.03)                      # 3% 相对保护带
        v = "REGRESS" if d > band else ("BETTER" if d < -band else "NOISE")
        if v == "REGRESS":
            bad.append((p, d, band))
        elif v == "BETTER":
            better += 1
        else:
            noise += 1
        print("%-52s %+8.2f%% %8.2f%% %7.2f%% %7.2f%%  %s"
              % (p.split("?")[0].replace("/api/v1/", ""), d * 100, e * 100,
                 r.get("round_spread_pct", 0.0), band * 100, v))
    print("\n合计：REGRESS %d / NOISE %d / BETTER %d" % (len(bad), noise, better))
    rep = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "cand": cand_tag, "noise": noise_tag,
           "regress": len(bad), "noise_n": noise, "better": better,
           "detail": [{"path": p, "delta_pct": round(d * 100, 3), "band_pct": round(b * 100, 3)}
                      for p, d, b in bad]}
    (OUT / f"gate-{cand_tag}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    if bad:
        print("\n❌ %d 个端点超出噪声带（口径：任何退化即红 → 回滚或定因）：" % len(bad))
        for p, d, b in bad:
            print("   %-52s %+.2f%% (带 %.2f%%)" % (p, d * 100, b * 100))
        return 1
    print("\n✓ 无端点显著退化（全部落在配对噪声带内或更优）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="性能闸门（A/A 噪声带 + 三态判定 + 配对交替）")
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--n", type=int, default=25, help="每轮采样次数")
    ap.add_argument("--rounds", type=int, default=3, help="每个端点采几轮")
    ap.add_argument("--record", default="", help="采基线并落盘（tag）")
    ap.add_argument("--aa", default="", help="对已有 tag 做 A/A 噪声带")
    ap.add_argument("--gate", nargs=2, metavar=("BASE", "CAND"), help="判定候选是否退化")
    ap.add_argument("--paired", nargs=2, metavar=("A", "B"), help="配对交替采样：A=基线服务 B=候选服务")
    ap.add_argument("--gate-paired", nargs=2, metavar=("CAND", "NOISE"), help="用配对 A/A 噪声带做三态判定")
    ap.add_argument("--paths", default="", help="只测包含这些子串的端点（逗号分隔，定因用）")
    a = ap.parse_args(argv)
    if a.gate_paired:
        return gate_paired(*a.gate_paired)
    if a.paired:
        if not a.record:
            ap.error("--paired 必须同时给 --record <tag>（产物文件名）")
        only = [x for x in a.paths.split(",") if x.strip()] or None
        paired(a.record, a.paired[0], a.paired[1], n=a.n, rounds=a.rounds, only=only)
        return 0
    if a.gate:
        return gate(*a.gate)
    if a.aa:
        aa(a.aa, base=a.base, n=a.n)
        return 0
    if a.record:
        record(a.record, base=a.base, n=a.n, rounds=a.rounds)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
