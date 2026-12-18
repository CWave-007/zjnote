#!/usr/bin/env python3
"""图内长句审计（v1.20.0，R19-①）：**长句不许被拆成碎片**。

用户原话："图片内一句长句会被拆分成多个短句/词…同一行的长句不能离谱拆分，会让可读性下降"。
判据（对着 sidecar 真实数据量，不看算法自述）：
  · 对每条"整句"（规范化后 ≥14 字符且 ≥3 词）：若在同一条线上还有 ≥2 条**子串碎片**，
    且碎片合计长度 ≥ 整句 40%，判定为"被拆"；
  · 同时统计 `merged_from`（已被合并掉的碎片数）与 `container`（真容器数）。

用法：
  python3 scripts/audit_figsentence.py                 # 全库审计（只读）
  python3 scripts/audit_figsentence.py --json out.json # 明细落盘
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.reading import figures as F      # noqa: E402
from zjnote.reading import labels as L       # noqa: E402


def scan(settings) -> dict:
    figs = Path(settings.data_dir) / "figures"
    out = {"sidecars": 0, "stale": 0, "texts": 0, "sentences": 0, "split_sentences": 0,
           "merged_from": 0, "containers": 0, "untranslated": 0, "offenders": []}
    for f in sorted(figs.glob("*/p*.zh.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        out["sidecars"] += 1
        if int(d.get("snap_version") or 0) != int(F._SNAP_VERSION):
            out["stale"] += 1
            continue
        for r in d.get("regions") or []:
            ts = r.get("texts") or []
            out["texts"] += len(ts)
            boxes = [t.get("box_page") or [] for t in ts]
            for i, t in enumerate(ts):
                raw = str(t.get("source") or "")
                src = L._norm(raw)
                if len(src) < 14 or len(raw.split()) < 3:   # 词数必须按**原文**数（_norm 去掉所有空白）
                    continue
                out["sentences"] += 1
                if t.get("merged_from"):
                    out["merged_from"] += int(t["merged_from"])
                if t.get("container"):
                    out["containers"] += 1
                if not str(t.get("target") or "").strip():
                    out["untranslated"] += 1
                lb = boxes[i]
                if len(lb) != 4:
                    continue
                ly = (lb[1] + lb[3]) / 2
                frags = 0
                flen = 0
                for j, o in enumerate(ts):
                    if i == j:
                        continue
                    ob = boxes[j]
                    if len(ob) != 4:
                        continue
                    if abs((ob[1] + ob[3]) / 2 - ly) > 0.006:
                        continue
                    ot = L._norm(str(o.get("source") or ""))
                    if ot and ot != src and ot in src:
                        frags += 1
                        flen += len(ot)
                if frags >= 2 and flen >= 0.4 * len(src):
                    out["split_sentences"] += 1
                    if len(out["offenders"]) < 40:
                        out["offenders"].append({
                            "doc": d.get("doc_id") or f.parent.name.replace("__", "/"),
                            "page": d.get("page"), "region": r.get("region_id"),
                            "sentence": src[:60], "frags": frags})
    # 判定：**拆分为 0** 是硬指标（用户明确要求）；未译长句按比例 ≤1% 容忍
    # （剩下的多是 OCR 把杂讯拼成的伪长句，重译也拿不到有意义译文，且 T5/W39 另有覆盖率门）。
    out["untranslated_ratio"] = round(out["untranslated"] / max(1, out["sentences"]), 4)
    out["pass"] = out["split_sentences"] == 0 and out["untranslated_ratio"] <= 0.01
    return out


def main() -> int:
    s = load_settings()
    res = scan(s)
    for a in sys.argv:
        if a.startswith("--json"):
            Path(sys.argv[sys.argv.index(a) + 1]).write_text(
                json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "offenders"}, ensure_ascii=False))
    for o in res["offenders"][:10]:
        print(f"  拆分: {o['doc']} p{o['page']} {o['region']} 碎片 {o['frags']} ← {o['sentence']!r}")
    print("PASS" if res["pass"] else "FAIL")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
