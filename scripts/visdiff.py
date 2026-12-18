#!/usr/bin/env python3
"""像素级视觉量测（v1.9.0 W3）：不信"元素宽度"，只看**墨迹**。

为什么重写：上一轮用 `article 元素宽度 == wrap 宽度` 判"综述铺满"，元素是满宽的，
但正文列被 `max-width:76ch` 卡在 828px —— 宽屏右侧 42%–68% 是空白，指标却全绿。

指标：
  ink_right      正文区每行最右墨迹像素的中位数（判"铺满"）
  blank_run      连续 ≥120px 的纯背景竖条数量（阈值 0）
  ink_ratio      正文区墨迹像素占比（判"内容密度"）
用法：
  python3 scripts/visdiff.py survey reader:dc-network%2F2609.30914:7
  python3 scripts/visdiff.py --widths 1440,1920 survey
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".pylibs"))

from zjnote.qa import render as _render      # noqa: E402
from zjnote.qa.vis import measure_view       # noqa: E402


def run_one(url_hash: str, tag: str, width: int) -> dict:
    m = measure_view(url_hash, tag=tag, width=width)
    return m


def main(argv):
    widths = [1440, 1920, 2560]
    specs = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--widths" and i + 1 < len(argv):
            widths = [int(x) for x in argv[i + 1].split(",")]
            i += 2
            continue
        if not a.startswith("--"):
            specs.append(a)
        i += 1
    specs = specs or ["survey"]
    rows = []
    for spec in specs:
        parts = spec.split(":")
        view = parts[0]
        if view == "survey":
            url, tag = "#survey", "sv"
        elif view == "reader" and len(parts) >= 3:
            url, tag = f"#reader?doc={parts[1]}&page={parts[2]}", f"rd-{parts[2]}"
        else:
            print(f"跳过未知视图：{spec}")
            continue
        for width in widths:
            m = run_one(url, tag, width)
            m["view"] = spec
            rows.append(m)
            if m.get("error"):
                print(f"{spec:<34} w={width:<5} 失败：{m['error']}")
                continue
            print(f"{spec:<34} w={m['width']:<5} 墨迹右边界={m['ink_right']:<5} "
                  f"正文右边界={m['article_x1']:<5} 右侧空白={m['right_blank_px']}px"
                  f"({m['right_blank_pct']}%) 空白列={m['blank_cols']} 墨迹率={m['ink_ratio']}")
    out = Path("notes/reports") / f"vis_{time.strftime('%Y-%m-%d')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("JSON:", out)


if __name__ == "__main__":
    main(sys.argv[1:])
