#!/usr/bin/env python3
"""G-R53-00 / G-R53-10：契约不漂移门（DOM id / data-* / 探针 / API 路径 / 静态容器几何）。

基线：`tests/golden/r53/contract-baseline.json`

几何契约（V50-403 起定稿）：
  · 基线 `geom[sel]` 取自 `r53_contract.GEOM` 的十个关键容器，值为 `[x, y, w, h]` 整数；
  · **inset 元素**（`_INSET_SELECTORS`，阅读器 canvas/pagebox/overlay/textlayer）在页面内是
    叠在 `#r-clip` 裁剪区里的浮层，其绝对 y 会随工具条高度整体位移（R53 P6-01 已批准）：
      - 裁剪区存在 → 签名 `[x, y - clipY, w, h]`（相对裁剪区的偏移 + x/w/h 硬锁）；
      - 裁剪区缺失 → **明确失败**，`kind=geom_clip_missing`，不再静默当普通容器比较；
  · **普通容器**（pane/rail/split/clip 等）→ 既定签名 `[x, w]`（高度随工具条收敛伸缩，y 不锁）；
  · 单侧缺失（选择器新增/删除）→ `kind=geom_sel_added|geom_sel_removed` 失败；
  · 元素存在但几何缺字段/为 null（量到了但没量出来）→ `kind=geom_missing_field` 失败。

用法：python3 scripts/r53_gate_contract.py [--baseline PATH] [--port 8788] [--json PATH]
退出码：0=一致；1=有差异；3=浏览器不可用（SKIP）。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
BASE = ROOT / "tests" / "golden" / "r53" / "contract-baseline.json"

# 阅读器浮层：值是相对 `#r-clip` 裁剪区的偏移，不是相对视口
INSET_SELECTORS = ("#r-canvas", "#r-pagebox", "#r-overlay", "#r-textlayer")
CLIP_SELECTOR = "#r-clip"


def geom_sig(sel: str, box: dict | None) -> dict:
    """算一个选择器在当前/基线快照里的几何签名，**带明确的缺失原因**。

    返回 `{"ok": bool, "sig": [...], "kind": str|None, "reason": str}`：
      ok=True  → sig 可比较；
      ok=False → kind 是差异类型（geom_sel_missing / geom_clip_missing / geom_missing_field），
                 reason 是人能读的原因。调用方必须把它当成**差异**，不是"跳过"。
    """
    if not isinstance(box, dict) or sel not in box:
        return {"ok": False, "sig": None, "kind": "geom_sel_missing",
                "reason": f"选择器 {sel} 在快照中缺失（新增/删除/未采集）"}
    g = box.get(sel)
    if g is None:
        return {"ok": False, "sig": None, "kind": "geom_sel_missing",
                "reason": f"选择器 {sel} 元素未找到（记录为 null）"}
    if not isinstance(g, (list, tuple)) or len(g) < 4 or any(v is None for v in g[:4]):
        return {"ok": False, "sig": None, "kind": "geom_missing_field",
                "reason": f"选择器 {sel} 的几何字段不完整：{g!r}（需要 [x, y, w, h]）"}
    x, y, w, h = (int(round(float(v))) for v in g[:4])
    if sel in INSET_SELECTORS:
        clip = box.get(CLIP_SELECTOR)
        if not (isinstance(clip, (list, tuple)) and len(clip) >= 4
                and all(v is not None for v in clip[:4])):
            return {"ok": False, "sig": None, "kind": "geom_clip_missing",
                    "reason": f"inset 元素 {sel} 找不到可用的裁剪区 {CLIP_SELECTOR}"
                              f"（实测 {clip!r}）；无法把绝对 y 换算成相对偏移——按失败处理"}
        clip_y = int(round(float(clip[1])))
        return {"ok": True, "sig": [x, y - clip_y, w, h], "kind": None, "reason": ""}
    return {"ok": True, "sig": [x, w], "kind": None, "reason": ""}


def diff_geom(view: str, ga: dict, gb: dict) -> list[dict]:
    """比较两快照的 geom 段，返回差异列表（空 = 几何无漂移）。"""
    ga, gb = (ga or {}), (gb or {})
    diffs = []
    for k in sorted(set(ga) | set(gb)):
        sa, sb = geom_sig(k, ga), geom_sig(k, gb)
        if not sa["ok"] or not sb["ok"]:
            src = sa if not sa["ok"] else sb
            diffs.append({"view": view, "kind": src["kind"], "sel": k, "reason": src["reason"],
                          "before": ga.get(k), "after": gb.get(k),
                          "sig_before": sa["sig"], "sig_after": sb["sig"]})
            continue
        if sa["sig"] != sb["sig"]:
            diffs.append({"view": view, "kind": "geom_changed", "sel": k,
                          "reason": (f"几何签名变化（inset 元素比较 [x, y-clipY, w, h]；"
                                     f"普通容器比较 [x, w]）"),
                          "before": ga.get(k), "after": gb.get(k),
                          "sig_before": sa["sig"], "sig_after": sb["sig"]})
    return diffs


def diff_all(A: dict, B: dict) -> list[dict]:
    """全量契约 diff：ids / probes / reqs / attrs / geom。"""
    diffs = []
    for v in sorted(set(A) | set(B)):
        a1, b1 = A.get(v, {}), B.get(v, {})
        for key in ("ids", "probes", "reqs"):
            sa, sb = set(a1.get(key) or []), set(b1.get(key) or [])
            if sa != sb:
                removed = sorted(sa - sb)
                if key == "reqs":
                    diffs.append({"view": v, "kind": key, "added": sorted(sb - sa),
                                  "removed": removed})
                elif removed:
                    diffs.append({"view": v, "kind": key, "removed": removed})
        aa, bb = a1.get("attrs", {}), b1.get("attrs", {})
        for k in sorted(set(aa) | set(bb)):
            if set(aa.get(k) or []) != set(bb.get(k) or []):
                removed = sorted(set(aa.get(k) or []) - set(bb.get(k) or []))
                if removed:
                    diffs.append({"view": v, "kind": "attr:" + k, "removed": removed})
        diffs.extend(diff_geom(v, a1.get("geom"), b1.get("geom")))
    return diffs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default=str(BASE))
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    if not Path(a.baseline).exists():
        print(json.dumps({"gate": "G-R53-10", "ok": False,
                          "error": f"基线不存在：{a.baseline}"}, ensure_ascii=False))
        return 1
    import r53_contract as C
    tmp = ROOT / ".work" / "r53" / "contract" / "current.json"
    rc = C.take(str(tmp), a.port)
    if rc == 3:
        print(json.dumps({"gate": "G-R53-10", "skipped": "browser unavailable"}, ensure_ascii=False))
        return 3
    A = json.loads(Path(a.baseline).read_text(encoding="utf-8"))
    B = json.loads(tmp.read_text(encoding="utf-8"))
    diffs = diff_all(A, B)
    geom_diffs = [d for d in diffs if str(d.get("kind", "")).startswith("geom")]
    res = {"gate": "G-R53-10", "ok": not diffs, "diffs": diffs[:100], "n": len(diffs),
           "geom_diffs": geom_diffs[:100], "geom_n": len(geom_diffs),
           "baseline": str(a.baseline), "current": str(tmp),
           "policy": {"inset": list(INSET_SELECTORS), "clip": CLIP_SELECTOR,
                      "inset_sig": "[x, y-clipY, w, h]",
                      "container_sig": "[x, w]",
                      "approved": "inset 元素整体 y 位移（工具条收敛）不算漂移，x/w/h/clip 变化仍失败"}}
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(txt, encoding="utf-8")
        print(json.dumps({"gate": res["gate"], "ok": res["ok"], "n": len(diffs),
                          "geom_n": len(geom_diffs), "json": a.json}, ensure_ascii=False))
    else:
        print(txt)
    return 0 if not diffs else 1


if __name__ == "__main__":
    raise SystemExit(main())
