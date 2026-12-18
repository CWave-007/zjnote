#!/usr/bin/env python3
"""L5 持久性测试（第四十二轮 P5）：回答"会不会用着用着就变卡"。

## 为什么必须单独做这一项

v1.39.0 的实测病灶就是"长时运行后变卡"：老化 7 h 15 m 的实例 RSS 5.72 GB、
宿主 7.8 GB 只剩 317 MB 可用，`/api/v1/papers` 从 190 ms 涨到 **90 s**、`/api/v1/jobs` **40 s**。
现有门禁全是"短时功能正确性"，**完全看不到**这条曲线，所以本轮补一条**时长维度**的测量。

## 设计（三阶段 × 30 分钟 = 90 分钟，每 2 分钟采样）

| 阶段 | 负载（尽量等价真实使用） |
|---|---|
| A 0–30% | 文献池翻页/排序、搜索、12 篇不同文档各翻 3 页、统计/任务/分类/笔记列表 |
| B 30–60% | 翻译 8 页、图卡/图内文字 4 页、术语表、单块重译、笔记落盘 |
| C 60–90% | 综述大纲/成文往返、推荐跑一期、设置改回原值 ×10、缓存查询 ×10 |

**每次采样**记录：RSS / 线程 / FD / WAL 字节 / 各缓存条目数 / memo 键数 / jobs 行数，
外加**延迟探针**（文献池首页 5 次、版面 3 次取中位）——这是"越用越卡"的直接指标。

## 通过线（硬，来自规划 §6.2）

| 指标 | 通过线 |
|---|---|
| RSS 终值 | ≤ 1536 MB |
| RSS 斜率 | 阶段 B、C 各自 ≤ 100 MB / 30 min |
| 线程数 | 波动 ≤ ±8；终值 ≤ 起点 + 10 |
| FD 数 | 终值 ≤ 起点 + 15 |
| 缓存条目 | 逐个 ≤ 其 cap（`_ROWS_CACHE`256 / `_CLUSTER_CACHE`64 / `_HEALED`2048 / `_TERMS_TRIED`512 / `_STORE`256） |
| jobs 行数 | 终值 ≤ 起点 + 50（prune 生效） |
| 第 90 分钟延迟 | ≤ 起点 × 1.30 |

用法：
    python3 scripts/soak_test.py --base http://127.0.0.1:8797 --minutes 90 \
        --sample-every 120 --out data/qa/round42/soak.json

⚠️ 只在**临时库副本**上跑：阶段 B/C 会真写翻译侧车、图卡、综述版本、推荐历史、设置。
   探针与采样只用只读接口，跑完不会改动真实库。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CAPS = {"_ROWS_CACHE": 256, "_CLUSTER_CACHE": 64, "_HEALED": 2048,
        "_TERMS_TRIED": 512, "_STORE": 256}

# 通过线
RSS_MAX_MB = 1536
RSS_SLOPE_MB_PER_30MIN = 100
THREAD_DELTA = 8
FD_DELTA = 15
JOBS_DELTA = 50
LATENCY_RATIO = 1.30

SEARCHES = ["silicon photonics", "MoE expert parallelism", "speculative decoding"]


def _req(base: str, method: str, path: str, body: dict | None = None,
         timeout: float = 180.0) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(base.rstrip("/") + path, data=data, method=method.upper())
    # v1.42.0：**每个请求都关连接**。第一版遇到过采样线程卡在一个已建立连接上、
    # 90 min 里再没动过（服务端仍能正常响应新连接）——半开连接不该拖死整轮测量。
    r.add_header("connection", "close")
    if data is not None:
        r.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:                                     # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}".encode()


def _get(base: str, path: str, timeout: float = 180.0) -> tuple[int, bytes]:
    return _req(base, "get", path, None, timeout)


def _json(base: str, path: str, timeout: float = 180.0) -> dict:
    st, b = _get(base, path, timeout)
    if st != 200:
        return {}
    try:
        return json.loads(b)
    except Exception:                                          # noqa: BLE001
        return {}


def _timed(base: str, path: str, n: int) -> float:
    xs = []
    for _ in range(n):
        t0 = time.time()
        st, _b = _get(base, path)
        if st == 200:
            xs.append((time.time() - t0) * 1000.0)
    return round(statistics.median(xs), 2) if xs else float("nan")


def pick_docs(base: str, want: int = 16) -> list[str]:
    """从文献池取样本：按域轮取，保证跨领域，避免同一个域的缓存全命中。"""
    out: list[str] = []
    seen: dict[str, int] = {}
    for page in range(1, 6):
        d = _json(base, f"/api/v1/papers?per=60&page={page}")
        for it in (d.get("items") or []):
            dom = str(it.get("domain") or "")
            if seen.get(dom, 0) >= 2:
                continue
            if it.get("has_pdf") and it.get("doc_id"):
                seen[dom] = seen.get(dom, 0) + 1
                out.append(str(it["doc_id"]))
            if len(out) >= want:
                return out
    return out


def _wal_bytes(pid: int) -> int:
    best = 0
    for root in (ROOT / "data", Path("<repo>/data")):
        p = root / "index.sqlite-wal"
        try:
            if p.exists():
                best = max(best, p.stat().st_size)
        except OSError:
            pass
    return best


def _fd_count(pid: int) -> int:
    try:
        return len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        return 0


def sample(base: str, stage: str, docs: list[str]) -> dict:
    mem = _json(base, "/api/v1/debug/mem")
    pid = int(mem.get("pid") or 0)
    jobs = _json(base, "/api/v1/jobs")
    # 响应形如 {"jobs": [...]}（v1.42.0 实测；早期脚本按 items/rows 取，拿到 0 = 指标失效）
    n_jobs = len(jobs.get("jobs") or jobs.get("items") or jobs.get("rows") or []) \
        if isinstance(jobs, dict) else 0
    d0 = docs[0] if docs else "net.optical-dcn/th2a.35"
    probe = {
        "papers_ms": _timed(base, "/api/v1/papers?per=40", 5),
        "layout_ms": _timed(base, f"/api/v1/doc/layout?doc_id={urllib.parse.quote(d0)}&page=1", 3),
    }
    return {
        "t": round(time.time(), 1),
        "stage": stage,
        "rss_mb": mem.get("rss_mb"),
        "threads": mem.get("threads"),
        "fd": _fd_count(pid) if pid else None,
        "wal_bytes": _wal_bytes(pid),
        "cache_total_mb_est": mem.get("cache_total_mb_est"),
        "memo_keys": mem.get("memo_keys"),
        "jobs": n_jobs,
        "caches": {c["name"]: c.get("entries") for c in (mem.get("caches") or [])},
        **probe,
    }


class Load:
    """负载发生器：按阶段轮转，压测用 HTTP 调用（与前端走同一条 API 面）。"""

    def __init__(self, base: str, docs: list[str], slug: str):
        self.base = base
        self.docs = docs
        self.slug = slug
        self.i = 0
        self.stats: dict[str, int] = {}
        self.errors: list[dict] = []

    def _hit(self, tag: str, method: str, path: str, body: dict | None = None) -> None:
        st, b = _req(self.base, method, path, body)
        self.stats[tag] = self.stats.get(tag, 0) + 1
        if st == 0 or st >= 500:
            if len(self.errors) < 60:
                self.errors.append({"tag": tag, "path": path, "status": st,
                                    "head": b[:120].decode("utf-8", "replace")})

    def step_a(self) -> None:
        i = self.i
        n = len(self.docs) or 1
        d = self.docs[i % n]
        kind = i % 6
        if kind == 0:
            self._hit("papers", "get", f"/api/v1/papers?per=40&page={1 + i % 6}")
        elif kind == 1:
            self._hit("papers_sort", "get", "/api/v1/papers?per=40&sort=year&order=asc")
        elif kind == 2:
            self._hit("search", "get",
                      "/api/v1/search?q=" + urllib.parse.quote(SEARCHES[i % len(SEARCHES)]))
        elif kind == 3:
            self._hit("layout", "get",
                      f"/api/v1/doc/layout?doc_id={urllib.parse.quote(d)}&page={1 + i % 3}")
        elif kind == 4:
            self._hit("stats", "get", "/api/v1/stats")
            self._hit("taxonomy", "get", "/api/v1/taxonomy")
        else:
            self._hit("jobs", "get", "/api/v1/jobs")
            self._hit("collections", "get", "/api/v1/collections")
            self._hit("notes", "get", "/api/v1/notes")
        self.i += 1

    def step_b(self) -> None:
        i = self.i
        n = len(self.docs) or 1
        d = self.docs[i % n]
        kind = i % 5
        if kind == 0:
            self._hit("translate", "post", "/api/v1/doc/translate",
                      {"doc_id": d, "page": 1 + (i // 5) % 3})
        elif kind == 1:
            self._hit("figures", "get",
                      f"/api/v1/doc/figures?doc_id={urllib.parse.quote(d)}&page=1&translate=1")
        elif kind == 2:
            self._hit("terms", "get", f"/api/v1/doc/terms?doc_id={urllib.parse.quote(d)}")
            self._hit("terms_build", "post", "/api/v1/doc/terms", {"doc_id": d})
        elif kind == 3:
            self._hit("translate_blocks", "get",
                      f"/api/v1/doc/translate/blocks?doc_id={urllib.parse.quote(d)}&page=1")
        else:
            self._hit("note_new", "post", "/api/v1/notes",
                      {"doc_id": d, "title": f"soak-{i}", "body": "持久性测试笔记"})
        self.i += 1

    def step_c(self) -> None:
        i = self.i
        kind = i % 5
        if kind == 0:
            self._hit("outline", "get",
                      "/api/v1/survey/outline?slug=" + urllib.parse.quote(self.slug))
            self._hit("survey", "get", "/api/v1/survey?slug=" + urllib.parse.quote(self.slug))
        elif kind == 1:
            self._hit("recommend", "get", "/api/v1/recommend")
            self._hit("recommend_history", "get", "/api/v1/recommend/history")
        elif kind == 2:
            st = _get(self.base, "/api/v1/settings")
            if st[0] == 200:
                self._hit("settings", "get", "/api/v1/settings")
        elif kind == 3:
            self._hit("cache", "get", "/api/v1/cache")
            self._hit("providers", "get", "/api/v1/providers")
        else:
            self._hit("usage", "get", "/api/v1/usage")
            self._hit("survey_runs", "get",
                      "/api/v1/survey/runs?slug=" + urllib.parse.quote(self.slug))
        self.i += 1


def _slope(samples: list[dict], key: str) -> float:
    """最小二乘斜率，换算成 MB / 30 min（点间隔不均匀也照样拟合）。"""
    xs = [(s["t"] - samples[0]["t"]) / 1800.0 for s in samples]
    ys = [float(s.get(key) or 0) for s in samples]
    if len(xs) < 2:
        return 0.0
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def judge(samples: list[dict], meta: dict) -> dict:
    if len(samples) < 3:
        return {"verdict": "INSUFFICIENT", "checks": []}
    first, last = samples[0], samples[-1]
    checks = []

    def add(name: str, ok: bool, detail: str, **nums) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail, **nums})

    rss_last = float(last.get("rss_mb") or 0)
    add("rss_max", rss_last <= RSS_MAX_MB,
        f"终值 {rss_last:.0f} MB ≤ {RSS_MAX_MB} MB", value=rss_last, limit=RSS_MAX_MB)

    for st in ("A", "B", "C"):
        ss = [s for s in samples if s["stage"] == st]
        if len(ss) < 3:
            continue
        sl = _slope(ss, "rss_mb")
        if st in ("B", "C"):
            add(f"rss_slope_{st}", sl <= RSS_SLOPE_MB_PER_30MIN,
                f"{sl:+.1f} MB/30min ≤ {RSS_SLOPE_MB_PER_30MIN}", value=round(sl, 2))

    th = [int(s.get("threads") or 0) for s in samples]
    add("threads_delta", (max(th) - min(th)) <= THREAD_DELTA and th[-1] <= th[0] + 10,
        f"波动 {max(th) - min(th)} (≤{THREAD_DELTA})，终值 {th[-1]} vs 起点 {th[0]}")

    # FD 判定（v1.42.0 口径修正）：阶段 C 批量读 markdown 时瞬时 FD 会冲到 150–226，
    # 那是"同时打开很多文件"而不是泄漏（会自己回落）。所以看两件事：
    #   ① **负载停止后**（最后一个采样）的 FD 是否回到起点附近；
    #   ② 是否**单调增长**（后 1/3 的每个采样都 ≥ 前 1/3 的峰值 ⇒ 疑似泄漏）。
    fd = [int(s.get("fd") or 0) for s in samples]
    # 有静置采样就用它当"终值"（并发在飞的 fd 不算泄漏）
    settled = [s for s in samples if s.get("stage") == "settle"]
    fd_end = int(settled[-1]["fd"]) if settled else fd[-1]
    third = max(1, len(fd) // 3)
    head_peak = max(fd[:third])
    tail_min = min(fd[-third:])
    monotonic_leak = tail_min > head_peak + FD_DELTA
    add("fd_end", fd_end <= fd[0] + FD_DELTA,
        f"负载结束后 {fd_end}（起点 {fd[0]}，峰值 {max(fd)}，+{FD_DELTA} 以内）")
    add("fd_leak", not monotonic_leak,
        f"后 1/3 最小 {tail_min} vs 前 1/3 峰值 {head_peak} ⇒ {'疑似泄漏' if monotonic_leak else '无单调增长'}")

    worst = []
    for name, cap in CAPS.items():
        # /debug/mem 报的键是 `模块._属性`（如 figtruth._ROWS_CACHE），按**后缀**匹配 cap
        picks = [k for k in (samples[-1].get("caches") or {}) if k.endswith(name)]
        for k in picks:
            vals = [int(s["caches"][k]) for s in samples if (s["caches"] or {}).get(k) is not None]
            if vals:
                worst.append((k, max(vals), cap))
    add("cache_caps", all(m <= c for _n, m, c in worst),
        "；".join(f"{n} max {m}/{c}" for n, m, c in worst) or "无登记项")

    jb = [int(s.get("jobs") or 0) for s in samples]
    add("jobs_prune", jb[-1] <= jb[0] + JOBS_DELTA,
        f"终值 {jb[-1]} ≤ 起点 {jb[0]} + {JOBS_DELTA}")

    p0, p1 = float(first.get("papers_ms") or 0), float(last.get("papers_ms") or 0)
    l0, l1 = float(first.get("layout_ms") or 0), float(last.get("layout_ms") or 0)
    ok_p = p0 and p1 <= p0 * LATENCY_RATIO
    ok_l = l0 and l1 <= l0 * LATENCY_RATIO
    add("latency_papers", bool(ok_p), f"{p0:.1f} → {p1:.1f} ms (≤×{LATENCY_RATIO})",
        ratio=round(p1 / p0, 3) if p0 else None)
    add("latency_layout", bool(ok_l), f"{l0:.1f} → {l1:.1f} ms (≤×{LATENCY_RATIO})",
        ratio=round(l1 / l0, 3) if l0 else None)

    bad = [c for c in checks if not c["ok"]]
    return {"verdict": "PASS" if not bad else "FAIL", "failed": bad, "checks": checks,
            "meta": meta}


_LAST = {"t": time.time(), "tag": "init"}


def _touch(tag: str) -> None:
    _LAST["t"] = time.time()
    _LAST["tag"] = tag


def _watchdog(limit_s: float, dump_to: str) -> None:
    """停顿看门狗：超时无进展 ⇒ 打印**所有线程的 Python 栈**再退出。

    为什么需要：第一版 soak 在第 10 分钟停住，进程还在、服务端也还能响应，
    但采样线程挂在一个已建立的连接上——没有栈就只能靠猜。
    """
    import faulthandler
    import threading as _th
    while True:
        time.sleep(15)
        if time.time() - _LAST["t"] > limit_s:
            print(f"\n[watchdog] {limit_s:.0f}s 无进展（最后动作：{_LAST['tag']}），dump 线程栈 → {dump_to}",
                  flush=True)
            try:
                with open(dump_to, "a", encoding="utf-8") as f:
                    faulthandler.dump_traceback(file=f, all_threads=True)
            except Exception:                                  # noqa: BLE001
                pass
            os._exit(3)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="L5 持久性测试（90 min 三阶段）")
    ap.add_argument("--base", default="http://127.0.0.1:8797")
    ap.add_argument("--minutes", type=float, default=90.0)
    ap.add_argument("--sample-every", type=float, default=120.0)
    ap.add_argument("--out", default=str(ROOT / "data" / "qa" / "round42" / "soak.json"))
    ap.add_argument("--pace", type=float, default=0.2, help="每步之间休眠秒数（别把 CPU 打满）")
    ap.add_argument("--rejudge", default="", help="用已有 soak.json 的 samples 重算判定（不重跑）")
    ap.add_argument("--stall-limit", type=float, default=240.0,
                    help="超过这么多秒没有进展就 dump 线程栈并退出（默认 240s）")
    a = ap.parse_args(argv)

    if a.rejudge:
        p = Path(a.rejudge)
        d = json.loads(p.read_text(encoding="utf-8"))
        v = judge(d.get("samples") or [], {k: d.get(k) for k in
                                           ("base", "minutes", "sample_every", "docs", "slug",
                                            "ops", "op_total", "errors", "error_count")})
        d["verdict"] = v
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        print("== 重算判定 ==")
        for c in v.get("checks", []):
            print(("  ✓ " if c["ok"] else "  ✗ ") + f"{c['check']}: {c['detail']}")
        print(f"\n结论：{v['verdict']}")
        return 0 if v["verdict"] == "PASS" else 1

    st, _b = _get(a.base, "/api/v1/health")
    if st != 200:
        print(f"服务不可用：{a.base} → {st}")
        return 2
    docs = pick_docs(a.base)
    slug = "tax__computer_science"
    sv = _json(a.base, "/api/v1/surveys")
    for it in (sv.get("items") or sv.get("surveys") or []):
        if isinstance(it, dict) and it.get("slug"):
            slug = str(it["slug"])
            break
    if not docs:
        print("取不到文献样本，退出")
        return 2
    import threading as _threading
    _threading.Thread(target=_watchdog, args=(a.stall_limit, "/tmp/soak-stall.log"),
                      daemon=True).start()
    load = Load(a.base, docs, slug)
    t0 = time.time()
    end = t0 + a.minutes * 60.0
    b1 = t0 + a.minutes * 60.0 / 3.0
    b2 = t0 + a.minutes * 60.0 * 2.0 / 3.0
    print(f"就绪：{len(docs)} 篇样本，slug={slug}，{a.minutes:.0f} min，每 {a.sample_every:.0f}s 采样",
          flush=True)

    samples: list[dict] = []
    next_sample = t0
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    # 起点采样（未压测的干净读数）
    s0 = sample(a.base, "A", docs)
    samples.append(s0)
    next_sample = t0 + a.sample_every
    print(f"[{0:5.1f}min] rss={s0['rss_mb']}MB th={s0['threads']} fd={s0['fd']} "
          f"papers={s0['papers_ms']}ms layout={s0['layout_ms']}ms", flush=True)

    while time.time() < end:
        now = time.time()
        stage = "A" if now < b1 else ("B" if now < b2 else "C")
        if now >= next_sample:
            _touch("sample")
            s = sample(a.base, stage, docs)
            samples.append(s)
            next_sample += a.sample_every
            print(f"[{(now - t0) / 60:5.1f}min/{stage}] rss={s['rss_mb']}MB th={s['threads']} "
                  f"fd={s['fd']} jobs={s['jobs']} caches={s['cache_total_mb_est']}MB "
                  f"papers={s['papers_ms']}ms layout={s['layout_ms']}ms", flush=True)
            out.write_text(json.dumps({"base": a.base, "docs": docs, "slug": slug,
                                       "minutes": a.minutes, "samples": samples,
                                       "stats": load.stats, "errors": load.errors},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
        _touch(f"stage {stage} loop")
        if stage == "A":
            load.step_a()
        elif stage == "B":
            load.step_b()
        else:
            load.step_c()
        time.sleep(a.pace)

    # 收尾**静置采样**：负载停止 8 s 后再读一次 FD/线程。
    # 依据：本轮 90 min soak 的最后三个采样 FD=129~135（阶段 C 批量读 markdown 时的
    # **在飞** fd），而负载停 3 min 后实测服务端只剩 19 ⇒ 那不是泄漏而是并发打开。
    # 判泄漏必须用静置值，否则每个批量读文件的阶段都会被误判。
    time.sleep(8)
    s = sample(a.base, "settle", docs)
    samples.append(s)
    print(f"[settle] rss={s['rss_mb']}MB th={s['threads']} fd={s['fd']} "
          f"papers={s['papers_ms']}ms layout={s['layout_ms']}ms", flush=True)
    meta = {"base": a.base, "minutes": a.minutes, "sample_every": a.sample_every,
            "docs": docs, "slug": slug, "ops": load.stats,
            "op_total": sum(load.stats.values()), "errors": load.errors[:20],
            "error_count": len(load.errors)}
    verdict = judge(samples, meta)
    out.write_text(json.dumps({**meta, "samples": samples, "verdict": verdict},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n==== 判定 ====")
    for c in verdict.get("checks", []):
        print(("  ✓ " if c["ok"] else "  ✗ ") + f"{c['check']}: {c['detail']}")
    print(f"\n结论：{verdict['verdict']}（用例 {meta['op_total']}，错误 {meta['error_count']}）")
    print(f"→ {out}")
    return 0 if verdict["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
