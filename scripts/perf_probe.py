#!/usr/bin/env python3
"""性能探针（v1.39.0 · 第三十九轮 P1）：把"用着用着就变卡"变成可复跑的数字。

## 为什么要有它

用户反馈"用着用着就会变卡"。实测证据：
  · 老化实例（连续运行 7 h 15 m）：RSS **5.72 GB**，宿主 7.8 GB 内存 + 2 GB swap 已用 1.6 GB，
    `MemAvailable` 只剩 317 MB；`/api/v1/papers` **>90 s**（超时）、`/api/v1/jobs` 37–40 s、
    `/api/v1/health` 1.6–2.1 s；
  · 同一份代码新起进程：`/papers` 0.12 s、`/jobs` 0.07 s、`/health` 0.008 s。
⇒ 慢的根因不是某个接口写坏了，而是**堆内存单调增长把整机拖进换页**。

## 它做什么

1. `--replay`：按固定顺序打一组真实只读请求（文献池 / 版面 / 译文 / 图内文字 / 检索 / 任务），
   每个请求记录 `time_total` 与响应字节，每个阶段采样 `/api/v1/debug/mem`；
2. `--report`：把采样汇总成"阶段 × 耗时 / RSS / 各缓存条目数"的表，并算出增长斜率；
3. 结果落 `data/qa/perf/<tag>.json`，便于改造前后逐字段对比。

## 用法

```bash
# 基线（改造前 / 改造后各跑一次，tag 区分）
python3 scripts/perf_probe.py --replay --tag before
python3 scripts/perf_probe.py --replay --tag after
# 只看内存画像
python3 scripts/perf_probe.py --mem
```

## 边界

* **只读**：除 `/doc/figures`（`translate=0`，只做识别，不花 token）与 `/doc/layout`（命中缓存）外，
  不触发任何会写盘或调模型的动作；
* 不启动/停止服务，只连已经在跑的实例；
* 默认端口 8788，可用 `--base` 覆盖。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE = "http://127.0.0.1:8788"


def _get(base: str, path: str, timeout: float = 120.0) -> tuple[float, int, int]:
    """返回 (秒, http_code, 响应字节)。失败也返回，不抛。"""
    url = base.rstrip("/") + path
    t0 = time.time()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = r.read()
            return time.time() - t0, r.status, len(body)
    except urllib.error.HTTPError as e:
        return time.time() - t0, e.code, 0
    except Exception as e:                                     # noqa: BLE001
        return time.time() - t0, 0, len(str(e))


def mem(base: str) -> dict:
    _t, code, _n = 0.0, 0, 0
    url = base.rstrip("/") + "/api/v1/debug/mem?deep=1"
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:                                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------------------
# 对等对比（v1.41.0 教训固化）：`--compare-base <url>`
#
# 为什么单开一个模式：本项目在"新版 vs 旧版性能"上**连续犯过 4 次测量错误**，
# 每一次都得出过一个后来被推翻的结论。这些坑必须写进工具本身，而不是靠记忆：
#
#   1. **别拿缺陷态当基线**：v1.39.0 那次基线（`v1381-before`）是在宿主只剩 317 MB 可用、
#      swap 已用 1.6 GB、老化实例 5.72 GB 正在换页时测的 —— 于是 search 18.8 s 被当成
#      "旧版常态"，后来算出"新版快 37 倍"。**基线必须在健康态采集**。
#   2. **别混比冷/热**：首跑要建缓存（页级块缓存、OS page cache、FTS 页），第二跑才有稳态。
#      两版各自预热后再比，或者都冷比 —— 不能一新一旧。
#   3. **别让两版跑在不同文件系统上**：`os.stat()` 在 9p 上 **0.44 ms/次**、tmpfs 上 0.006 ms；
#      而 `settings_store.current()` 每次 stat 两个文件。把旧版 worktree 放在 /tmp、
#      新版放在 /mnt/e，`/settings` 直接凭空慢 2.9×。**两版必须同一文件系统**。
#   4. **别让两版的配套文件不对等**：worktree 里若缺 `zjnote.json` / `secrets.json`，
#      `resolve_secret()` 会因为"文件不存在"而快得多 —— 实测让 `/health` 凭空慢 85%。
#      **两边配置/密钥文件必须齐全且同源**。
#
# 标准 SOP（人工执行，脚本只做对等测量）：
#   git worktree add .work/zjOLD <tag>            # 放在**同一文件系统**（/mnt/e）
#   cp zjnote.json secrets.json .env .work/zjOLD/  # 配置/密钥齐全
#   cp data/index.sqlite .work/olddata/            # 数据快照，避免旧代码回写真库
#   ZJNOTE_DATA_DIR=...olddata python3 -m zjnote serve --port 8799   # 旧版
#   python3 -m zjnote serve --port 8798                              # 新版（同一快照）
#   python3 scripts/perf_probe.py --compare-base http://127.0.0.1:8799 --base http://127.0.0.1:8788
# ---------------------------------------------------------------------------

COMPARE_PATHS = [
    "/api/v1/health", "/api/v1/settings", "/api/v1/stats", "/api/v1/surveys", "/api/v1/usage",
    "/api/v1/papers?per=40", "/api/v1/papers?per=40&page=2",
    "/api/v1/search?q=silicon%20photonics",
    "/api/v1/jobs",
]


def compare(old_base: str, new_base: str, *, n: int = 20, extra: list[str] | None = None) -> dict:
    """对同一组 endpoint 在**两个在线服务**上做等量采样，输出中位对比。

    前置条件见上面的 SOP：同一文件系统、配置/密钥同源、数据同源、双方各自预热过。
    """
    paths = list(COMPARE_PATHS) + list(extra or [])

    def _bench(base: str, path: str) -> float:
        ts = []
        for _ in range(n):
            dt, code, _b = _get(base, path, timeout=120)
            if code == 200:
                ts.append(dt * 1000.0)
        ts.sort()
        return statistics.median(ts) if ts else float("nan")

    rows = []
    for p_ in paths:
        o = _bench(old_base, p_)
        w = _bench(new_base, p_)
        rows.append({"path": p_.split("?")[0].replace("/api/v1/", ""), "old_ms": round(o, 2),
                     "new_ms": round(w, 2), "delta_ms": round(w - o, 2),
                     "ratio": round(w / o, 2) if o and o == o else None})
    print(f"\n=== 对等对比（各 {n} 次中位，ms） ===")
    print(f"{'endpoint':<16}{'old':>10}{'new':>10}{'差异':>10}{'倍数':>8}")
    for r in rows:
        print(f"{r['path']:<16}{r['old_ms']:>10.2f}{r['new_ms']:>10.2f}"
              f"{r['delta_ms']:>+10.2f}{(r['ratio'] if r['ratio'] is not None else 0):>8.2f}")
    worst = max(rows, key=lambda r: (r["delta_ms"] if r["delta_ms"] == r["delta_ms"] else -1e9))
    if worst["delta_ms"] > 0 and worst["ratio"] and worst["ratio"] > 1.15:
        print(f"\n⚠ 最差项：{worst['path']} {worst['delta_ms']:+.2f} ms（{worst['ratio']:.2f}×）—— 需定因或回滚")
    else:
        print("\n✓ 无端点劣化超过 15%")
    res = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "n": n,
           "old": old_base, "new": new_base, "rows": rows}
    out = ROOT / "data" / "qa" / "perf"
    out.mkdir(parents=True, exist_ok=True)
    (out / "compare.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def _pick_docs(base: str, n: int = 6) -> list[str]:
    _t, code, body = _get(base, f"/api/v1/papers?per={n}")
    try:
        with urllib.request.urlopen(base.rstrip("/") + f"/api/v1/papers?per={n}", timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
        return [it["doc_id"] for it in (d.get("items") or [])][:n]
    except Exception:
        return []


def replay(base: str, tag: str, docs: int = 4, pages: int = 3,
           with_figures: bool = False) -> dict:
    """固定顺序的只读请求序列；每阶段后采一次内存。"""
    doc_ids = _pick_docs(base, docs) or []
    steps: list[dict] = []
    phases: list[dict] = []

    def phase(name: str, paths: list[str], timeout: float = 120.0) -> None:
        m0 = mem(base)
        rows = []
        for p in paths:
            dt, code, n = _get(base, p, timeout=timeout)
            rows.append({"path": p, "s": round(dt, 3), "http": code, "bytes": n})
        m1 = mem(base)
        ok = [r["s"] for r in rows if r["http"] == 200]
        phases.append({
            "phase": name,
            "n": len(rows),
            "ok": len(ok),
            "median_s": round(statistics.median(ok), 3) if ok else None,
            "max_s": round(max(ok), 3) if ok else None,
            "rss_mb_before": m0.get("rss_mb"),
            "rss_mb_after": m1.get("rss_mb"),
            "cache_mb_before": m0.get("cache_total_mb_est"),
            "cache_mb_after": m1.get("cache_total_mb_est"),
            "top_grower": _top_grower(m0, m1),
        })
        steps.extend(rows)

    phase("warmup", ["/api/v1/health", "/api/v1/stats", "/api/v1/surveys", "/api/v1/usage"])
    phase("papers", ["/api/v1/papers?per=40",
                     "/api/v1/papers?per=40&page=2",
                     "/api/v1/papers?per=40&sort=year&order=asc"])
    phase("search", ["/api/v1/search?q=silicon%20photonics",
                     "/api/v1/search?q=%E5%85%89%E4%BA%92%E8%BF%9E",
                     "/api/v1/search?q=MoE%20expert%20parallelism"])
    layout_paths = [f"/api/v1/doc/layout?doc_id={d}&page={p}"
                    for d in doc_ids for p in range(1, pages + 1)]
    phase("layout", layout_paths)
    # ⚠ v1.39.1：**图内文字默认不探**。
    # 原因（实测教训）：`translate=0` 只做识别不翻译，会在真库里留下 `stage=recognized`
    # 的侧车 —— 门禁 W67 专门抓这种"停在未翻译"的状态，于是**探针自己把门禁弄红**了。
    # 探针是测量工具，不该改变被测系统的状态。需要测图区时就显式 `--with-figures`
    # （它会走完整识别 + 翻译，成本真实但状态是收敛的）。
    fig_paths = []
    if with_figures:
        fig_paths = [f"/api/v1/doc/figures?doc_id={d}&page={p}&translate=1"
                     for d in doc_ids[:2] for p in range(1, 3)]
    if fig_paths:
        phase("figures", fig_paths, timeout=300)
    tr_paths = [f"/api/v1/doc/translation?doc_id={d}&page={p}"
                for d in doc_ids[:2] for p in range(1, 3)]
    phase("translation", tr_paths)
    phase("jobs", ["/api/v1/jobs"] * 3)
    phase("settings", ["/api/v1/settings", "/api/v1/providers", "/api/v1/cache"])

    final = mem(base)
    out = {"tag": tag, "base": base, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "docs": doc_ids, "phases": phases, "steps": steps, "final_mem": final}
    p = ROOT / "data" / "qa" / "perf"
    p.mkdir(parents=True, exist_ok=True)
    (p / f"{tag}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def _top_grower(m0: dict, m1: dict) -> str:
    """两帧之间增长最多的缓存（用于"哪一步把它喂大了"）。"""
    try:
        a = {c["name"]: (c.get("bytes_est") or 0) for c in m0.get("caches") or []}
        b = {c["name"]: (c.get("bytes_est") or 0) for c in m1.get("caches") or []}
        d = {k: b[k] - a.get(k, 0) for k in b}
        k = max(d, key=lambda x: d[x])
        return f"{k} +{d[k] / 1048576:.1f}MB" if d[k] > 262144 else ""
    except Exception:
        return ""


def show(res: dict) -> None:
    print(f"\n=== perf tag={res['tag']} ===")
    head = f"{'phase':<12}{'n':>4}{'ok':>4}{'median_s':>10}{'max_s':>9}{'rss_before':>12}{'rss_after':>11}{'cache_mb':>10}  top_grower"
    print(head)
    print("-" * len(head))
    for f in res["phases"]:
        print(f"{f['phase']:<12}{f['n']:>4}{f['ok']:>4}"
              f"{(f['median_s'] if f['median_s'] is not None else -1):>10.3f}"
              f"{(f['max_s'] if f['max_s'] is not None else -1):>9.3f}"
              f"{str(f['rss_mb_before']):>12}{str(f['rss_mb_after']):>11}"
              f"{str(f['cache_mb_after']):>10}  {f['top_grower']}")
    m = res["final_mem"]
    print(f"\nfinal: rss={m.get('rss_mb')} MB  threads={m.get('threads')}  "
          f"caches={m.get('cache_total_mb_est')} MB")
    for c in (m.get("caches") or [])[:8]:
        if c.get("bytes_est"):
            print(f"   {c['name']:<44} entries={c['entries']:<8} ~{c.get('mb_est')} MB")


def diff(tag_a: str, tag_b: str) -> None:
    p = ROOT / "data" / "qa" / "perf"
    a = json.loads((p / f"{tag_a}.json").read_text(encoding="utf-8"))
    b = json.loads((p / f"{tag_b}.json").read_text(encoding="utf-8"))
    print(f"\n=== A/B  {tag_a} → {tag_b} ===")
    print(f"{'phase':<12}{'median_A':>10}{'median_B':>10}{'x':>7}{'rss_A':>10}{'rss_B':>10}")
    fa = {f["phase"]: f for f in a["phases"]}
    for f in b["phases"]:
        g = fa.get(f["phase"]) or {}
        ma, mb = g.get("median_s"), f.get("median_s")
        ratio = (ma / mb) if (ma and mb) else None
        print(f"{f['phase']:<12}{str(ma):>10}{str(mb):>10}"
              f"{(f'{ratio:.2f}' if ratio else '-'):>7}"
              f"{str(g.get('rss_mb_after')):>10}{str(f.get('rss_mb_after')):>10}")
    print(f"cache_mb: {a['final_mem'].get('cache_total_mb_est')} → "
          f"{b['final_mem'].get('cache_total_mb_est')}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="zjnote 性能探针")
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--replay", action="store_true", help="跑固定请求序列并采样内存")
    ap.add_argument("--mem", action="store_true", help="只打印内存画像")
    ap.add_argument("--tag", default="run")
    ap.add_argument("--docs", type=int, default=4)
    ap.add_argument("--pages", type=int, default=3)
    ap.add_argument("--with-figures", action="store_true",
                    help="探图内文字（会真实识别+翻译；默认关，避免留下 recognized 侧车）")
    ap.add_argument("--diff", nargs=2, metavar=("A", "B"), help="对比两次采样")
    ap.add_argument("--compare-base", default="", help="对等对比：另一个在线服务（旧版）的 base URL")
    ap.add_argument("--n", type=int, default=20, help="对等对比每个端点的采样次数")
    a = ap.parse_args(argv)
    if a.compare_base:
        compare(a.compare_base, a.base, n=a.n)
        return 0
    if a.diff:
        diff(a.diff[0], a.diff[1])
        return 0
    if a.mem or not a.replay:
        m = mem(a.base)
        print(json.dumps(m, ensure_ascii=False, indent=1)[:4000])
        if not a.replay:
            return 0
    res = replay(a.base, a.tag, docs=a.docs, pages=a.pages, with_figures=a.with_figures)
    show(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
