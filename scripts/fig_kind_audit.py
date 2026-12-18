#!/usr/bin/env python3
"""图内文字类型审计（P2，v1.29.0）。

## 用途

`classify_text_kind()` 把每条图内文字定性为 `prose/term/symbol/code/math`，
`prose` 是**唯一**计入"该翻未翻"的类型。分类一旦有偏，用户看到的口径就是错的
（把该翻的说成"无需翻译"，或反过来）。所以它必须**可审计**：

* 全库/点名文档的 kind 分布；
* 所有 `prose` 但**没有中文译文**的条目（= 待补译候选）逐条列出；
* `--tsv` 落一份可人工核对的清单。

    python3 scripts/fig_kind_audit.py                      # 点名 4 篇
    python3 scripts/fig_kind_audit.py --docs math.optimization/2609.30914
    python3 scripts/fig_kind_audit.py --tsv data/diag/fig_kind_audit.tsv --all
"""
from __future__ import annotations

import os
os.environ.setdefault("ZJNOTE_BLOCKS_CACHE_WRITE", "0")

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

NAMED = ["math.optimization/2609.30914", "ml.efficiency/2609.30998",
         "ml.hardware/2609.36111", "ml.efficiency/2607.06202"]


def main() -> int:
    from zjnote.config import load_settings
    from zjnote.reading.figures import classify_text_kind, has_cjk

    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default=",".join(NAMED))
    ap.add_argument("--all", action="store_true", help="扫 data/figures 下全部侧车")
    ap.add_argument("--tsv", default="")
    ap.add_argument("--show-prose", action="store_true", default=True)
    a = ap.parse_args()
    s = load_settings()

    if a.all:
        dirs = sorted(p for p in (s.data_dir / "figures").glob("*__*") if p.is_dir())
    else:
        dirs = [s.data_dir / "figures" / d.replace("/", "__")
                for d in (x.strip() for x in a.docs.split(",")) if d.strip()]

    dist: dict[str, int] = {}
    missing: list[tuple] = []
    rows: list[str] = ["doc\tpage\tregion\tkind\tsource\ttarget"]
    n_pages = 0
    for d in dirs:
        if not d.is_dir():
            continue
        doc = d.name.replace("__", "/", 1)
        for f in sorted(d.glob("p*.zh.json")):
            try:
                j = json.loads(f.read_text(encoding="utf-8"))
            except Exception:                                  # noqa: BLE001
                continue
            n_pages += 1
            for r in j.get("regions") or []:
                for t in r.get("texts") or []:
                    src = str(t.get("source") or "")
                    tgt = str(t.get("target") or "")
                    k = classify_text_kind(src)
                    dist[k] = dist.get(k, 0) + 1
                    rows.append(f"{doc}\t{j.get('page')}\t{r.get('region_id')}\t{k}\t"
                                f"{src[:120]}\t{tgt[:120]}")
                    if k == "prose" and not has_cjk(tgt):
                        missing.append((doc.split("/")[-1], j.get("page"),
                                        r.get("region_id"), src[:80], tgt[:40],
                                        str(t.get("snap") or "")))

    total = sum(dist.values())
    print(f"[pages] {n_pages} · [texts] {total}")
    print("[kind 分布] " + " · ".join(f"{k} {v} ({v / max(1, total):.1%})"
                                     for k, v in sorted(dist.items(), key=lambda kv: -kv[1])))
    print(f"[待补译候选（prose 且无中文）] {len(missing)} 条")
    if a.show_prose:
        for m in missing:
            print(f"   {m[0]} p{m[1]} {m[2]} snap={m[5]:9s} {m[3]!r}")
    if a.tsv:
        p = ROOT / a.tsv
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")
        print(f"[tsv] {p.relative_to(ROOT)}（{len(rows) - 1} 行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
