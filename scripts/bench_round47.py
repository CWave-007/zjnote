#!/usr/bin/env python3
"""第四十七轮性能护栏（G5）：四项固定基准，退化 >10% 即判红。

    python3 scripts/bench_round47.py --take      # 取基线（写 tests/golden/round47/bench.json）
    python3 scripts/bench_round47.py --check     # 与基线比（默认允许 +10%）

四项对应本轮会碰到的路径（**刻意不含 page_blocks**：它在病理页上是分钟级且强依赖 I/O，
做不出稳定基准；版面耗时由 S1 快照自身的运行时观察）：
  import_app   `import zjnote.api.app`（启动链路，冷进程）
  （retrieve 已移除：24 条 query 在 9p 上命中 CJK 兜底时是**全表扫描**，
    实测同一命令 28 s ↔ >5 min 随页缓存抖动 ⇒ 做不出稳定护栏；检索结果正确性由 S4 快照把关）
  classify     60 篇分类总耗时（taxonomy，F-01/F-08 相关）
  cite         100 篇 × 1 样式引用渲染（F-12 写路径无关，但会被 core 改动影响）

纪律：每项跑 3 次取中位数；基线同样口径；比较时按"中位数比值"而不是单次。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "golden" / "round47" / "bench.json"
SUBSET_DOCS = 60
QUERIES = ["paged attention kv cache", "mixture of experts routing", "co-packaged optics",
           "silicon photonics microring", "all-to-all collective communication", "KV cache offload",
           "speculative decoding", "flash attention", "MoE load balancing", "tensor parallelism",
           "pipeline parallelism bubble", "RDMA congestion control", "optical interconnect 1.6T",
           "photonic integrated circuit", "LLM serving throughput", "inference batching",
           "quantization int8 fp8", "disaggregated prefill decode", "prefix caching",
           "graph neural network", "RLHF", "diffusion sampling", "tail latency", "zzz-none-qwerty"]
PAGE = ("ml.serving/serving-large-language-models-on-huawei-cloudmatrix384", 17)


def env() -> dict:
    e = dict(os.environ)
    e["PYTHONPATH"] = f"{ROOT}:{ROOT / '.pylibs'}"
    e["PYTHONDONTWRITEBYTECODE"] = "1"
    for k in ("ZJNOTE_DATA_DIR", "ZJNOTE_BLOCKS_CACHE", "ZJNOTE_META_GEOM"):
        e.pop(k, None)
    return e


def time_import_app() -> float:
    code = "import time;t=time.perf_counter();import zjnote.api.app;print(time.perf_counter()-t)"
    r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env(),
                       capture_output=True, text=True, timeout=300)
    return float((r.stdout or "0").strip().splitlines()[-1])


def inproc() -> dict:
    sys.path.insert(0, str(ROOT / ".pylibs"))
    sys.path.insert(0, str(ROOT))
    from zjnote.config import load_settings
    from zjnote.core import store
    s = load_settings()
    out = {}
    c = store.connect(s)
    docs = [(r[0], r[1] or "") for r in
            c.execute("select doc_id, title from documents order by doc_id").fetchall()]
    if len(docs) > SUBSET_DOCS:
        step = len(docs) / SUBSET_DOCS
        docs = [docs[int(i * step)] for i in range(SUBSET_DOCS)]

    from zjnote.ingest import taxonomy as TX
    t = time.perf_counter()
    for _did, title in docs:
        TX.classify(title=title)
    out["classify"] = time.perf_counter() - t

    from zjnote.core import cite as CT
    t = time.perf_counter()
    for did, _t in docs[:100]:
        try:
            CT.render_one(s, did)
        except Exception:                                        # noqa: BLE001
            pass
    out["cite"] = time.perf_counter() - t
    return out


def measure() -> dict:
    runs: dict[str, list[float]] = {"import_app": [], "classify": [], "cite": []}
    # 先预热一次（不计时）：9p 上第一次读 .pylibs / PDF 的数字与"热"状态差 20%+，
    # 不预热就等于把"页缓存状态"当成代码性能（第四十七轮批 4 实测踩过）。
    time_import_app()
    inproc()
    for _ in range(3):
        runs["import_app"].append(time_import_app())
        got = inproc()
        for k in ("classify", "cite"):
            runs[k].append(got[k])
    return {k: round(statistics.median(v), 4) for k, v in runs.items()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--take", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--tolerance", type=float, default=0.10)
    args = ap.parse_args(argv)
    now = measure()
    print("现在：", json.dumps(now, ensure_ascii=False))
    if args.take:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"基线已写入 {GOLDEN}")
        return 0
    if not args.check:
        ap.error("需要 --take 或 --check")
    base = json.loads(GOLDEN.read_text(encoding="utf-8"))
    bad = []
    for k, b in base.items():
        n = now[k]
        ratio = n / b if b else 1.0
        flag = "✗" if ratio > 1 + args.tolerance else "✓"
        print(f"{flag} {k:12s} 基线 {b:7.3f}s → 现在 {n:7.3f}s（×{ratio:.2f}）")
        if ratio > 1 + args.tolerance:
            bad.append(k)
    if bad:
        print(f"退化超阈值：{bad}")
        return 1
    print("性能护栏通过（≤ +10%）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
