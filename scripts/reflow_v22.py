#!/usr/bin/env python3
"""全库版面重抽（v1.27.0 v22 口径）——**逐篇子进程 + 硬超时 + 断点续跑**。

为什么不用 `zjnote index reflow --all`：它的 `ProcessPoolExecutor` 在少数"毒丸 PDF"上会死等
（实测 `optical-interconnect/w1e.3`、以及本次一次 5 分钟无进展：主进程卡在 `do_wait`、
`_extract_safe` 的 30s 硬超时没能回收子进程）。逐篇起子进程 + `subprocess` 硬超时，
保证"一篇卡住只丢一篇"，且进度落在本地日志里，随时可续。

用法：
  python3 scripts/reflow_v22.py [--workers 2] [--timeout 240] [--limit N] [--dry-run]

状态文件：data/qa/reflow_v22_state.txt
  · `ok <doc>` 已升到当前 LAYOUT_VERSION
  · `timeout <doc> <秒>` 超时（下次重试前 3 次即跳过并记入 data/qa/reflow-unparseable.json 候选）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import store               # noqa: E402
from zjnote.rag.index import LAYOUT_VERSION  # noqa: E402

STATE = ROOT / "data" / "qa" / "reflow_v22_state.txt"

CHILD = (
    "import sys;"
    "from zjnote.config import load_settings;"
    "from zjnote.rag.index import reflow_pages;"
    "s=load_settings(); r=reflow_pages(s, sys.argv[1]);"
    "print('pages', len(r.get('pages') or []), r.get('error',''))"
)


def todo(s) -> list[str]:
    conn = store.connect(s)
    try:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT doc_id FROM page_layout WHERE lv<? ORDER BY doc_id",
            (LAYOUT_VERSION,))]
    finally:
        conn.close()


def done_set() -> set[str]:
    if not STATE.is_file():
        return set()
    out = set()
    for line in STATE.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "ok":
            out.add(parts[1])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=240.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    s = load_settings()
    docs = todo(s)
    done = done_set()
    docs = [d for d in docs if d not in done]
    if args.limit:
        docs = docs[:args.limit]
    print(f"[reflow] 待抽 {len(docs)} 篇 · workers={args.workers} · timeout={args.timeout}s "
          f"· lv={LAYOUT_VERSION}", flush=True)
    if args.dry_run or not docs:
        return 0
    env = dict(os.environ, PYTHONPATH=f"{ROOT / '.pylibs'}:{ROOT}", ZJ_MIN_FREE_MB="600")
    t0 = time.time()
    n_ok = 0
    n_to = 0
    n_fail = 0
    lock = __import__("threading").Lock()

    def run_one(doc: str) -> None:
        nonlocal n_ok, n_to, n_fail
        st = time.time()
        try:
            r = subprocess.run([sys.executable, "-c", CHILD, doc], cwd=str(ROOT), env=env,
                               capture_output=True, text=True, timeout=args.timeout)
            dt = time.time() - st
            if r.returncode == 0:
                status, msg = "ok", (r.stdout or "").strip()[:120]
                n_ok += 1
            else:
                status, msg = "fail", (r.stderr or "").strip().splitlines()[-1][:160] if r.stderr else "?"
                n_fail += 1
        except subprocess.TimeoutExpired:
            dt = time.time() - st
            status, msg = "timeout", f"{dt:.0f}s"
            n_to += 1
        with lock:
            with STATE.open("a", encoding="utf-8") as f:
                f.write(f"{status} {doc} {msg}\n")
            total = n_ok + n_to + n_fail
            if total % 10 == 0 or status != "ok":
                el = time.time() - t0
                rate = total / el if el else 0
                eta = (len(docs) - total) / rate / 60 if rate else 0
                print(f"[reflow] {total}/{len(docs)} ok={n_ok} timeout={n_to} fail={n_fail} "
                      f"{rate * 60:.1f} 篇/min · ETA {eta:.0f} min · 最近 {status} {doc} {msg[:60]}",
                      flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        list(ex.map(run_one, docs))
    print(f"[reflow] 完成 ok={n_ok} timeout={n_to} fail={n_fail} 用时 {(time.time() - t0) / 60:.1f} min",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
