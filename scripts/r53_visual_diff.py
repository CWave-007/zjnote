#!/usr/bin/env python3
"""R53：截图像素对比（G-R53-06 的基线工具）。

用法：
    python3 scripts/r53_visual_diff.py --before DIR_OR_PNG --after DIR_OR_PNG --out diff.json
    python3 scripts/r53_visual_diff.py --allowlist allow.json ...   # 允许白名单内的变化
输出 JSON：{pairs:[{name,ratio,changed,bbox}], ok, skipped}
规则：同名文件成对；ratio = 变化像素 / 总像素；allowlist 可为 {"view": 0.15} 或
{"pairs": {"papers-1440.png": 0.2}}；未列出的 pair 要求 ratio == 0（严格）。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path

try:
    from PIL import Image, ImageChops
    import numpy as np
except Exception as e:                                           # noqa: BLE001
    print(json.dumps({"skipped": f"PIL/numpy 不可用：{type(e).__name__}: {e}"}, ensure_ascii=False))
    raise SystemExit(3)


def _pairs(before: Path, after: Path):
    if before.is_file() and after.is_file():
        return [(before.name, before, after)]
    out = []
    for p in sorted(before.glob("*.png")):
        q = after / p.name
        if q.exists():
            out.append((p.name, p, q))
    return out


def diff(before: str, after: str, allow: dict | None = None) -> dict:
    allow = allow or {}
    pairs = _pairs(Path(before), Path(after))
    rows = []
    for name, p, q in pairs:
        a = Image.open(p).convert("RGB"); b = Image.open(q).convert("RGB")
        if a.size != b.size:
            rows.append({"name": name, "ratio": 1.0, "changed": -1,
                         "note": f"size {a.size} != {b.size}"})
            continue
        d = np.asarray(ImageChops.difference(a, b)).astype("uint16").sum(axis=2)
        changed = int((d > 8).sum()); total = d.size
        ratio = changed / total if total else 0.0
        bbox = None
        if changed:
            ys, xs = np.where(d > 8)
            bbox = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
        lim = float(allow.get("pairs", {}).get(name, allow.get("default", 0.0)))
        rows.append({"name": name, "ratio": round(ratio, 6), "changed": changed,
                     "limit": lim, "pass": ratio <= lim, "bbox": bbox})
    skipped = allow.get("skipped", [])
    return {"ok": all(r.get("pass", False) for r in rows), "pairs": rows,
            "skipped": skipped, "n": len(rows)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", required=True); ap.add_argument("--after", required=True)
    ap.add_argument("--out", default=""); ap.add_argument("--allowlist", default="")
    a = ap.parse_args()
    allow = json.loads(Path(a.allowlist).read_text(encoding="utf-8")) if a.allowlist else {}
    res = diff(a.before, a.after, allow)
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(txt, encoding="utf-8")
        print(json.dumps({"ok": res["ok"], "n": res["n"], "out": a.out}, ensure_ascii=False))
    else:
        print(txt)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
