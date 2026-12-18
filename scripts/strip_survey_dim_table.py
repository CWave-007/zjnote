#!/usr/bin/env python3
"""删除综述里「年份 / 发表渠道 / 主要主题」那张表（v1.13.0，S1'/用户第 2 条）。

用户裁决（2026-11-02）："这张表要么删掉，看起来既没对齐，也没看到啥有价值的信息"。

**为什么上轮删了还剩**：v1.12 只删了 v1.11 生成器产出的「**横向对比**」列表形态，
而 v1.10 旧生成器留下的**表格形态**（无表头的三行 `| 年份 | … |`）从未被清理过，
且行间被插入了空行 —— markdown 表格本来就渲染不成表，所以页面上既不对齐也没信息。

本脚本做四件事（幂等）：
  1. 删掉 `| 年份 | …`、`| 发表渠道 | …`、`| 主要主题 | …` 三行；
  2. 删掉它们上面那条空表头 `|---|---|`（以及紧邻的多余 `| … |` 空行）；
  3. 删掉说明行「> 上表由代表论文的元数据统计得出…」与「> 只列出有区分度的维度…」；
  4. **压平连续空行**（≥3 个空行 → 1 个空行），恢复 markdown 段落间距。

范围：`notes/surveys/**/*.md`（含 `history/` —— 服务源在那里，E41 教训）。

用法：`python3 scripts/strip_survey_dim_table.py --dry-run | --apply`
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
DIM_ROW = re.compile(r"^\|\s*(年份|发表渠道|主要主题)\s*\|")
NOTE_LINE = re.compile(r"^>\s*(上表由代表论文的元数据统计得出|只列出有区分度的维度)")
HEAD_SEP = re.compile(r"^\|[-: ]+\|[-: ]+\|\s*$")


def strip(md: str) -> tuple[str, dict]:
    lines = md.split("\n")
    out: list[str] = []
    removed = {"dim_rows": 0, "notes": 0, "separators": 0}
    for ln in lines:
        s = ln.strip()
        if DIM_ROW.match(s):
            removed["dim_rows"] += 1
            continue
        if NOTE_LINE.match(s):
            removed["notes"] += 1
            continue
        if HEAD_SEP.match(s) and not any(x.strip().startswith("|") for x in out[-1:]):
            # 孤立的表分隔行（表头已删/从未有表头）——它出现在空行之后就是残渣
            removed["separators"] += 1
            continue
        out.append(ln)
    text = "\n".join(out)
    # 压平 3+ 连续空行 → 1 个空行（用户抱怨"看起来既没对齐"，其实是 MD 被空行打散）
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"\n\n(##+ )", r"\n\n\1", text)      # 标题前保留一个空行
    return text, removed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    _guard.gate_write("strip_survey_dim_table", write=a.apply, allow_real=a.allow_real)
    files = sorted(p for p in SV.rglob("*.md") if p.is_file()) if SV.is_dir() else []
    n_changed = 0
    tot = {"dim_rows": 0, "notes": 0, "separators": 0}
    for p in files:
        try:
            md = p.read_text(encoding="utf-8")
        except OSError:
            continue
        if not (DIM_ROW.search(md) or NOTE_LINE.search(md) or "\n\n\n" in md):
            continue
        new, removed = strip(md)
        if new == md:
            continue
        n_changed += 1
        for k in tot:
            tot[k] += removed[k]
        print(("清理" if a.apply else "将清理"), p.relative_to(ROOT),
              {k: v for k, v in removed.items() if v})
        if a.apply:
            p.write_text(new, encoding="utf-8")
    print(f"共 {n_changed} 个文件（{'已应用' if a.apply else '干跑'}）· "
          f"删表行 {tot['dim_rows']} · 删说明 {tot['notes']} · 删残渣分隔 {tot['separators']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
