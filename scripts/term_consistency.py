#!/usr/bin/env python3
"""术语一致性与"首次解释"度量（v1.33.0 / 第三十二轮·D）——**零模型调用**。

## 量什么（全部读已落盘的文件）

1. **指令级（硬）**：由 `docterms.doc_report()` 给出
   —— 每个术语在**整篇**被指令"首现解释"恰好 1 次（`instructed_dup` 为空）、
   已翻译页里的术语都被指令过（`instructed_not_done` 为空）。
2. **渲染级（软）**：译文里真的写成 `译名（…）` 的术语数（模型不总听话，这是观察指标）。
3. **疑似多译**：某术语的 `zh` 在整篇译文里一次都没出现、但它的前两字出现了
   （宽松命中）→ 说明同一术语在别处被换成了另一种写法。

## 用法

    python3 scripts/term_consistency.py --docs 5
    python3 scripts/term_consistency.py --doc ml.training/2509.05258

> ⚠️ 侧车文件名是 `data/translations/<domain>__<pid>/p<n>.json`（**没有** `.zh` 后缀）。
> v1.33.0 修：上一版按 `p*.zh.json` 去找，永远命中 0 页，于是每篇都显示"没有已落盘译文"。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import docterms as DT       # noqa: E402


def check_doc(settings, doc_id: str) -> dict:
    data = DT.load(settings, doc_id) or {}
    terms = data.get("terms") or {}
    rep = DT.doc_report(settings, doc_id)
    row = {"doc_id": doc_id, "terms": len(terms), "pages": rep["pages"],
           "located": rep["located"], "instructed": rep["instructed"],
           "rendered": rep["rendered"], "mixed": [],
           "instructed_dup": rep["instructed_dup"],
           "instructed_not_done": rep["instructed_not_done"],
           "located_missing": rep["located_missing"]}
    if not terms:
        row["skip"] = "没有术语表（未建模或已关闭）"
        return row
    if not rep["pages"]:
        row["skip"] = "没有已落盘译文"
        return row
    # 疑似多译：zh 一次都没出现、但前两字出现（说明换了写法）
    safe = doc_id.replace("/", "__")
    text = []
    for f in sorted((Path(settings.data_dir) / "translations" / safe).glob("p*.json")):
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        text += [str(b.get("target") or "") for b in payload.get("blocks") or []]
    body = "\n".join(text)
    for t, v in terms.items():
        zh = str((v or {}).get("zh") or "")
        if len(zh) < 2:
            continue
        if zh not in body and zh[:2] in body:
            row["mixed"].append({"term": t, "zh": zh})
    return row


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default="", help="只量这一篇")
    ap.add_argument("--docs", type=int, default=5, help="最多量几篇（默认 5）")
    a = ap.parse_args(argv)
    s = load_settings()
    root = Path(s.data_dir) / "glossary"
    files = sorted(root.glob("*.json")) if root.is_dir() else []
    docs = [f.stem.replace("__", "/") for f in files]
    if a.doc:
        docs = [a.doc]
    docs = docs[: max(1, a.docs)]
    if not docs:
        print("[term] 还没有任何文档术语表（先在设置里开启「术语表增强翻译」并翻译一篇）")
        return 0
    rows = [check_doc(s, d) for d in docs]
    print(f"{'doc':44s} {'页':>3s} {'术语':>4s} {'定位':>4s} {'已指令':>5s} {'渲染':>4s}"
          f" {'重指':>4s} {'漏指':>4s} {'多译':>4s}")
    for r in rows:
        print(f"{r['doc_id'][:44]:44s} {r['pages']:3d} {r['terms']:4d} {r['located']:4d}"
              f" {r['instructed']:5d} {r['rendered']:4d} {len(r['instructed_dup']):4d}"
              f" {len(r['instructed_not_done']):4d} {len(r['mixed']):4d}")
    dup = sum(len(r["instructed_dup"]) for r in rows)
    miss = sum(len(r["instructed_not_done"]) for r in rows)
    mixed = sum(len(r["mixed"]) for r in rows)
    print(f"\n合计：重指 {dup} · 漏指 {miss} · 疑似多译 {mixed}")
    for r in rows:
        if r.get("skip"):
            print(f"  - {r['doc_id']}: {r['skip']}")
        elif r["instructed_dup"]:
            print(f"  ! {r['doc_id']} 重指：{r['instructed_dup'][:5]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
