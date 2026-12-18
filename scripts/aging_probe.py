#!/usr/bin/env python3
"""老化探针（第四十二轮 D16 定因）：**同一个进程**，用不用 hygiene，翻页差多少？

背景（本轮实测）：同一份 v1.42.0 代码，跑了 40 min（RSS 546 MB）的进程翻页 163 ms，
刚重启的进程（RSS 62 MB）79 ms —— 慢 **107%**。可是 `api/app.py` 里**本来就有**
一个 `mem-hygiene` 循环（默认每 600 s，且只在没有活任务时跑）。所以必须先分清两件事：

1. 这个进程的 546 MB **能不能**被 `hygiene()` 收回去？（`/api/v1/debug/trim` 就是它）
2. 收回去之后**性能会不会回来**？

做法（不改产品代码，只测量）：
  ① 用一轮阅读器负载把进程"养"到几百 MB；
  ② 记录 RSS + 翻页/缩放耗时；
  ③ `POST /api/v1/debug/trim`；
  ④ 再记录一遍同样的指标。

判定：
  · RSS 降 >100 MB 且翻页回到 ±10% 内 ⇒ 老化是**可回收内存**造成的 → 把 hygiene 从
    "每 600 s / 无活任务" 改成 "空闲 + 阈值触发" 即可；
  · RSS 不降 ⇒ 是碎片/无法回收的原生分配 → 需要另想办法（如按页数重启/换渲染路径）。

用法：
    python3 scripts/aging_probe.py --base http://127.0.0.1:8797 \\
        --out data/qa/round42/perf/aging-probe.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "data" / "qa" / "round42"
PY = sys.executable


def _mem(base: str) -> dict:
    with urllib.request.urlopen(base + "/api/v1/debug/mem", timeout=30) as r:
        d = json.loads(r.read())
    return {"rss_mb": d.get("rss_mb"), "threads": d.get("threads"),
            "cache_total_mb_est": d.get("cache_total_mb_est"),
            "caches": {c["name"]: c.get("entries") for c in (d.get("caches") or [])}}


def _trim(base: str) -> dict:
    req = urllib.request.Request(base + "/api/v1/debug/trim", data=b"{}",
                                 method="POST", headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except Exception as e:                                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _tasks(base: str, samples: Path, repeats: int, out: Path) -> dict:
    cmd = [PY, str(ROOT / "scripts" / "reader_tasks.py"), "--base", base,
           "--samples", str(samples), "--repeats", str(repeats), "--out", str(out)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800,
                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / ".pylibs"),
                            "LD_LIBRARY_PATH": str(ROOT / "data" / "vendor" / "syslibs"),
                            "HOME": str(Path.home())})
    if not out.exists():
        return {"error": (p.stderr or "")[-200:]}
    d = json.loads(out.read_text())
    return {f"{r['class']}.{r['task']}": r["median_ms"] for r in d["rows"] if r["median_ms"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="老化探针")
    ap.add_argument("--base", default="http://127.0.0.1:8797")
    ap.add_argument("--samples", default=str(QA / "samples.json"))
    ap.add_argument("--focus", default="transhot",
                    help="只测这一类文档（老化最敏感：译文热的 88 页那篇）")
    ap.add_argument("--age-rounds", type=int, default=1, help="先跑几轮全量负载把进程养大")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--out", default=str(QA / "perf" / "aging-probe.json"))
    a = ap.parse_args(argv)

    tmp = QA / "perf" / "_aging_focus.json"
    all_samples = json.loads(Path(a.samples).read_text())
    focus = {k: v for k, v in all_samples.items() if k == a.focus} or all_samples
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(focus, ensure_ascii=False), encoding="utf-8")

    rep: dict = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": a.base, "focus": list(focus)}
    rep["before"] = _mem(a.base)
    print(f"起始 RSS {rep['before']['rss_mb']} MB")

    for i in range(max(1, a.age_rounds)):
        t0 = time.time()
        _tasks(a.base, Path(a.samples), 2, QA / "perf" / "_aging_warm.json")
        print(f"  老化轮 {i + 1} 完成（{round(time.time() - t0)}s）RSS={_mem(a.base)['rss_mb']} MB",
              flush=True)

    rep["aged"] = _mem(a.base)
    rep["tasks_aged"] = _tasks(a.base, tmp, a.repeats, QA / "perf" / "_aging_aged.json")
    print("老化后:", rep["aged"]["rss_mb"], "MB", rep["tasks_aged"], flush=True)

    rep["trim"] = _trim(a.base)
    time.sleep(3)
    rep["after_trim"] = _mem(a.base)
    rep["tasks_trimmed"] = _tasks(a.base, tmp, a.repeats, QA / "perf" / "_aging_trimmed.json")
    print("trim 后:", rep["after_trim"]["rss_mb"], "MB", rep["tasks_trimmed"], flush=True)

    rss_drop = (rep["aged"]["rss_mb"] or 0) - (rep["after_trim"]["rss_mb"] or 0)
    speed_back = {}
    for k, v0 in rep["tasks_aged"].items():
        v1 = rep["tasks_trimmed"].get(k)
        if isinstance(v0, (int, float)) and isinstance(v1, (int, float)) and v0 > 20:
            speed_back[k] = {"aged_ms": v0, "trimmed_ms": v1,
                             "delta_pct": round((v1 - v0) / v0 * 100, 1)}
    rep["summary"] = {"rss_drop_mb": rss_drop, "speed_back": speed_back,
                      "verdict": ("RECLAIMABLE" if rss_drop > 100 and
                                  all(v["delta_pct"] < -10 for v in speed_back.values())
                                  else ("RECLAIMABLE_PARTIAL" if rss_drop > 100 else "NOT_RECLAIMABLE"))}
    Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nRSS 降 {rss_drop} MB；性能回升：{speed_back}")
    print("判定:", rep["summary"]["verdict"])
    print("→", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
