"""fig_sidecar_resign.py —— 迁移后侧车"重签"（第四十五轮，2026-11-26）。

## 为什么要它

v1.44.21 把去粘连转正（`LAYOUT_VERSION` 25→26）。去粘连只**在字符间隙处补空格**、
只改 `line.t`（行数/行序/词列表不变，30 页抽样"去空白后文本 0 差异"）。
但侧车签名 `page_sidecar_sig()` 里含**块文本前 32 字** ⇒ 只要某页有粘连行被修，
签名就变、侧车判"陈旧"，UI 会提示"图区已更新·点此重算"。

实测：陈旧侧车里 **24/30 的 `crop_rect` 与当前图卡完全一致**（几何没变，只是文本多了空格），
另 6 份是真几何变化（该重分析）。

## 做什么

- 对"陈旧但几何一致"的侧车：**按当前版面重算签名与 manifest**，内容（regions/texts/译文）一字不动；
- 对"几何不一致"的：**不动**，只列进 `--json` 清单，交给 `analyze_page(force=True)` 重分析。

这不是"把黄色变绿"：重签的前提是**图卡几何逐坐标一致**（0.002 容差），
签名里唯一变化的项是块文本（只多了空格）。几何真变了的一律不签。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/fig_sidecar_resign.py [--apply] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                        # noqa: E402
from zjnote.reading import figures as _figs                    # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)
    _guard.gate_write("fig_sidecar_resign", write=a.apply, allow_real=a.allow_real)

    settings = load_settings()
    files = sorted((Path(settings.data_dir) / "figures").glob("*/p*.zh.json"))
    if a.limit:
        files = files[: a.limit]
    fresh = resigned = need_reanalyze = skipped = 0
    todo: list[dict] = []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc = str(d.get("doc_id") or f.parent.name.replace("__", "/"))
        pg = int(d.get("page") or 0)
        if not pg:
            continue
        try:
            if _figs.sidecar_fresh(settings, doc, pg, d):
                fresh += 1
                continue
        except Exception:
            skipped += 1
            continue
        try:
            sig, pairs = _figs.page_sidecar_sig(settings, doc, pg)
        except Exception:
            skipped += 1
            continue
        pmap = {int(i): r for i, r in pairs}
        geom_ok = bool(pmap)
        for r in d.get("regions") or []:
            idx = int(str(r.get("region_id") or "r0")[1:] or 0)
            fig = pmap.get(idx)
            cr = r.get("crop_rect") or r.get("rect") or {}
            if not fig or any(abs(float(cr.get(k) or 0) - float(fig.get(k) or 0)) > 0.002
                              for k in ("x0", "y0", "x1", "y1")):
                geom_ok = False
                break
        if not geom_ok:
            need_reanalyze += 1
            todo.append({"doc_id": doc, "page": pg, "why": "crop≠card"})
            continue
        resigned += 1
        if not a.apply:
            continue
        d["regions_sig"] = sig
        try:
            _figs.refresh_manifest(settings, d)
        except Exception:
            pass
        try:
            _figs.build_manifest(d, list(pmap.items()))
        except Exception:
            pass
        try:
            _figs.write_sidecar(f, d)
        except Exception as exc:                              # noqa: BLE001
            print(f"   写失败 {f.name}: {exc}", file=sys.stderr)
    print(f"[侧车重签] 共 {len(files)} 份 · 本来新鲜 {fresh} · **重签 {resigned}** · "
          f"需重分析 {need_reanalyze} · 跳过 {skipped}"
          f"{'' if a.apply else '（dry-run 未落盘）'}")
    if a.json:
        Path(a.json).write_text(json.dumps(todo, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {a.json}（{len(todo)} 页待重分析）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
