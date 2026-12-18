#!/usr/bin/env python3
"""v1.13.0 逐段视觉验收截图（四篇锚点 × 3 页 = 12 张）。

每张 = 阅读器整页（左 PDF + 右译文栏），供视觉专员逐段核对：
  · 每段都有卡片、编号连续、译文非空；
  · 图表页的图卡/表卡是否成立（图有图、表有中英表头、跨栏表只有一张）。
并发纪律：**一次只起一个 headless Chrome**（走 chrome_slot 串行），
每张独立 profile，跑完即删。用法：
  `PYTHONPATH=.pylibs:. python3 scripts/shots_v1130.py --doc dc-network/2609.30914 --pages 1,8,4`
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from zjnote.qa import render as R

ROOT = Path(__file__).resolve().parent.parent
ANCHORS = {
    "dc-network/2610.02240": [1, 7, 5],
    "model-perf/2501.07451": [1, 44, 4],
    "dc-network/2609.30914": [1, 8, 4],
    "dc-network/2401.02669": [1, 7, 3],
}


def _safe(doc: str) -> str:
    return doc.replace("/", "__")


def _pane_ink(path: Path) -> dict:
    """量左右两栏的墨迹率（左=PDF、右=译文）。

    为什么必须量：读者截图最容易出的"假失败"是**左栏 PDF 还没画完**（大文档要 35s+），
    视觉专员会把整栏空白当成产品缺陷（v1.13.0 第 3 轮实测：p1/p4 左栏近黑像素仅 1927）。
    这里先自检，左栏空白就提高预算重截，绝不把坏图送进验收。
    """
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(path).convert("L")
        a = np.asarray(im)
        h, w = a.shape[:2]
        left = a[int(h * 0.06):int(h * 0.96), int(w * 0.06):int(w * 0.50)]
        right = a[int(h * 0.06):int(h * 0.96), int(w * 0.55):int(w * 0.98)]
        return {"left_ink": round(float((left < 200).mean()), 4),
                "right_ink": round(float((right < 200).mean()), 4)}
    except Exception as e:
        return {"ink_error": f"{type(e).__name__}: {e}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default="")
    ap.add_argument("--pages", default="")
    ap.add_argument("--dir", default="data/vis/v1130/pages")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--width", type=int, default=1600)
    # 高度必须**能容下整栏**：1400px 只能看到 68%，视觉专员会把"折叠线以下"
    # 误判成"卡片缺失"（v1.13.0 第 1 轮验收事故）。默认 4200。
    ap.add_argument("--height", type=int, default=5200)
    a = ap.parse_args()
    out = ROOT / a.dir
    out.mkdir(parents=True, exist_ok=True)
    tasks = ([(a.doc, [int(x) for x in a.pages.split(",") if x.strip()])]
             if a.doc and a.pages else list(ANCHORS.items()))
    rows = []
    for doc, pages in tasks:
        for pg in pages:
            name = f"{_safe(doc)}__p{pg}.png"
            dst = out / name
            url = f"#reader?doc={doc.replace('/', '%2F')}&page={pg}"
            t0 = time.time()
            sp = str(dst).replace(str(ROOT), "X:\\Library").replace("/", "\\")
            r = R.shot(url, port=a.port, width=a.width, height=a.height,
                       shot_path=sp, budget=65000)
            ink = _pane_ink(dst) if dst.exists() else {}
            # 左栏空白 ⇒ PDF 没画完：用更大预算重截一次（最多 1 次）
            if dst.exists() and (ink.get("left_ink", 1) < 0.008):
                dst.unlink(missing_ok=True)
                r = R.shot(url, port=a.port, width=a.width, height=a.height,
                           shot_path=sp, budget=110000)
                ink = _pane_ink(dst) if dst.exists() else ink
                ink["retried"] = True
            rec = {"doc": doc, "page": pg, "url": url, "path": str(dst),
                   "ok": dst.exists(), "took_s": round(time.time() - t0, 1),
                   "error": r.get("error"), **ink}
            if dst.exists():
                data = dst.read_bytes()
                rec["bytes"] = len(data)
                rec["sha256"] = hashlib.sha256(data).hexdigest()[:16]
            rows.append(rec)
            print(json.dumps(rec, ensure_ascii=False), flush=True)
    mf = out / "manifest.json"
    prev = []
    if mf.exists():
        try:
            prev = [x for x in json.loads(mf.read_text(encoding="utf-8"))
                    if x.get("path") not in {r["path"] for r in rows}]
        except Exception:
            prev = []
    mf.write_text(json.dumps(sorted(prev + rows, key=lambda x: (x["doc"], x["page"])),
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print("清单 →", mf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
