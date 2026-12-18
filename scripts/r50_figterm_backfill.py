#!/usr/bin/env python3
"""R50-B5 图内术语译名**确定性回填**（无 LLM 调用）：修 G-TERMS-FIG 存量/迁移后仍保留缩写的图页。

机制：`figures._enforce_glossary_terms()`（产品同源函数）对每个图区的 texts 做整词替换；
只改 `target` 字串，不动几何/识别/可译判定。默认 dry-run，`--apply` 前先备份侧车并落审计。

用法：python3 scripts/r50_figterm_backfill.py [--apply]
"""
from __future__ import annotations
import argparse, json, shutil, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.config import load_settings                    # noqa: E402
from zjnote.reading import figures                          # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true",
                    help="真库写入保护：apply 必须显式带上（脚本审计 R48 规则）")
    a = ap.parse_args()
    if a.apply and not getattr(a, "allow_real", False):
        print("拒绝：--apply 需要同时给 --allow-real（真库写入保护）", file=sys.stderr)
        return 2
    dry = not a.apply
    s = load_settings()
    data = Path(s.data_dir)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    audit = Path(s.data_dir) / "audit" / f"figterm-backfill-{stamp}.jsonl"
    backup = Path(".work/r50/backup-figure-backfill") / stamp
    docs = pages = hits_total = 0
    fh = None
    if not dry:
        audit.parent.mkdir(parents=True, exist_ok=True)
        fh = audit.open("a", encoding="utf-8")
    for g in sorted((data / "glossary").glob("*.json")):
        if "__" not in g.stem:
            continue
        doc = g.stem.replace("__", "/", 1)
        terms = figures._doc_glossary_terms(s, doc)
        if not terms:
            continue
        fbase = data / "figures" / doc.replace("/", "__")
        touched = 0
        for side in sorted(fbase.glob("p*.zh.json")):
            try:
                d = json.loads(side.read_text(encoding="utf-8"))
            except Exception:                                   # noqa: BLE001
                continue
            page_hits = 0
            for reg in d.get("regions") or []:
                texts = reg.get("texts") or []
                srcs = [str(t.get("source") or "") for t in texts]
                tmap = {i: str(t.get("target") or "") for i, t in enumerate(texts)}
                h = figures._enforce_glossary_terms(srcs, tmap, terms)
                if not h:
                    continue
                page_hits += h
                before = [str(t.get("target") or "") for t in texts]
                for i, t in enumerate(texts):
                    t["target"] = tmap.get(i, t.get("target"))
                if fh is not None:
                    fh.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "doc_id": doc,
                                         "page": int(side.name[1:].split(".")[0]),
                                         "hits": h, "before": before,
                                         "after": [str(t.get("target") or "") for t in texts]},
                                        ensure_ascii=False) + "\n")
            if page_hits:
                pages += 1
                hits_total += page_hits
                touched += 1
                if fh is not None:
                    fh.flush()
                if not dry:
                    b = backup / side.name
                    b.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(side, b)
                    side.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        if touched:
            docs += 1
            print(json.dumps({"doc": doc, "pages": touched}, ensure_ascii=False))
    if fh is not None:
        fh.close()
    print(json.dumps({"docs": docs, "pages": pages, "hits": hits_total,
                      "mode": "dry-run" if dry else "apply",
                      "audit": str(audit) if not dry else ""}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
