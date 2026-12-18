#!/usr/bin/env python3
"""R53：样式/几何/对比度基线审计（P0-06；G-R53-01/04/05 的基线数据）。

输出 `.work/r53/evidence/style-baseline.json`：
  · 每视图 × 每视口：元素越界、边框数、字号/圆角分布、主行动计数
  · 关键选择器 computed style（弱文字/正文/按钮/卡片/表格…）
  · 对比度抽样（弱文字、禁用、主按钮、徽标、正文）
  · CSS 静态债务（hex/rgba/!important/媒体查询/fallback/字号/圆角种类）
用法：python3 scripts/r53_style_audit.py [--out PATH] [--port 8788]
浏览器不可用 → 输出 skipped 并退出 3。
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
CSS = ROOT / "web" / "css" / "app.css"
VIEWS = ["papers", "ask", "survey", "notes", "recommend", "settings"]
READER = "reader?doc=ml.multimodal%2F2501.07451&page=3"
SELS = ["#topbar", "#nav button.active", "#topstat", "#p-count", ".card", ".card h4",
        "button.primary", "button[disabled]", "#view-survey .sv-article p",
        ".rail .tgt", ".rail .card", ".form-row", ".set-grid", ".pager", ".badge",
        ".badge.new", ".chip", "#toast"]


def css_stats() -> dict:
    s = CSS.read_text(encoding="utf-8")
    hexes = re.findall(r"#[0-9a-fA-F]{3,8}\b", s)
    rgba = re.findall(r"rgba?\([^)]*\)", s)
    sizes = sorted({float(m) for m in re.findall(r"font-size:\s*([\d.]+)px", s)})
    radii = sorted({m for m in re.findall(r"border-radius:\s*([^;]+);", s)})
    return {"lines": len(s.splitlines()), "hex": len(hexes), "hex_unique": len(set(hexes)),
            "rgba": len(rgba), "important": s.count("!important"),
            "media": len(re.findall(r"@media", s)),
            "fallback": len(re.findall(r"var\([^)]*,[^)]*\)", s)),
            "font_sizes": sizes, "font_size_kinds": len(sizes),
            "radius_kinds": len(radii), "radii": radii[:20]}


def audit(port: int) -> dict:
    from r53_browser import Browser
    out = {"css": css_stats(), "views": {}, "console_errors": [],
           "contrast": {}, "reader": {}}
    pairs = [("#p-count", None), ("#topstat", None), ("button[disabled]", None),
             ("button.primary", None), (".badge", None), (".badge.new", None),
             ("#view-survey .sv-article p", None)]
    try:
        with Browser(port) as b:
            for v in VIEWS:
                out["views"][v] = {}
                for w in (1920, 1440, 768, 390):
                    b.viewport(w, 844 if w < 800 else (1080 if w >= 1900 else 900))
                    b.goto(v, 2200)
                    out["views"][v][str(w)] = b.metrics()
            # 阅读器
            b.viewport(1440, 900); b.goto(READER, 5000)
            out["reader"]["1440"] = b.metrics()
            # 关键选择器 + 对比度（在 papers/survey 页）
            b.viewport(1440, 900); b.goto("papers", 2200)
            out["computed_papers"] = b.computed(SELS)
            b.goto("survey", 2600)
            out["computed_survey"] = b.computed(["#view-survey .sv-article",
                                                 "#view-survey .sv-article p",
                                                 ".sv-bar", ".sv-meta"])
            for sel in [p[0] for p in pairs]:
                c = b.contrast(sel)
                if c:
                    out["contrast"][sel] = c
            out["console_errors"] = b.console_errors
    except RuntimeError as e:
        return {"skipped": str(e)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=".work/r53/evidence/style-baseline.json")
    ap.add_argument("--port", type=int, default=8788)
    a = ap.parse_args()
    res = audit(a.port)
    p = Path(a.out); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    if res.get("skipped"):
        print(json.dumps(res, ensure_ascii=False)); return 3
    print(json.dumps({"ok": True, "out": a.out, "css": res["css"],
                      "overflow": {v: {w: res["views"][v][w]["overflowCount"] for w in res["views"][v]}
                                   for v in res["views"]},
                      "contrast": res["contrast"], "errors": len(res["console_errors"])},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
