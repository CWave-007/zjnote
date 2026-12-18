#!/usr/bin/env python3
"""引用键去重迁移（v1.28.0，R27-⑪；用户 2026-11-10 决策 D3 = 自动加 6 位哈希后缀迁移）。

## 为什么必须做

`slices.load_papers()` 的引用键规则是"能当 bibkey 就用 bibkey，否则 `domain/id`"，
**只校验字符集与长度，不校验唯一性**。实测全库 3 组撞键、6 篇文档：

| 键 | 文档 |
|---|---|
| `huang2026deepseek` | `ml.agent/2609.22978`（DSec）、`ml.serving/2609.15627`（V4-Flash on AMD） |
| `li2026the` | `ml.moe/2608.08650`（MoE 演进）、`ml.serving/2609.27746`（KV Cache Working Set） |
| `liu2026one` | `optics.coherent/m2e.4`、`optics.transmission/2610.02235` |

后果（都在用户现场发生过）：
1. **大纲兜底分组必然校验失败**：同一组里出现同一个 key 两次 →
   `论文 huang2026deepseek 同时出现在「近期进展（>2025）」与「近期进展（>2025）」`（自相矛盾的报错）。
2. **正文引用不可判定**：`[[@huang2026deepseek]]` 到底指哪一篇？与"引用必须可溯源"的红线冲突。
3. `set(ckey)` 让 755 篇变成 753 个唯一键 → 切片篇数与基线篇数对不上，红黄绿点算不准。

## 规则（确定性，与扫描顺序无关）

* 每组撞键里，**doc_id 字典序最小的那篇保留原键**（谁都不会因为换机器/换扫描顺序而变）；
* 其余各篇追加 `-<sha1(doc_id)[:6]>`，例如 `huang2026deepseek-8f3a1c`；
* 同时改写该篇 `meta.json` 的 `bibkey`（`slices.load_papers` 与 `cite.render_one` 都读它）；
* **不改写历史综述正文**：`notes/surveys/history/**` 是不可变快照，改写等于篡改审计记录；
  旧引用继续解析到"保留原键"的那一篇，并在报告里列出受影响的文件（人工判断即可）。

## 用法

    python3 scripts/ckey_dedupe.py            # 干跑：只打印将要做什么
    python3 scripts/ckey_dedupe.py --apply     # 真正执行（先备份）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.core import files as F              # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

_BIBKEY_OK = re.compile(r"[A-Za-z0-9._/-]{1,64}")


def suffix_for(doc_id: str) -> str:
    return hashlib.sha1(doc_id.encode()).hexdigest()[:6]


def scan(settings) -> list[dict]:
    rows = []
    for domain, pdir, meta in F.iter_documents(settings):
        bibkey = str(meta.get("bibkey") or "").strip()
        doc_id = F.doc_id(domain, pdir.name)
        ckey = bibkey if _BIBKEY_OK.fullmatch(bibkey) else f"{domain}/{pdir.name}"
        rows.append({"doc_id": doc_id, "bibkey": bibkey, "ckey": ckey,
                     "meta_path": str(pdir / "meta.json"),
                     "title": str(meta.get("title") or "")[:70]})
    return rows


def plan(rows: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["ckey"]].append(r)
    changes = []
    for ckey, items in groups.items():
        if len(items) < 2:
            continue
        items = sorted(items, key=lambda x: x["doc_id"])
        for it in items[1:]:
            changes.append({"doc_id": it["doc_id"], "old": it["bibkey"],
                            "new": f"{it['bibkey']}-{suffix_for(it['doc_id'])}",
                            "meta_path": it["meta_path"], "title": it["title"],
                            "kept": items[0]["doc_id"]})
    return changes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正改写 meta.json（默认干跑）")
    _guard.add_allow_real(ap)
    ap.add_argument("--backup", default="", help="备份路径（默认 data/qa/ckey_dedupe_backup_<ts>.json）")
    a = ap.parse_args()
    _guard.gate_write("ckey_dedupe", write=a.apply, allow_real=a.allow_real)
    s = load_settings()
    rows = scan(s)
    print(f"[scan] {len(rows)} 篇文档 · 唯一 ckey {len({r['ckey'] for r in rows})} 个")
    changes = plan(rows)
    if not changes:
        print("[ok] 没有撞键，无需迁移")
        return 0
    print(f"[plan] {len(changes)} 篇需要加后缀：")
    for c in changes:
        print(f"  {c['doc_id']:34} {c['old']:22} -> {c['new']:30} （原键留给 {c['kept']}）")
        print(f"       {c['title']}")
    # 列出受影响的综述文件（只报告，不改写）
    affected = set()
    for c in changes:
        for p in sorted(ROOT.glob("notes/surveys/**/*.md")) + sorted(ROOT.glob("notes/surveys/**/*.json")):
            try:
                if c["old"] in p.read_text(encoding="utf-8", errors="ignore"):
                    affected.add(str(p.relative_to(ROOT)))
            except OSError:
                continue
    if affected:
        print(f"[report] {len(affected)} 个历史综述文件引用了这些键（不改写，仅提示）：")
        for f in sorted(affected)[:12]:
            print("   ·", f)
        if len(affected) > 12:
            print(f"   · … 其余 {len(affected) - 12} 个")
    if not a.apply:
        print("\n[dry-run] 未改动任何文件；确认后加 --apply 执行")
        return 0
    bpath = Path(a.backup) if a.backup else ROOT / "data" / "qa" / f"ckey_dedupe_backup_{time.strftime('%Y%m%dT%H%M%S')}.json"
    bpath.parent.mkdir(parents=True, exist_ok=True)
    bpath.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "changes": changes, "affected_surveys": sorted(affected)},
                                ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[backup] {bpath.relative_to(ROOT)}")
    done = 0
    for c in changes:
        mp = Path(c["meta_path"])
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as e:                                  # noqa: BLE001
            print(f"  !! 读取失败 {mp}: {e}")
            continue
        meta["bibkey"] = c["new"]
        meta.setdefault("metadata", {})
        F.atomic_write_json(mp, meta)
        done += 1
    print(f"[apply] 已改写 {done}/{len(changes)} 篇的 meta.json")
    after = scan(s)
    print(f"[verify] 迁移后：{len(after)} 篇 · 唯一 ckey {len({r['ckey'] for r in after})} 个"
          f"（应相等）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
