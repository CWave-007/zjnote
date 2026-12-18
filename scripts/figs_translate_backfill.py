#!/usr/bin/env python3
"""图内文字译文回填（v1.23.0，R22-④）。

为什么需要：本轮用 `figs_repair.py` 批量重建时**没有接 LLM**（只做识别），于是 sidecar 里
`texts[].target` 大片为空 —— W39 实测"无译文 18621/44502（41.8%）"，用户悬停只能看到原文。
本脚本按页调用 `figures.analyze_page(..., llm=LLM(s), translate=True)`：命中缓存的区域会跳过识别，
只补"阶段二"的翻译（顺带把词层吸附/`snap_stats` 恢复成正常路径，W35 的"无词层"分桶也会回落）。

用法：
  python3 scripts/figs_translate_backfill.py                 # 只体检
  python3 scripts/figs_translate_backfill.py --apply --procs 3 [--limit 100]
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.reading import figures as FG     # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _one(args):
    doc, pg = args[:2]
    force = bool(args[2]) if len(args) > 2 else False
    s = load_settings()
    try:
        from zjnote.llm.client import LLM
        with LLM(s) as llm:
            d = FG.analyze_page(s, llm, doc, pg, translate=True, force=force)
        st = d.get("stats") or {}
        return (doc, pg, int(st.get("untranslated") or 0), None)
    except Exception as e:                                     # noqa: BLE001
        return (doc, pg, -1, f"{type(e).__name__}: {str(e)[:120]}")


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("figs_translate_backfill", write=apply_, allow_real=allow_real)
    # --force：整页强制重跑识别（用于"OCR-only 重建过的页"——它们没有 snap_stats，
    #           W35 会把这些区域算成"无词层"，其实只是这一遍走了不联网的兜底路径）。
    force = "--force" in sys.argv
    procs, limit = 3, 0
    for a in sys.argv[1:]:
        if a.startswith("--procs="):
            procs = max(1, int(a.split("=")[1]))
        if a.startswith("--limit="):
            limit = int(a.split("=")[1])
    s = load_settings()
    snap = int(getattr(FG, "_SNAP_VERSION", 0))
    root = Path(s.data_dir) / "figures"
    todo = []
    no_texts = no_target = 0
    for side in sorted(root.glob("*/*.zh.json")):
        try:
            d = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        if int(d.get("snap_version") or 0) != snap:
            continue
        doc = d.get("doc_id") or side.parent.name.replace("__", "/")
        pg = int(d.get("page") or 0)
        miss = 0
        no_stats = 0
        for r in d.get("regions") or []:
            tx = [t for t in (r.get("texts") or []) if str(t.get("source") or "").strip()]
            if not tx:
                continue
            no_texts += len(tx)
            miss += sum(1 for t in tx if not str(t.get("target") or "").strip())
            if not (r.get("snap_stats") or {}).get("words"):
                no_stats += 1
        no_target += miss
        if (force and no_stats) or (not force and miss):
            todo.append((doc, pg, miss))
    print(f"快照 {snap}：缺译文的页 {len(todo)} · 缺译文条目 {no_target}/{no_texts}"
          f"（{100.0 * no_target / max(1, no_texts):.1f}%）", flush=True)
    if limit:
        todo = todo[:limit]
    errs = 0
    if apply_ and todo:
        with ProcessPoolExecutor(max_workers=procs) as ex:
            for i, (doc, pg, left, err) in enumerate(
                    ex.map(_one, [(d, p, force) for d, p, _ in todo]), 1):
                if err:
                    errs += 1
                    print(f"  !! {doc} p{pg}: {err}", flush=True)
                if i % 25 == 0:
                    print(f"  … {i}/{len(todo)}（该页剩余未译 {left}）", flush=True)
    out = Path(s.data_dir) / "qa" / "figs_translate_backfill.json"
    out.write_text(json.dumps({"snap": snap, "pages": len(todo), "missing": no_target,
                               "applied": apply_, "errors": errs}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(json.dumps({"pages": len(todo), "missing": no_target, "applied": apply_,
                      "force": force, "errors": errs}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
