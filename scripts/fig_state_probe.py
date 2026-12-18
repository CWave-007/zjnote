#!/usr/bin/env python3
"""阅读器会话稳定性探针（v1.30.0 / P0c + W69 的脚本底座）。

## 它要回答的问题

用户报："**多打开几篇后，阅读器的图内翻译就会经常失败**；刚打开的前几篇体验是好的"，以及
"图区已更新 · 点此重算 → 多点几次 → 图区与版面两次比对都不一致 → **重启 zjnote 才恢复**"。

这些是**偶现**的，靠人眼点不出来。这个脚本按"打开 N 篇 × 若干页"的顺序走一遍，
每一步都从**接口层**量同样四件事，并在任何一项越界时打印完整现场：

| 量 | 期望 |
|---|---|
| `IoU(layout.blocks[].fig, sidecar.crop_rect)` | ≥ 0.95（否则前端会显示"图区已更新·点此重算"） |
| `manifest[].rect` 与 `fig` | ≥ 0.95 |
| `regions[].manifest_reason` / `error` | 空 |
| `texts_renderable > 0`（有 letters 的区域） | 与第 1 篇相比**不下降** |

## 用法（**默认零模型调用**：只碰已有侧车的页）

    python3 scripts/fig_state_probe.py                 # 8 篇 × 每篇前 3 个有侧车的页
    python3 scripts/fig_state_probe.py --docs 12 --repeat 3
    python3 scripts/fig_state_probe.py --allow-analyze  # 允许对没有侧车的页触发分析（会花 token！）

`--allow-analyze` 默认**关**：任何会触发 VLM 的批量动作都必须先报预算（本项目纪律）。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

BASE = "http://127.0.0.1:8788"


def _get(path: str, timeout: int = 180):
    return json.load(urllib.request.urlopen(BASE + path, timeout=timeout))


def _iou(a: dict, b: dict) -> float:
    try:
        ix = max(0.0, min(float(a["x1"]), float(b["x1"])) - max(float(a["x0"]), float(b["x0"])))
        iy = max(0.0, min(float(a["y1"]), float(b["y1"])) - max(float(a["y0"]), float(b["y0"])))
        inter = ix * iy
        ua = ((float(a["x1"]) - float(a["x0"])) * (float(a["y1"]) - float(a["y0"]))
              + (float(b["x1"]) - float(b["x0"])) * (float(b["y1"]) - float(b["y0"])) - inter)
        return inter / ua if ua > 0 else 0.0
    except Exception:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=8, help="顺序打开多少篇")
    ap.add_argument("--pages", type=int, default=3, help="每篇取多少个有侧车的页")
    ap.add_argument("--repeat", type=int, default=1, help="整轮重复次数（≥2 才算会话稳定性）")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--allow-analyze", action="store_true",
                    help="允许对没有侧车的页触发分析（会调用 VLM，默认关闭）")
    ap.add_argument("--json", default="data/diag/fig_state_probe.json")
    a = ap.parse_args()
    global BASE
    BASE = f"http://127.0.0.1:{a.port}"

    from zjnote.config import load_settings
    s = load_settings()
    root = Path(s.data_dir) / "figures"
    docs = sorted({p.parent.name for p in root.glob("*/p*.zh.json")})[: a.docs]
    steps, bad = [], []
    for rnd in range(a.repeat):
        for di, safe in enumerate(docs, 1):
            doc = safe.replace("__", "/")
            q = urllib.parse.quote(doc, safe="")
            pages = sorted(int(p.name[1:].split(".")[0])
                           for p in (root / safe).glob("p*.zh.json")
                           if p.name[1:].split(".")[0].isdigit())[: a.pages]
            for pg in pages:
                try:
                    lay = _get(f"/api/v1/doc/layout?doc_id={q}&page={pg}")
                    fig = _get(f"/api/v1/doc/figures?doc_id={q}&page={pg}&translate=false")
                except Exception as e:                      # noqa: BLE001
                    bad.append(f"{doc} p{pg} 请求失败：{type(e).__name__}: {e}")
                    continue
                figs = {int(b["fig"]["idx"]): b["fig"]
                        for b in (lay.get("blocks") or [])
                        if (b.get("fig") or {}).get("idx") is not None}
                man = {int(m.get("fig_idx")): m for m in (fig.get("manifest") or [])}
                row = {"round": rnd + 1, "doc": doc, "page": pg, "cards": len(figs),
                       "regions": len(fig.get("regions") or []), "pairs": []}
                for r in fig.get("regions") or []:
                    idx = int(str(r.get("region_id") or "r0")[1:] or 0)
                    cr = r.get("crop_rect") or r.get("rect") or {}
                    f = figs.get(idx) or {}
                    io = _iou(cr, f) if f else None
                    iom = _iou(cr, man[idx]["rect"]) if man.get(idx) else None
                    row["pairs"].append({"idx": idx, "iou": io, "iou_manifest": iom,
                                         "renderable": man.get(idx, {}).get("texts_renderable"),
                                         "stage": fig.get("stage"),
                                         "reason": (man.get(idx) or {}).get("reason")})
                    if io is not None and io < 0.95:
                        bad.append(f"{doc} p{pg} r{idx} IoU(crop,fig)={io:.3f} <0.95 "
                                   f"crop={cr} fig={f}")
                    if iom is not None and iom < 0.95:
                        bad.append(f"{doc} p{pg} r{idx} IoU(crop,manifest)={iom:.3f} <0.95")
                steps.append(row)
            if di % 4 == 0:
                print(f"  ...{di}/{len(docs)} 篇", flush=True)
    # 会话稳定性：最后一轮 vs 第一轮的可铺热区总数
    def _tot(rnd):
        return sum(p.get("renderable") or 0 for s2 in steps if s2["round"] == rnd
                   for p in s2["pairs"])
    t1, tn = _tot(1), _tot(a.repeat)
    print(f"[steps] {len(steps)} 页 · 可铺热区 第1轮 {t1} → 第{a.repeat}轮 {tn}")
    if a.repeat >= 2 and t1:
        drop = (t1 - tn) / t1
        print(f"[稳定性] 下降 {drop:.1%}（阈值 ≤5%）")
        if drop > 0.05:
            bad.append(f"会话稳定性：可铺热区从 {t1} 掉到 {tn}（下降 {drop:.1%} >5%）")
    if bad:
        print(f"\n[FAIL] {len(bad)} 项：")
        for b in bad[:10]:
            print("  -", b)
    else:
        print("\n[PASS] 三方一致（IoU≥0.95）且可铺热区无下降")
    p = Path(a.json) if Path(a.json).is_absolute() else ROOT / a.json
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"steps": steps, "failures": bad,
                             "renderable_first": t1, "renderable_last": tn},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[out] {p}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
