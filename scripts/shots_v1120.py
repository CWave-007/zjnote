#!/usr/bin/env python3
"""v1.12.0 视觉证据截图（纯截图路径，不与探针同跑 —— O32）。

用途：给 flash 视觉专员逐图判定本轮新增/改动的 6 个面：
  ① 图卡 + 图内文字热区（2609.30914 p6）
  ② 跨栏大图全宽卡（2609.30914 p4）
  ③ 跨栏大表全宽卡（2609.30914 p10）
  ④ 问答历史（删除键 + 全信息明细）
  ⑤ 推荐历史抽屉（回看/删除）
  ⑥ 文献池「已译」筛选
用法：`PYTHONPATH=.pylibs:. python3 scripts/shots_v1120.py [--dir data/vis/v1120]`
输出：每视图一张 PNG + `sha256` 清单 JSON（验收报告要引哈希）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from zjnote.qa import render as R

ROOT = Path(__file__).resolve().parent.parent

VIEWS = [
    ("figcard", "#reader?doc=dc-network%2F2609.30914&page=6", 1600, 1400),
    # 跨栏大图用**真位图页**（2609.30914 p4 的"跨栏图"是段落留白带，已按 F1' 拒收）
    ("figfull", "#reader?doc=model-perf%2F2501.07451&page=4", 1600, 1400),
    # 反向证据：同页必须**没有**图卡（不许再出现"一条绿缝"）
    ("nofake", "#reader?doc=dc-network%2F2609.30914&page=4", 1600, 1400),
    ("tblfull", "#reader?doc=dc-network%2F2609.30914&page=10", 1600, 1400),
    # 这三张必须带 `probe=2`：探针会**驱动出目标状态**（打开历史/回看往期/切到已译），
    # 否则截到的是空默认态，视觉专员看不到本轮新增的东西。
    ("ask", "#ask?probe=2", 1600, 1200),
    ("recommend", "#recommend?probe=2", 1600, 1200),
    ("papers", "#papers?probe=2", 1600, 1200),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="data/vis/v1120")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    out = ROOT / a.dir
    out.mkdir(parents=True, exist_ok=True)
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    manifest = []
    for name, url, w, h in VIEWS:
        if only and name not in only:
            continue
        dst = out / f"{name}.png"
        t0 = time.time()
        r = R.shot(url, port=a.port, width=w, height=h,
                   shot_path=str(dst).replace(str(ROOT), "X:\\Library").replace("/", "\\"))
        rec = {"name": name, "url": url, "w": w, "h": h, "path": str(dst),
               "ok": dst.exists(), "took_s": round(time.time() - t0, 1),
               "error": r.get("error")}
        if dst.exists():
            data = dst.read_bytes()
            rec["bytes"] = len(data)
            rec["sha256"] = hashlib.sha256(data).hexdigest()[:16]
        manifest.append(rec)
        print(json.dumps(rec, ensure_ascii=False))
    mf = out / "manifest.json"
    prev = []
    if mf.exists():
        try:
            prev = [x for x in json.loads(mf.read_text(encoding="utf-8"))
                    if x.get("name") not in {m["name"] for m in manifest}]
        except Exception:
            prev = []
    (mf).write_text(json.dumps(sorted(prev + manifest, key=lambda x: x["name"]),
                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("清单 →", out / "manifest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
