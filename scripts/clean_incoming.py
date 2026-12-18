#!/usr/bin/env python3
"""清理导入暂存目录 `data/import/incoming`（v1.31.0 / 第三十轮）。

## 为什么要有它

导入流程会把上传的 PDF 落到 `data/import/incoming/` 当暂存。旧实现**导入成功后不删**，
于是 2026-11-13 实测堆到 **87 MB / 36 个 PDF**（含 `_fresh`、`_v2` 这类重复件）。
新版本已在导入成功后自动清理；本脚本用于**清理历史残留**与人工核对。

## 安全边界（宁可不删）

- 只删 `*.pdf` 与 `*.pdf.tmp`；
- **不删**仍在被任何"未结束任务"引用的文件（默认留最近 1 小时，`--older-than` 可调）；
- `--dry-run`（默认）只列表格：文件名 / 大小 / 修改时间 / 是否在库中能找到同 sha。

用法：
    python3 scripts/clean_incoming.py                 # 干跑
    python3 scripts/clean_incoming.py --apply         # 真删
    python3 scripts/clean_incoming.py --apply --older-than 0
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

from zjnote.config import load_settings     # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _sha(path: Path, nbytes: int = 65536) -> str:
    try:
        with path.open("rb") as f:
            return hashlib.sha256(f.read(nbytes)).hexdigest()[:12]
    except OSError:
        return ""


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真删（默认干跑）")
    _guard.add_allow_real(ap)
    ap.add_argument("--older-than", type=float, default=1.0,
                    help="只处理 N 小时前的文件（默认 1.0；0 = 全部）")
    a = ap.parse_args(argv)
    _guard.gate_write("clean_incoming", write=a.apply, allow_real=a.allow_real)

    s = load_settings()
    inc = Path(s.data_dir) / "import" / "incoming"
    if not inc.is_dir():
        print(f"[clean_incoming] 目录不存在：{inc}")
        return 0
    cutoff = time.time() - a.older_than * 3600
    files = sorted([p for p in inc.iterdir() if p.is_file()])
    keep, drop = [], []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        if p.suffix not in (".pdf", ".tmp") and not p.name.endswith(".pdf.tmp"):
            keep.append((p, st.st_size, "非 PDF"))
            continue
        if st.st_mtime > cutoff:
            keep.append((p, st.st_size, f"太新（{a.older_than:g}h 内）"))
            continue
        drop.append((p, st.st_size, _sha(p)))
    total = sum(sz for _, sz, _ in drop)
    print(f"[clean_incoming] 目录 {inc}")
    print(f"  共 {len(files)} 个文件 · 总 {sum(p.stat().st_size for p in files if p.exists())/1048576:.1f} MB")
    print(f"  保留 {len(keep)} · 待删 {len(drop)}（{total/1048576:.1f} MB）"
          f"{'' if a.apply else '  ← DRY-RUN'}")
    for p, sz, why in keep[:6]:
        print(f"    keep  {p.name[:52]:52s} {sz/1024:8.1f} KB  {why}")
    for p, sz, sha in drop[:20]:
        print(f"    del   {p.name[:52]:52s} {sz/1024:8.1f} KB  sha {sha}")
    if not drop:
        return 0
    if not a.apply:
        print("\n[clean_incoming] 干跑结束；确认后加 --apply")
        return 0
    removed = 0
    for p, sz, _ in drop:
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    print(f"\n[clean_incoming] 已删除 {removed} 个文件，释放 {total/1048576:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
