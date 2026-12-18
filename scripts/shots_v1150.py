#!/usr/bin/env python3
"""v1.15.0 验收截图（R13：版面通栏 / 图卡与热区 / 问答可见性 / 任务条）。

判定口径见 notes/plans/2026-11-03-第十三轮-v1.15.0-…-规划.md §7。
每张都记录 sha256 + 左右墨迹自检（左栏空白=PDF 没画完，必须重拍）。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from zjnote.qa import render as R

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "vis" / "v1150"

SHOTS = [
    # ① 摘要通栏（用户报的那页）+ 单栏对照
    ("V-A", "ddr5-p1", "#reader?doc=dc-network%2F2609.36111&page=1", 5200),
    ("V-A", "control-single", "#reader?doc=dc-network%2F2610.02240&page=1", 5200),
    # ② 图卡与热区（Fig.1 / Fig.2 各一张卡、热区贴合）
    ("V-B", "ddr5-p3", "#reader?doc=dc-network%2F2609.36111&page=3", 5200),
    ("V-B", "ddr5-p3-figtext", "#reader?doc=dc-network%2F2609.36111&page=3&figtext=1", 5200),
    # ③ Piper Fig.1 大图（曾整块漏检）
    ("V-C", "piper-p5", "#reader?doc=model-perf%2F2605.05049&page=5", 5200),
    # ④ 问答页：来源/模型/思考可见 + 答案头写明；任务条不残留
    ("V-D", "ask-routebar", "#ask", 1600),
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
    for batch, name, url, height in SHOTS:
        dst = OUT / f"{name}.png"
        sp = str(dst).replace(str(ROOT), "X:\\Library").replace("/", "\\")
        t0 = time.time()
        r = R.shot(url, width=1600, height=height, shot_path=sp, budget=65000)
        ink = _ink(dst) if dst.exists() else {}
        if dst.exists() and ink.get("left_ink", 1) < 0.008:
            dst.unlink(missing_ok=True)
            r = R.shot(url, width=1600, height=height, shot_path=sp, budget=110000)
            ink = _ink(dst) if dst.exists() else ink
            ink["retried"] = True
        rec = {"batch": batch, "name": name, "url": url, "ok": dst.exists(),
               "took_s": round(time.time() - t0, 1), "error": r.get("error"), **ink}
        if dst.exists():
            b = dst.read_bytes()
            rec["bytes"] = len(b)
            rec["sha256"] = hashlib.sha256(b).hexdigest()[:16]
            rec["long_side"] = height
        rows.append(rec)
        print(json.dumps(rec, ensure_ascii=False), flush=True)
    (OUT / "manifest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
