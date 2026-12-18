"""ab_order_diff.py —— A/B 采集结果的**顺序 diff**（第四十五轮 B 族验收工具）。

## 为什么需要它

`reader_ab.py --compare` 的退化判据是"跨栏块/题注混入/表无结构/耗时"，这四把尺子对
**B 族（栏判定与 band 内重排）**不够用：B-3 的产出恰恰是"块顺序变了、块数也变了"，
只看计数分不清"句子接对了"还是"接错了"。所以顺序变化必须**逐页 diff 出文本**来看。

## 用法

```bash
python3 scripts/ab_order_diff.py --set golden            # 概览：kind 变化 / 块数变化 / 顺序变化页
python3 scripts/ab_order_diff.py --set golden --page 3   # 某一页的逐块 diff
python3 scripts/ab_order_diff.py --set golden --json out.json   # 落盘待视觉复核清单
```

前提：`reader_ab.py` 采集时已记录 `texts`（角色 + 前 70 字）。
"""
from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "qa" / "reader-ab"


def _load(which: str) -> dict:
    a = json.loads((OUT / f"{which}-old.json").read_text(encoding="utf-8"))["items"]
    b = json.loads((OUT / f"{which}-new.json").read_text(encoding="utf-8"))["items"]
    key = lambda x: (x["doc_id"], int(x["page"]))          # noqa: E731
    return {key(x): x for x in a}, {key(x): x for x in b}


def _sig(item: dict) -> list[str]:
    return [f"{t.get('role')}|{t.get('text')}" for t in (item.get("texts") or [])]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="golden")
    ap.add_argument("--page", type=int, default=0, help="只看这一页（0=概览）")
    ap.add_argument("--doc", default="", help="配合 --page 定位（留空则按页码取第一处）")
    ap.add_argument("--json", default="", help="把待复核清单写到该路径")
    a = ap.parse_args(argv)

    am, bm = _load(a.set)
    keys = sorted(set(am) & set(bm))
    kind_chg, cnt_chg, order_chg, missing = [], [], [], []
    for k in keys:
        o, n = am[k], bm[k]
        if "error" in o or "error" in n:
            missing.append({"doc_id": k[0], "page": k[1]})
            continue
        ko, kn = str(o.get("columns_kind")), str(n.get("columns_kind"))
        if ko != kn:
            kind_chg.append({"doc_id": k[0], "page": k[1], "kind": f"{ko}→{kn}"})
        if int(o.get("blocks") or 0) != int(n.get("blocks") or 0):
            cnt_chg.append({"doc_id": k[0], "page": k[1],
                            "blocks": f"{o.get('blocks')}→{n.get('blocks')}"})
        so, sn = _sig(o), _sig(n)
        if so != sn:
            order_chg.append({"doc_id": k[0], "page": k[1], "old": so, "new": sn})

    if a.page:
        cand = [((x["doc_id"], x["page"]), x) for x in order_chg
                if x["page"] == a.page and (not a.doc or a.doc in x["doc_id"])]
        if not cand:
            print(f"p{a.page}: 顺序无变化（或不在本次采集集里）")
            return 0
        for k, v in cand[:1]:
            print(f"=== {k[0]} p{k[1]}")
            for line in difflib.unified_diff(v["old"], v["new"], lineterm="",
                                             fromfile="old", tofile="new", n=2):
                print(line[:220])
        return 0

    print(f"== {a.set}: {len(keys)} 页 | kind 变化 {len(kind_chg)} | 块数变化 {len(cnt_chg)} | "
          f"顺序变化 {len(order_chg)} | 失败/跳过 {len(missing)}")
    if kind_chg:
        print("-- kind 变化（one→two 是预期；two→one 必须查）")
        for x in kind_chg[:20]:
            print(f"   {x['doc_id']} p{x['page']}  {x['kind']}")
    if cnt_chg:
        print("-- 块数变化（前 15）")
        for x in cnt_chg[:15]:
            print(f"   {x['doc_id']} p{x['page']}  {x['blocks']}")
    if order_chg:
        print("-- 顺序变化（前 15，逐页 diff 用 --page/--doc）")
        for x in order_chg[:15]:
            print(f"   {x['doc_id']} p{x['page']}  块 {len(x['old'])}→{len(x['new'])}")
    if a.json:
        Path(a.json).write_text(json.dumps(
            {"kind": kind_chg, "blocks": cnt_chg,
             "order": [{k: v for k, v in x.items() if k in ("doc_id", "page")} for x in order_chg],
             "skipped": missing}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
