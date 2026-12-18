#!/usr/bin/env python3
"""修 `manifest.texts_total` 与图区实有文字数不一致的侧车（v1.37.1，幂等）。

用途：`_dedupe_texts()` 会删条目；任何"删了条目却没重建 manifest"的路径都会让
W59（图内文字清单契约）红。`analyze_page` 里顺序是对的（`_persist → build_manifest → _persist`），
**回填脚本**不走那条路，所以要自己重建。

只读 JSON + 必要时重建 manifest，不解析 PDF。

用法：python3 scripts/fig_manifest_fix.py [--apply]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings            # noqa: E402
from zjnote.reading import figures as FG           # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("fig_manifest_fix", write=apply_, allow_real=allow_real)
    s = load_settings()
    base = Path(s.data_dir) / "figures"
    files = sorted(p for d in base.iterdir() if d.is_dir() for p in d.glob("p*.zh.json"))
    bad = []
    for p in files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:                          # noqa: BLE001
            continue
        regs = {str(r.get("region_id") or ""): r for r in (data.get("regions") or [])}
        hit = []
        for e in data.get("manifest") or []:
            r = regs.get(str(e.get("region_id") or ""))
            if r is None:
                continue
            if len(r.get("texts") or []) != int(e.get("texts_total") or 0):
                hit.append((e.get("region_id"), e.get("texts_total"), len(r.get("texts") or [])))
        if not hit:
            continue
        bad.append((p, hit, data))
        print(f"  {p.name:14s} {hit[:3]}")
        if apply_:
            try:
                FG.build_manifest(data, FG._page_figure_rects(s, str(data.get("doc_id") or ""),
                                                              int(data.get("page") or 0)),
                                  binding_missing=bool(data.get("binding_missing")))
                FG.write_sidecar(p, data)
            except Exception as e:                 # noqa: BLE001
                print(f"    ! 修失败 {type(e).__name__}: {e}")
    print(f"\n不一致的侧车 {len(bad)} 个" + ("（已修）" if apply_ else "（dry-run，加 --apply 生效）"))
    return 0 if not bad or apply_ else 0


if __name__ == "__main__":
    sys.exit(main())
