#!/usr/bin/env python3
"""backfill_bibkey.py —— 为所有缺 bibkey 的 meta.json 批量回填本地稳定 bibkey。

策略（零编造优先）：
  1) bibkey 非空 → 保留；
  2) 否则用 fetch_meta.make_bibkey(authors, year, title) 生成确定 slug；
  3) 生成冲突时按 -a/-b/-c… 后缀去重；
  4) 同步重写 ref.bib（若 bibkey 变化，目录中已有 ref.bib 也重写）。

用法：
  python3 backfill_bibkey.py               # 全库回填
  python3 backfill_bibkey.py --dry-run     # 只检查不写盘
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import common
from fetch_meta import make_bibkey, to_bibtex

# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="只检查不写盘（默认行为）")
    _guard.add_apply(p)
    _guard.add_allow_real(p)
    args = p.parse_args(argv)
    # P1-9b：改为**默认 dry-run**（旧版本默认写盘）；--apply 才写，写真实库还要 --allow-real
    apply_ = _guard.resolve_write(args)
    _guard.gate_write("backfill_bibkey", write=apply_, allow_real=args.allow_real)

    # 先收集全库已有 bibkey / title 构造候选键
    entries: list[tuple[Path, dict]] = []
    used: dict[str, list[Path]] = defaultdict(list)
    for _, pdir, meta in common.iter_papers():
        entries.append((pdir, meta))
        bk = meta.get("bibkey")
        if bk:
            used[bk].append(pdir)

    written = 0
    # 第一遍：为无 bibkey 的生成候选
    for pdir, meta in entries:
        if meta.get("bibkey"):
            continue
        authors = meta.get("authors", []) or []
        year = meta.get("year", 0) or 0
        title = meta.get("title", "")
        base = make_bibkey(authors, year, title)
        key = base
        suffix = ord("a")
        while key in used:
            key = f"{base}{chr(suffix)}"
            suffix += 1
        used[key].append(pdir)
        meta["bibkey"] = key
        if apply_:
            common.save_json(pdir / "meta.json", meta)
            (pdir / "ref.bib").write_text(to_bibtex(meta) + "\n", encoding="utf-8")
        written += 1

    # 报告重复 bibkey（多论文同 key 属正常但有提示）
    dups = {k: v for k, v in used.items() if len(v) > 1}
    if dups:
        print(f"[warn] 存在 {len(dups)} 个 bibkey 共享（同 key 多篇，均指向同文献属正常）")
        for k, paths in list(dups.items())[:5]:
            print(f"  {k}: {len(paths)} 个目录")

    print(f"完成：回填 {written} 个 bibkey（apply={apply_}；dry-run 不写盘）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
