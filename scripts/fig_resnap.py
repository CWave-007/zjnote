#!/usr/bin/env python3
"""把已有图译 sidecar 的**热区框**吸附到 PDF 词框（v1.14.0 P2，零 LLM 成本）。

背景：VLM 给的是"大致框"，实测中位偏移 48px/1200px 页宽（用户报的"悬停 A 出 B"）。
PDF 文本层里本来就有这些标签的精确坐标——用文本匹配把热区对到真实词框上即可，
不需要重跑 OCR/翻译（也就是不花钱）。

规则：
  1. 对每条 text：在 region 内取词框，按"连续词串"做文本匹配（归一化后 ratio ≥0.82）；
  2. 命中 → `box_page` 换成词串并集，`snap="words"`；
  3. 纯标点/单符号无法匹配 → 保留 VLM 框但打 `snap="vlm"`；**纯破折号/项目符号**直接删（没有信息量）；
  4. 写回 sidecar（保持 `regions_sig` 不变，避免触发重跑 LLM）。

用法：python3 scripts/fig_resnap.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings  # noqa: E402
from zjnote.reading import figures as F  # noqa: E402

JUNK = re.compile(r"^[\s\-–—•·.,;:!?()\[\]{}/\\|_+=*&^%$#@~`'\"<>。，、；：！？（）【】]+$")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    s = load_settings()
    base = s.data_dir / "figures"
    if not base.exists():
        print("没有图译 sidecar 目录")
        return 0
    stats = {"files": 0, "regions": 0, "texts": 0, "snapped": 0, "dropped": 0, "no_words": 0}
    for f in sorted(base.rglob("*.zh.json")):
        doc = f.parent.name.replace("__", "/")
        m = re.match(r"p(\d+)\.", f.name)
        if not m:
            continue
        page = int(m.group(1))
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        changed = False
        for reg in d.get("regions") or []:
            stats["regions"] += 1
            words = F._words_in_region(s, doc, page, reg.get("rect") or
                                       {"x0": 0, "y0": 0, "x1": 1, "y1": 1})
            if not words:
                stats["no_words"] += 1
                continue
            texts = reg.get("texts") or []
            keep = []
            for t in texts:
                src = str(t.get("source") or "")
                if JUNK.match(src):
                    stats["dropped"] += 1
                    changed = True
                    continue
                keep.append(t)
            stats["texts"] += len(keep)
            n = F._snap_to_words(keep, words)
            stats["snapped"] += n
            if n:
                changed = True
            reg["texts"] = keep
            reg["snap_stats"] = {"words": len(words), "texts": len(keep), "snapped": n}
        if changed and not a.dry_run:
            f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        stats["files"] += 1
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
