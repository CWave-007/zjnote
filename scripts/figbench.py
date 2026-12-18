#!/usr/bin/env python3
"""图卡度量基线 CLI（v1.25.0，S0）。薄壳：真正的实现在 `zjnote/qa/figbench.py`。

用法：
  python3 scripts/figbench.py --split dev                    # 只测 dev（74 篇已翻译）
  python3 scripts/figbench.py --split heldout                # 只测 held-out（未翻译，冷页会算版面）
  python3 scripts/figbench.py --split both --write-baseline  # 落基线 snapshot
  python3 scripts/figbench.py --split both --diff data/qa/figbench/baseline_v1240.json
参数：
  --split dev|heldout|both   语料
  --write-baseline           写 data/qa/figbench/baseline_<tag>.json（tag 默认 v1.24.0）
  --tag vX                   基线标签
  --diff PATH                与基线对比，输出指标差 + 卡片变动文档清单
  --max-pages N              每篇只扫前 N 页（调试）
  --heldout-n N              重新抽取 held-out 清单的篇数（默认沿用已冻结清单）
  --json PATH                把完整报告另存
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings              # noqa: E402
from zjnote.qa import figbench                      # noqa: E402


def main() -> int:
    split, tag, diff, out_json = "both", "v1.24.0", "", ""
    max_pages, heldout_n, docs_n = 0, 0, 0
    for a in sys.argv[1:]:
        if a.startswith("--split="):
            split = a.split("=", 1)[1]
        elif a.startswith("--tag="):
            tag = a.split("=", 1)[1]
        elif a.startswith("--diff="):
            diff = a.split("=", 1)[1]
        elif a.startswith("--json="):
            out_json = a.split("=", 1)[1]
        elif a.startswith("--max-pages="):
            max_pages = int(a.split("=", 1)[1])
        elif a.startswith("--heldout-n="):
            heldout_n = int(a.split("=", 1)[1])
        elif a.startswith("--docs="):
            docs_n = int(a.split("=", 1)[1])
        elif a.startswith("--write-baseline"):
            pass
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0

    s = load_settings()
    reports: dict[str, dict] = {}
    if split in ("dev", "both"):
        docs = figbench.dev_docs(s)
        if docs_n:
            docs = docs[:docs_n]
        print(f"[dev] {len(docs)} 篇已翻译论文", flush=True)
        reports["dev"] = figbench.measure(s, docs, label="dev", max_pages=max_pages)
    if split in ("heldout", "both"):
        if heldout_n:
            docs = figbench.pick_heldout(s, n=heldout_n)
            figbench.save_heldout(s, docs)
        else:
            docs = figbench.load_heldout(s)
        if docs_n:
            docs = docs[:docs_n]
        print(f"[heldout] {len(docs)} 篇未翻译论文（冻结清单）", flush=True)
        reports["heldout"] = figbench.measure(s, docs, label="heldout", max_pages=max_pages)

    print("\n| split | 语料 | 题注页 | 题注覆盖率 | 页级召回 | 卡数 | 孤儿卡率 | 重复卡率 | 文字占比p90 | 页耗时p50/p95 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in reports.values():
        print(figbench.fmt_table(r))
    for r in reports.values():
        print(f"\n[{r['split']}] 耗时 {r['elapsed_s']}s · 冷页 {r['runtime_ms']['cold_pages']} · "
              f"kind 分布 {json.dumps(r['kinds'], ensure_ascii=False)}")

    if "--write-baseline" in sys.argv:
        p = figbench.write_baseline(s, reports, tag)
        print(f"\n基线已写入 {p}")
    if diff:
        base = figbench.load_baseline(s, diff)
        for key, rep in reports.items():
            old = (base.get("reports") or {}).get(key)
            if not old:
                print(f"[diff] 基线里没有 {key} 段，跳过")
                continue
            d = figbench.diff_report(old, rep)
            print(f"\n=== diff {key} ===")
            for k, v in d["metrics"].items():
                arrow = "" if v["delta"] in (None, 0) else ("  ↑" if v["delta"] > 0 else "  ↓")
                print(f"  {k:<16} {v['before']} → {v['after']}{arrow}")
            print(f"  卡片数变化的文档 {len(d['cards_changed_docs'])} 篇："
                  f"{d['cards_changed_docs'][:8]}")
            print(f"  text_cov {d['text_cov']['before']} → {d['text_cov']['after']}")
    if out_json:
        Path(out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(out_json).write_text(json.dumps(reports, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
        print(f"完整报告：{out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
