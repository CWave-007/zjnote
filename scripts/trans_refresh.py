#!/usr/bin/env python3
"""trans_refresh.py —— **块口径变更后的译文刷新**（第四十四轮 A3/A4 收尾）。

## 为什么需要它

译文 sidecar（`data/translations/<doc>/p<N>.json`）是按**块**存的（`block_id` + `source`）。
本轮 A3（页首通栏带重排 + 跨栏续排合并）与 A4b/A4c（表行碎片/数值行改判 `table`）改变了
**块的边界与角色**，于是旧 sidecar 与当前块对不上：

* 读路径有 `translate.realign_with_blocks()` 做内容重对齐，用户不会看到明显错位；
* 但**门禁**（`qa reader` 的 G8 机构行翻译率）直接按 `block_id` 读 sidecar ⇒ 对不上就判红
  （实测 `math.optimization/2609.30914 p1` 的机构行翻译率 0%，重译该页后 100%）。

所以这是"存量尾巴"，必须在发布前清掉：**凡是块签名变了的页，重译一次**。

## 判据（保守，只刷真的不一致的页）

1. sidecar 的 `(block_id, source 前 40 字)` 序列 与 当前 `page_blocks()` 的**同序列**比较；
2. 允许"块角色变化但文本一致"（角色不进签名 —— 角色变化不该触发重译，节省 token）；
3. 只在**数量或内容**不一致时重译（`translate_and_save(force=True)`）。

## 用法

```bash
python3 scripts/trans_refresh.py --dry-run --limit 20   # 先看有多少页要刷
python3 scripts/trans_refresh.py --limit-docs 6         # 小批量验证
python3 scripts/trans_refresh.py                        # 全量（可断点：已刷的页签名会一致）
```
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

OUT = ROOT / "data" / "qa" / "round44" / "trans-refresh.json"


def _sig_sidecar(d: dict) -> list[tuple]:
    out = []
    for b in d.get("blocks") or []:
        out.append((str(b.get("block_id") or ""), (b.get("source") or "")[:40]))
    return out


def _sig_blocks(blocks: list[dict]) -> list[tuple]:
    out = []
    for b in blocks or []:
        if b.get("junk"):
            continue
        out.append((str(b.get("block_id") or ""), (b.get("text") or "")[:40]))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="块口径变更后的译文刷新")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少页")
    ap.add_argument("--limit-docs", type=int, default=0)
    a = ap.parse_args(argv)

    from zjnote.config import load_settings
    from zjnote.reading import layout as L

    s = load_settings()
    files = sorted(glob.glob(str(ROOT / "data" / "translations" / "*" / "p*.json")))
    docs: dict[str, list[Path]] = {}
    for f in files:
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception:
            continue
        doc = d.get("doc_id")
        if doc:
            docs.setdefault(doc, []).append(Path(f))
    items = sorted(docs.items())
    if a.limit_docs:
        items = items[:a.limit_docs]

    stale, fresh, errs, done = [], 0, [], 0
    t0 = time.perf_counter()
    for doc, paths in items:
        for p in paths:
            if a.limit and done >= a.limit:
                break
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                pg = int(d.get("page") or 0)
                if pg <= 0:
                    continue
                pb = L.page_blocks(s, doc, pg)
                cur = _sig_blocks(pb.get("blocks") or [])
                old = _sig_sidecar(d)
                if cur == old:
                    fresh += 1
                    continue
                stale.append({"doc": doc, "page": pg, "old": len(old), "cur": len(cur)})
                if a.dry_run:
                    continue
                from zjnote.llm.client import LLM
                from zjnote.reading import translate as T
                with LLM(s) as llm:
                    T.translate_and_save(s, llm, doc, pg, target=d.get("target") or "zh",
                                         force=True)
                done += 1
            except Exception as e:                                   # noqa: BLE001
                errs.append({"doc": doc, "page": p.name, "err": f"{type(e).__name__}: {str(e)[:120]}"})
        if a.limit and done >= a.limit:
            break
    rep = {"dry_run": a.dry_run, "docs": len(items), "fresh": fresh, "stale": len(stale),
           "retranslated": done, "errors": errs[:20],
           "items": stale[:200], "elapsed_s": round(time.perf_counter() - t0, 1),
           "at": time.strftime("%F %T")}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: rep[k] for k in ("dry_run", "docs", "fresh", "stale",
                                          "retranslated", "errors", "elapsed_s")},
                     ensure_ascii=False))
    print(f"→ {OUT}")
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())
