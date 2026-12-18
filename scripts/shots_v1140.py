#!/usr/bin/env python3
"""v1.14.0 验收截图（V-A/V-B/V-C/V-D 四批，共 8 张）。

判定口径见 notes/plans/2026-11-02-第十二轮-v1.14.0-根因整改-规划.md §5.2。
每张都记录 sha256 + 左右墨迹自检（左栏空白=PDF 没画完，必须重拍）。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from zjnote.qa import render as R

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "vis" / "v1140"

SHOTS = [
    ("V-A", "piper-p1", "#reader?doc=model-perf%2F2605.05049&page=1"),
    ("V-A", "piper-p3", "#reader?doc=model-perf%2F2605.05049&page=3"),
    ("V-A", "was-one-now-two", "#reader?doc=dc-network%2F2609.36111&page=2"),
    ("V-A", "single-control", "#reader?doc=dc-network%2F2610.02240&page=1"),
    ("V-B", "first-paint-zh", "#reader?doc=dc-network%2F2609.30914&page=7"),
    ("V-C", "figtext-hotspots", "#reader?doc=dc-network%2F2609.30914&page=4&figtext=1"),
    ("V-D", "settings-interest", "#settings"),
    ("V-D", "recommend-sections", "#recommend"),
]


def _ink(path: Path) -> dict:
    try:
        import numpy as np
        from PIL import Image
        a = np.asarray(Image.open(path).convert("L"))
        h, w = a.shape[:2]
        left = a[int(h * 0.06):int(h * 0.96), int(w * 0.06):int(w * 0.50)]
        right = a[int(h * 0.06):int(h * 0.96), int(w * 0.55):int(w * 0.98)]
        return {"left_ink": round(float((left < 200).mean()), 4),
                "right_ink": round(float((right < 200).mean()), 4)}
    except Exception as e:
        return {"ink_error": f"{type(e).__name__}: {e}"}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for batch, name, url in SHOTS:
        dst = OUT / f"{name}.png"
        sp = str(dst).replace(str(ROOT), "X:\\Library").replace("/", "\\")
        t0 = time.time()
        r = R.shot(url, width=1600, height=5200 if batch.startswith("V") and batch != "V-D" else 1600,
                   shot_path=sp, budget=65000)
        ink = _ink(dst) if dst.exists() else {}
        if dst.exists() and ink.get("left_ink", 1) < 0.008:
            dst.unlink(missing_ok=True)
            r = R.shot(url, width=1600, height=5200, shot_path=sp, budget=110000)
            ink = _ink(dst) if dst.exists() else ink
            ink["retried"] = True
        rec = {"batch": batch, "name": name, "url": url, "ok": dst.exists(),
               "took_s": round(time.time() - t0, 1), "error": r.get("error"), **ink}
        if dst.exists():
            b = dst.read_bytes()
            rec["bytes"] = len(b)
            rec["sha256"] = hashlib.sha256(b).hexdigest()[:16]
        rows.append(rec)
        print(json.dumps(rec, ensure_ascii=False), flush=True)
    (OUT / "manifest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
