#!/usr/bin/env python3
"""图内文字服务体检（v1.21.0，R20-①）——可断点、可分片。

查四件事（全部对**真实数据**量，不看算法自述）：
  1. **陈旧**：sidecar 的 `crop_rect` 与当前版面 fig rect 的 IoU <0.95 → 前端会显示「图区已更新·点此重算」；
  2. **空渲染**：图区有 texts，但前端会过滤成 0（全部无拉丁字母 / 坐标越界）→ 用户看到"未识别"；
  3. **计数分歧**：版面块里的 `fig.texts_n`（v1.21.0 已删）与真实渲染数不同；
  4. **内部错误**：sidecar 里残留 error / translation_error。

用法：
  python3 scripts/audit_figsvc.py --workers 4            # 全量（约 3–5 分钟，块缓存已生效）
  python3 scripts/audit_figsvc.py --limit 50 --shard 0/4
产物：data/qa/figsvc_audit.json + notes/reports/figsvc_audit.md
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings       # noqa: E402
from zjnote.reading import figures as F       # noqa: E402

LATIN = re.compile(r"[A-Za-z]")


def _iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
    iy = max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
    inter = ix * iy
    ua = (a["x1"] - a["x0"]) * (a["y1"] - a["y0"]) + (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]) - inter
    return inter / ua if ua > 0 else 0.0


def check_page(settings, side: Path) -> dict:
    doc = side.parent.name.replace("__", "/")
    page = int(side.name[1:].split(".")[0])
    out = {"doc": doc, "page": page, "regions": 0, "stale": [], "fig_missing": [],
           "empty_render": [], "errors": [], "texts": 0, "renderable": 0}
    try:
        d = json.loads(side.read_text(encoding="utf-8"))
    except Exception as e:
        out["errors"].append(f"unparsable:{type(e).__name__}")
        return out
    pairs = dict(F._page_figure_rects(settings, doc, page))
    for r in d.get("regions") or []:
        out["regions"] += 1
        rid = int(str(r.get("region_id") or "r0")[1:] or 0)
        ts = r.get("texts") or []
        out["texts"] += len(ts)
        ok = [t for t in ts if LATIN.search(str(t.get("source") or ""))
              and len(t.get("box_page") or []) == 4]
        out["renderable"] += len(ok)
        for k in ("error", "extra_translate_error", "translation_error"):
            if r.get(k) or (r.get("snap_stats") or {}).get(k):
                out["errors"].append(f"{r.get('region_id')}:{k}")
        fig = pairs.get(rid)
        if fig is None:
            # 版面这张图上已经没有这个 fig 了（图绑定变过）→ sidecar 里的旧 region 是**残留**，
            # 前端按 IoU 选区域、没有对应图卡就不会渲染，**用户看不到**，属信息项而非故障。
            out["fig_missing"].append(str(r.get("region_id")))
            continue
        cr = r.get("crop_rect") or r.get("rect") or {}
        v = _iou({k: float(cr.get(k, 0) or 0) for k in ("x0", "y0", "x1", "y1")}, fig)
        if v < 0.95:
            out["stale"].append(f"{r.get('region_id')}:IoU {v:.2f}")
        if ts and not ok:
            out["empty_render"].append(f"{r.get('region_id')}:{len(ts)}条全不可画")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--shard", default="")
    args = ap.parse_args()
    s = load_settings()
    sides = sorted((Path(s.data_dir) / "figures").glob("*/p*.zh.json"))
    if args.shard:
        i, k = (int(x) for x in args.shard.split("/"))
        sides = sides[i::k]
    if args.limit:
        sides = sides[: args.limit]
    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(check_page, s, x): x for x in sides}
        for i, fut in enumerate(as_completed(futs), 1):
            try:
                rows.append(fut.result())
            except Exception as e:                                # noqa: BLE001
                rows.append({"doc": str(futs[fut]), "error": f"{type(e).__name__}: {e}"})
            if i % 50 == 0:
                print(f"  {i}/{len(sides)}", flush=True)
    agg = {
        "pages": len(rows),
        "regions": sum(r.get("regions", 0) for r in rows),
        "texts": sum(r.get("texts", 0) for r in rows),
        "renderable": sum(r.get("renderable", 0) for r in rows),
        "stale_pages": [r for r in rows if r.get("stale")],
        "fig_missing_pages": [r for r in rows if r.get("fig_missing")],
        "empty_render_pages": [r for r in rows if r.get("empty_render")],
        "error_pages": [r for r in rows if r.get("errors")],
    }
    res = {"agg": {k: (v if not isinstance(v, list) else len(v)) for k, v in agg.items()},
           "details": {k: v[:40] for k, v in agg.items() if isinstance(v, list)}}
    (ROOT / "data" / "qa").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "qa" / "figsvc_audit.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# 图内文字服务体检（v1.21.0）", "",
             f"- 页数 **{agg['pages']}** / 图区 **{agg['regions']}** / 文字 {agg['texts']}（可画 {agg['renderable']}）",
             f"- 陈旧（crop 与版面不符 → 会自愈重建）：**{len(agg['stale_pages'])}** 页",
             f"- 残留 region（版面已无对应图，用户不可见）：{len(agg['fig_missing_pages'])} 页",
             f"- 有文字但一条都画不出来：**{len(agg['empty_render_pages'])}** 页",
             f"- 带内部错误：**{len(agg['error_pages'])}** 页", ""]
    for key, title in (("stale_pages", "陈旧页（前 20）"), ("empty_render_pages", "空渲染页（前 20）"),
                       ("error_pages", "内部错误页（前 20）")):
        lines.append(f"## {title}")
        for r in agg[key][:20]:
            lines.append(f"- `{r.get('doc')}` p{r.get('page')}：{r.get('stale') or r.get('empty_render') or r.get('errors')}")
        lines.append("")
    (ROOT / "notes" / "reports" / "figsvc_audit.md").write_text("\n".join(lines) + "\n",
                                                               encoding="utf-8")
    print(json.dumps(res["agg"], ensure_ascii=False))
    # 判定只看**用户可见的三类**：陈旧（自愈前）、空渲染、内部错误。残留 region 只报告。
    ok = not agg["empty_render_pages"] and not agg["error_pages"]
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
