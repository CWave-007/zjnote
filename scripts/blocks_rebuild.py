#!/usr/bin/env python3
"""块缓存全量预热/重建（v1.27.0 S1a，用户决策 1 的前置）。

为什么必须先做：`page_layout.blocks_json` 带签名（含 `_BLOCKS_CACHE_VERSION`）。
版本一升，全库块缓存**同时失效**，于是：
  · 每一页的首次读都要现算（~2.4 s/页）→ 阅读器首开变慢；
  · 更关键的是——**A/B 的"before"基线会建立在陈旧缓存上**（实测 2026-11-08：
    PipeDRAM p6 / SCORAS p4 / p11 的卡片几何在重算后变化，与新规则无关）。
所以任何几何层迭代之前，先把全库块缓存重算到现在这版代码，再拍基线。

用法：
  python3 scripts/blocks_rebuild.py --workers 3            # 全量（按裁图页集合，约 1400 页）
  python3 scripts/blocks_rebuild.py --workers 2 --limit 50 # 先跑一小批
进度：`data/qa/blocks_warm_v<bc>.txt`（`doc_id\tpage`），重跑自动跳过。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import layout as L          # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


_S = None


def _settings():
    """每个子进程各加载一次（spawn 起进程，不能靠父进程的全局量）。"""
    global _S
    if _S is None:
        _S = load_settings()
    return _S


def _one(item: tuple[str, int]):
    """子进程里跑一页：置空该页 blocks_json → 现算 → 读回确认（E105 教训：只清派生缓存）。"""
    doc, pg = item
    s = _settings()
    try:
        from zjnote.core import store as _store
        conn = _store.connect(s)
        conn.execute("UPDATE page_layout SET blocks_json=NULL WHERE doc_id=? AND page=?", (doc, pg))
        conn.commit()
        conn.close()
        pb = L.page_blocks(s, doc, pg)
        return item, "", len(pb.get("blocks") or [])
    except Exception as e:                                       # noqa: BLE001
        return item, f"{type(e).__name__}: {str(e)[:100]}", 0


def _bc() -> int:
    return int(getattr(L, "_BLOCKS_CACHE_VERSION", 0))


def tasks() -> list[tuple[str, int]]:
    pages: dict[str, set[int]] = {}
    for p in (ROOT / "data" / "figures").glob("*/p*_*.png"):
        m = re.match(r"p(\d+)_(\d+)\.png$", p.name)
        if not m:
            continue
        pages.setdefault(p.parent.name.replace("__", "/"), set()).add(int(m.group(1)))
    return sorted((d, pg) for d, pgs in pages.items() for pg in sorted(pgs))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--timeout", type=float, default=180.0)
    _guard.add_allow_real(ap)
    _guard.add_apply(ap)
    args = ap.parse_args()
    # P1-9b：默认 dry-run（只数出待重算页）；--apply 才重算落库，写真实库还要 --allow-real
    _guard.gate_write("blocks_rebuild", write=args.apply, allow_real=args.allow_real)
    s = load_settings()
    done_path = Path(s.data_dir) / "qa" / f"blocks_warm_v{_bc()}.txt"
    done: set[tuple[str, int]] = set()
    if done_path.is_file():
        for ln in done_path.read_text(encoding="utf-8").splitlines():
            if "\t" in ln:
                d, pg = ln.split("\t", 1)
                try:
                    done.add((d, int(pg)))
                except ValueError:
                    pass
    todo = [t for t in tasks() if t not in done]
    if args.limit:
        todo = todo[: args.limit]
    print(f"总页 {len(tasks())} / 已完成 {len(done)} / 本次 {len(todo)}（并发 {args.workers} · bc{_bc()}）",
          flush=True)
    if not args.apply:
        print(f"[dry-run] 将重算 {len(todo)} 页块缓存（并置空 blocks_json）→ 不落盘；"
              f"加 --apply 才写库（写真实库还要 --allow-real）", flush=True)
        return 0
    if not todo:
        print(json.dumps({"remaining": 0}, ensure_ascii=False))
        return 0
    t0 = time.time()
    ok = err = 0

    # **子进程逐页**（不是进程池）：`page_blocks` 是纯 Python CPU 密集，线程池被 GIL 串行化
    # （实测 3 线程 ~4 页/分）；而 `ProcessPoolExecutor` 在本机跑十几页后 worker 会集体消失、
    # 主进程卡在 `futex_do_wait`（`max_tasks_per_child` 回收 + spawn 的已知坑）。
    # 逐页 `subprocess` + 硬超时最稳：一页卡住只丢一页，父进程线程只等 subprocess（不受 GIL 影响）。
    _CHILD = (
        "import sys;"
        "sys.path.insert(0, %r); sys.path.insert(0, %r);"
        "from zjnote.config import load_settings;"
        "from zjnote.core import store as S;"
        "from zjnote.reading import layout as L;"
        "s=load_settings(); c=S.connect(s);"
        "c.execute('UPDATE page_layout SET blocks_json=NULL WHERE doc_id=? AND page=?',"
        " (sys.argv[1], int(sys.argv[2]))); c.commit(); c.close();"
        "pb=L.page_blocks(s, sys.argv[1], int(sys.argv[2]));"
        "print(len(pb.get('blocks') or []))"
    ) % (str(ROOT / ".pylibs"), str(ROOT))
    _env = dict(os.environ, PYTHONPATH=f"{ROOT / '.pylibs'}:{ROOT}", ZJ_MIN_FREE_MB="600")

    def _via_subprocess(item: tuple[str, int]) -> tuple[tuple[str, int], str, int]:
        doc, pg = item
        try:
            r = subprocess.run([sys.executable, "-c", _CHILD, doc, str(pg)], cwd=str(ROOT),
                               env=_env, capture_output=True, text=True, timeout=args.timeout)
            if r.returncode == 0:
                return item, "", int((r.stdout or "0").strip().splitlines()[-1] or 0)
            tail = (r.stderr or "").strip().splitlines()
            return item, (tail[-1][:120] if tail else f"rc={r.returncode}"), 0
        except subprocess.TimeoutExpired:
            return item, f"超时 >{args.timeout}s", 0

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(_via_subprocess, t): t for t in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            item, e, n = fut.result()
            if e:
                err += 1
                print(f"  ✗ {item[0]} p{item[1]}: {e}", flush=True)
            else:
                ok += 1
                with done_path.open("a", encoding="utf-8") as f:
                    f.write(f"{item[0]}\t{item[1]}\n")
            if i % 10 == 0:
                print(f"  [{time.strftime('%H:%M:%S')}] {i}/{len(todo)} ok={ok} err={err} "
                      f"({round(time.time() - t0)}s)", flush=True)
    print(json.dumps({"total": len(todo), "ok": ok, "err": err,
                      "seconds": round(time.time() - t0, 1)}, ensure_ascii=False))
    return 0 if err == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
