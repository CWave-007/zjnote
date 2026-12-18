#!/usr/bin/env python3
"""图内文字 sidecar 修补：把"有图卡但没图区/图区变少"的页强制重建（v1.23.0，R22-④）。

## 为什么需要

全库重建用线程并发（`--workers 3`），而 `pypdfium2` 的 PDF 文档对象**不是线程安全的**：
多线程同时 open/render 同一 PDF 会偶发抛异常，旧 `figures._analyze_region` 把渲染异常
当成"这张图没有内容"直接 `return None` → 该图的 sidecar 区段消失。实测后果：
重建后 **374 页**的图区数变少（个别页从 2 个掉到 0 个），界面上表现为"该图没有可识别的图区"。

修法两层：① `render.py` 加进程内渲染锁 + `_analyze_region` 失败重试一次（防再发生）；
② 本脚本把已经受影响的页**逐页强制重建**（幂等，可反复跑）。

用法：
  python3 scripts/figs_repair.py                 # 只体检：列出"有卡无区/少区"的页
  python3 scripts/figs_repair.py --apply         # 逐页强制重建（默认 2 进程）
  python3 scripts/figs_repair.py --apply --procs 3 --limit 50
产物：data/qa/figs_repair.json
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
from zjnote.reading import layout as LAY     # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _cards(settings, doc: str, pg: int) -> int:
    try:
        pb = LAY.page_blocks(settings, doc, pg)
    except Exception:
        return -1
    return sum(1 for b in (pb.get("blocks") or []) if b.get("fig"))


def _rebuild_one(args) -> tuple:
    doc, pg = args
    s = load_settings()
    try:
        d = FG.analyze_page(s, None, doc, pg, translate=True, force=True)
        return (doc, pg, len(d.get("regions") or []), None)
    except Exception as e:                                     # noqa: BLE001
        return (doc, pg, -1, f"{type(e).__name__}: {str(e)[:120]}")


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("figs_repair", write=apply_, allow_real=allow_real)
    procs, limit = 2, 0
    for a in sys.argv[1:]:
        if a.startswith("--procs="):
            procs = max(1, int(a.split("=")[1]))
        if a.startswith("--limit="):
            limit = int(a.split("=")[1])
    s = load_settings()
    snap = int(getattr(FG, "_SNAP_VERSION", 0))
    root = Path(s.data_dir) / "figures"
    todo: list[tuple[str, int, int, int]] = []       # doc, page, cards, regions_now
    # 体检用**侧车自己**的图区数对比上一轮审计的基线（`data/qa/crop_audit.json`，快照 19 的实测），
    # 而不是逐页 `page_blocks`（那会触发整页重算 + 渲染，933 页要跑 20+ 分钟）。
    # 模式二（--desync）：凡是"被裁图拟合改过几何"的页都重建一遍。
    # 用途：规则改版（RULE_VERSION）之后，卡片矩形会变，而旧 sidecar 的 crop_rect 还是老值 →
    # 前端 `IoU(crop, fig) < 0.95` 会提示"图区已更新 · 点此重算"。这类页必须跟着重建。
    desync = "--desync" in sys.argv
    if desync:
        for side in sorted(root.glob("*/*.zh.json")):
            try:
                d = json.loads(side.read_text(encoding="utf-8"))
            except Exception:
                continue
            if int(d.get("snap_version") or 0) != snap:
                continue
            doc = d.get("doc_id") or side.parent.name.replace("__", "/")
            pg = int(d.get("page") or 0)
            modes = [str((r.get("crop_meta") or {}).get("mode") or "?")
                     for r in d.get("regions") or []]
            if any(m not in ("asis", "?") for m in modes) or not modes:
                todo.append((doc, pg, 0, len(modes)))
        res_early = {"snap": snap, "pages_to_repair": len(todo), "mode": "desync"}
        print(f"[desync] 需要重建的页 {len(todo)} 个", flush=True)
        if limit:
            todo = todo[:limit]
        if apply_ and todo:
            with ProcessPoolExecutor(max_workers=procs) as ex:
                for _i, (doc, pg, n, err) in enumerate(
                        ex.map(_rebuild_one, [(d, p) for d, p, _, _ in todo]), 1):
                    if _i % 25 == 0:
                        print(f"  … {_i}/{len(todo)}", flush=True)
                    if err:
                        print(f"  !! {doc} p{pg}: {err}", flush=True)
        out2 = Path(s.data_dir) / "qa" / "figs_repair.json"
        out2.write_text(json.dumps({**res_early, "applied": apply_}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return 0
    base = {}
    _base_file = Path(s.data_dir) / "qa" / "crop_audit.json"
    if _base_file.is_file():
        try:
            import collections as _c
            _cnt = _c.Counter()
            for _r in json.loads(_base_file.read_text(encoding="utf-8"))["rows"]:
                _cnt[(_r["doc"], _r["page"])] += 1
            base = dict(_cnt)
        except Exception:
            base = {}
    for side in sorted(root.glob("*/*.zh.json")):
        try:
            d = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        if int(d.get("snap_version") or 0) != snap:
            continue
        doc = d.get("doc_id") or side.parent.name.replace("__", "/")
        pg = int(d.get("page") or 0)
        regs = len(d.get("regions") or [])
        before = int(base.get((doc, pg), 0))
        if before > regs:
            todo.append((doc, pg, before, regs))
    res = {"snap": snap, "pages_to_repair": len(todo), "applied": apply_, "details": []}
    print(f"快照 {snap}：图区数比基线少的页 {len(todo)} 个（基线来自 crop_audit.json）", flush=True)
    if limit:
        todo = todo[:limit]
    if apply_ and todo:
        with ProcessPoolExecutor(max_workers=procs) as ex:
            it = ex.map(_rebuild_one, [(d, p) for d, p, _, _ in todo])
            for _i, (doc, pg, n, err) in enumerate(it, 1):
                if _i % 25 == 0:
                    print(f"  … {_i}/{len(todo)}", flush=True)
                res["details"].append({"doc": doc, "page": pg, "regions": n, "error": err})
                if err:
                    print(f"  !! {doc} p{pg}: {err}")
    out = Path(s.data_dir) / "qa" / "figs_repair.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"pages": len(todo), "applied": apply_,
                      "errors": sum(1 for x in res["details"] if x.get("error"))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
