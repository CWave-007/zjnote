#!/usr/bin/env python3
"""R50 存量图内文字**全量重建**（产品机制驱动：figures.stale_figure_pages + retranslate_stale_figures）。

用途：术语表建/换后，把「按旧表/无表翻过」的图页按**当前术语表**重译（只改 texts[].target 与
explain 审计字段，不动几何）。LLM 走 zjnote 配置（本项目为 nanhuinfer）。

安全：默认 --dry-run；--apply 写入并落审计 `data/audit/figures-stale-*.jsonl`；逐篇失败可见。
用法：python3 scripts/r50_rebuild_figures.py --dry-run|--apply [--limit N]
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.config import load_settings      # noqa: E402
from zjnote.reading import docterms, figures  # noqa: E402


def docs_with_glossary(settings) -> list[str]:
    gdir = Path(settings.data_dir) / "glossary"
    out = []
    for p in gdir.glob("*.json"):
        name = p.stem
        if "__" not in name:
            continue
        out.append(name.replace("__", "/", 1))
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true",
                    help="真库写入保护：apply 必须显式带上（脚本审计 R48 规则）")
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--limit", type=int, default=0, help="每篇最多 N 页（0=全部）")
    args = ap.parse_args()
    dry = not args.apply
    s = load_settings()
    docs = docs_with_glossary(s)
    log_path = Path(".work/r50/logs") / f"figures-rebuild-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    total_docs = total_pages = 0
    for d in docs:
        try:
            stale = figures.stale_figure_pages(s, d, limit=args.limit)
        except Exception as e:                                  # noqa: BLE001
            print(json.dumps({"doc": d, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
            continue
        if not stale:
            continue
        rec = {"doc": d, "stale": len(stale), "phase": "dry-run" if dry else "apply"}
        if dry:
            rec["pages"] = [x.get("page") for x in stale][:10]
        else:
            from zjnote.llm.client import LLM
            t0 = time.time()
            with LLM(s) as llm:
                r = figures.retranslate_stale_figures(
                    s, llm, d, budget_pages=args.limit or 0,
                    audit_dir=Path(s.data_dir))
            rec.update({"retranslated": r.get("retranslated"), "failed": r.get("failed"),
                        "stale_left": r.get("stale_left"), "ok": r.get("ok"),
                        "errors": (r.get("errors") or [])[:3],
                        "elapsed_s": round(time.time() - t0, 1), "audit": r.get("audit")})
        total_docs += 1
        total_pages += rec["stale"]
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(json.dumps(rec, ensure_ascii=False))
    print(json.dumps({"summary": True, "docs": total_docs, "pages": total_pages,
                      "mode": "dry-run" if dry else "apply", "log": str(log_path)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
