#!/usr/bin/env python3
"""tag_preprints_nextphase.py —— 为钟算"未升级最终版"的 preprint meta 在 note.md
加一行"指向下阶段"标注（用户 2026-10-25 指令 3），勉励下阶段污渍处优劣：
继续用 --upgrade-pub / Crossref 查重发表版，别让该篇留在 preprint 终态。

- 目标：curr pub_type == "preprint" 且 id 不在 notes/reports/.upgrade_plan.json 中
  （即：升级零库的 220 篇 + 詨异状态下仍保留 preprint 者）。
- 插入位置:note.md 中「## 本次精读补充」标题之前一行（若无该块，插到文件末尾），
  子标题统一为：

    <!-- next-phase -->
    > ⏭️ 下阶段：本篇仍为 arXiv preprint；下阶段运行
    > `python3 scripts/fix_meta.py --upgrade-pub --apply` 复查是否已有
    > 期刊/会议版可升级，入库若升级为最终版须同步仪器。
- 幂等：文件中已有 `<!-- next-phase -->` 标记则跳过。

用法：python3 tag_preprints_nextphase.py --dry-run | --apply
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

import common
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

BASE = common.ROOT
NOTE_TAG = "<!-- next-phase -->"
BLOCK = (
    "\n" + NOTE_TAG + "\n"
    "> ⏭️ 下阶段：本篇仍为 arXiv preprint；下阶段运行\n"
    "> `python3 scripts/fix_meta.py --upgrade-pub --apply` 复查是否已有\n"
    "> 期刊/会议版可升级；若升级为最终发表版，须同步 `_sync.upgrade_pub`。\n"
)

def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    args = ap.parse_args()
    _guard.gate_write("tag_preprints_nextphase", write=args.apply, allow_real=args.allow_real)

    plan = json.load(open(str(BASE / "notes/reports/.upgrade_plan.json"), encoding="utf-8"))
    upgraded = {r["id"] for r in plan}
    targets, skipped = [], 0
    for mp in glob.glob(str(BASE / "papers/*/*/meta.json")):
        m = json.load(open(mp, encoding="utf-8"))
        if m.get("pub_type") != "preprint" or m.get("id") in upgraded:
            continue
        np_ = mp.replace("meta.json", "note.md")
        if not os.path.exists(np_):
            skipped += 1
            continue
        targets.append(np_)
    for np_ in sorted(targets):
        txt = open(np_, encoding="utf-8").read()
        if NOTE_TAG in txt:
            skipped += 1
            continue
        anchor = "## 本次精读补充"
        if anchor in txt:
            txt = txt.replace(anchor, BLOCK.strip("\n") + "\n\n" + anchor, 1)
        else:
            txt = txt.rstrip() + "\n" + BLOCK
        if args.apply:
            open(np_, "w", encoding="utf-8").write(txt)
    print(f"targets={len(targets)} skipped_exist_or_no_note={skipped} mode={'APPLY' if args.apply else 'DRY'}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
