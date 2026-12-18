#!/usr/bin/env python3
"""从已生成的综述里**彻底删除**「横向对比」块（v1.12.0，S1）。

背景：v1.11.0 把"维度 | 分布"空洞表裁剪成紧凑列表（`fix_survey_cmp_table.py`），
但用户 2026-11-01 裁决「做不好就不要做了，不要白费 token」——该块整块下线。
`survey/compile.py` 已不再生成；本脚本负责清理**存量**文件。

删除范围（按出现顺序，两种形态都清）：
  1) `| 维度 | 分布 |` 开头的 markdown 表（v1.10 及更早的形态）；
  2) `**横向对比**…` 标题 + 紧随的 `- 维度：取值×N` 列表 + `> 只列出有区分度…` 注（v1.11 形态）。

服务源是 `notes/surveys/history/<slug>/vNNN-*.md`（`survey_runs.path`），根目录同名文件
只是最新副本 —— 必须 rglob 全改，只改根目录不改变页面（E41 教训）。

用法：`python3 scripts/strip_survey_cmp_table.py --dry-run | --apply`
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
import sys
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SV = ROOT / "notes" / "surveys"
HEAD_TBL = "| 维度 | 分布 |"
HEAD_MD = "**横向对比**"
SEP = re.compile(r"^\|[-: ]+\|[-: ]+\|\s*$")
BULLET = re.compile(r"^-\s*(年份|发表渠道|主要主题)\s*[：:]")
NOTE = "> 只列出有区分度的维度"


def strip(md: str) -> tuple[str, bool]:
    lines = md.split("\n")
    out: list[str] = []
    i, changed = 0, False
    n = len(lines)
    while i < n:
        ln = lines[i]
        if ln.strip() == HEAD_TBL:                      # 形态 1：表格
            i += 1
            while i < n and lines[i].lstrip().startswith("|"):
                i += 1
            changed = True
            continue
        if ln.strip().startswith(HEAD_MD):              # 形态 2：小标题 + 列表 + 注
            i += 1
            while i < n and (not lines[i].strip() or lines[i].startswith(("|", "-", ">"))
                             or lines[i].strip().startswith("|")):
                if lines[i].strip() and not (lines[i].startswith(("-", ">", "|"))
                                             or BULLET.match(lines[i])):
                    break
                i += 1
            changed = True
            continue
        out.append(ln)
        i += 1
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)              # 删块后可能留下三连空行
    return text, changed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    _guard.gate_write("strip_survey_cmp_table", write=a.apply, allow_real=a.allow_real)
    files = sorted(p for p in SV.rglob("*.md") if p.is_file()) if SV.is_dir() else []
    n = 0
    for p in files:
        try:
            md = p.read_text(encoding="utf-8")
        except OSError:
            continue
        if HEAD_TBL not in md and HEAD_MD not in md:
            continue
        new, changed = strip(md)
        if not changed:
            continue
        n += 1
        print(("清理" if a.apply else "将清理"), p.relative_to(ROOT))
        if a.apply:
            p.write_text(new, encoding="utf-8")
    print(f"共 {n} 个文件（{'已应用' if a.apply else '干跑'}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
