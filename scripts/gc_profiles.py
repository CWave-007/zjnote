#!/usr/bin/env python3
"""分批清理无头 Chrome 的探针 profile 目录（`/mnt/e` 上 drvfs 的 I/O 杀手）。

为什么不能直接 `rm -rf .work/prof-*`：每个 profile 有数千个小文件，drvfs 上是逐文件同步，
一次性删 388 个目录会把整机 load 拉到 170（2026-10-31 实测，差点又拖崩 WSL）。
本脚本一次只删 N 个目录，删完 sleep 一会儿，随时可 Ctrl-C。

用法：
  python3 scripts/gc_profiles.py --dry-run          # 只数个数
  python3 scripts/gc_profiles.py --batch 5 --sleep 2
"""
from __future__ import annotations

import argparse
import shutil
import time
from pathlib import Path

WORK = Path(__file__).resolve().parent.parent / ".work"
PATTERNS = ("prof-*", "prof-probe-*", "cdp-prof-*")


def targets() -> list[Path]:
    out: list[Path] = []
    for pat in PATTERNS:
        out.extend(p for p in WORK.glob(pat) if p.is_dir())
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=5, help="每批删几个目录")
    ap.add_argument("--sleep", type=float, default=2.0, help="批间休眠秒数")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    todo = targets()
    print(f"待清理 profile 目录 {len(todo)} 个")
    if a.dry_run or not todo:
        return 0
    for i in range(0, len(todo), a.batch):
        for d in todo[i:i + a.batch]:
            shutil.rmtree(d, ignore_errors=True)
        print(f"  {min(i + a.batch, len(todo))}/{len(todo)}")
        time.sleep(a.sleep)
    print("完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
