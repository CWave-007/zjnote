#!/usr/bin/env python3
"""R53：DOM / 探针 / API 契约快照与对比（G-R53-00 / G-R53-10 的基础）。

抽取（浏览器内）：
  · 全部 `[id]`（含元素 tag/视图归属）
  · 全部 `data-*` 属性键与值集合
  · `window.__*` 探针名
  · 页面发出的 `/api/` 请求路径（资源计时）
  · 关键容器 rect（几何契约，阅读器几何另见 r53_geometry）
对比：added / removed / changed（集合差）。

用法：
    python3 scripts/r53_contract.py take --out .work/r53/contract/before.json
    python3 scripts/r53_contract.py cmp --before A --after B
退出码：0=一致；1=有差异；3=浏览器不可用（SKIP）。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

VIEWS = ["papers", "reader", "ask", "survey", "notes", "recommend", "settings"]
# 只取**阅读器/PDF 关键几何**（视觉 token/字号变化允许改顶栏高度；阅读器几何是硬契约）
GEOM = ["#r-canvas", "#r-pagebox", "#r-overlay", "#r-textlayer", "#pane-pdf", "#pane-text",
        "#r-rail", "#r-figures", "#r-split", "#r-clip"]
STATIC_ATTRS = ("data-view", "data-act", "data-mode", "data-layout", "data-tr", "data-x",
                "data-follow", "data-drawer-trigger", "data-k")

JS = r"""
(arg) => {
  const view = arg.view, geomSel = arg.geomSel, STATIC_ATTRS = arg.staticAttrs;
  const attrs = {};
  for (const el of document.querySelectorAll('*')) {
    for (const a of el.attributes) {
      if (a.name.startsWith('data-')) {
        attrs[a.name] = attrs[a.name] || [];
        // 稳定枚举属性才记值；其余只记“键存在”
        if (STATIC_ATTRS.includes(a.name) && a.value && attrs[a.name].length < 40
            && !attrs[a.name].includes(a.value)) attrs[a.name].push(a.value);
      }
    }
  }
  const ids = [...document.querySelectorAll('[id]')].map(e => e.id).sort();
  const probes = Object.keys(window).filter(k => k.startsWith('__')).sort();
  // 只记“页面启动时请求过的 API 路径模板”，不记顺序/次数
  const reqs = [...new Set(performance.getEntriesByType('resource')
    .map(e => e.name).filter(u => u.includes('/api/'))
    .map(u => u.replace(location.origin, '').split('?')[0]))].sort();
  const geom = {};
  for (const s of geomSel) {
    const el = document.querySelector(s);
    if (!el) { geom[s] = null; continue; }
    const r = el.getBoundingClientRect();
    geom[s] = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  }
  return {view, ids, attrs, probes, reqs, geom};
}
"""


def take(out: str, port: int = 8788) -> int:
    from r53_browser import Browser
    data = {}
    try:
        with Browser(port) as b:
            for v in VIEWS:
                b.viewport(1440, 900)
                b.goto(v, 2200)
                data[v] = b.page.evaluate(JS, {"view": v, "geomSel": GEOM, "staticAttrs": list(STATIC_ATTRS)})
    except RuntimeError as e:
        print(json.dumps({"skipped": str(e)}, ensure_ascii=False)); return 3
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": True, "out": out, "views": len(data)}, ensure_ascii=False))
    return 0


def _cmp_set(name: str, a, b) -> list:
    sa, sb = set(a or []), set(b or [])
    diff = []
    for x in sorted(sb - sa):
        diff.append({"kind": f"{name}.added", "value": x})
    for x in sorted(sa - sb):
        diff.append({"kind": f"{name}.removed", "value": x})
    return diff


def cmp(before: str, after: str) -> int:
    A = json.loads(Path(before).read_text(encoding="utf-8"))
    B = json.loads(Path(after).read_text(encoding="utf-8"))
    diffs = []
    for v in sorted(set(A) | set(B)):
        a, b = A.get(v, {}), B.get(v, {})
        diffs += [{"view": v, **d} for d in _cmp_set("ids", a.get("ids"), b.get("ids"))]
        diffs += [{"view": v, **d} for d in _cmp_set("probes", a.get("probes"), b.get("probes"))]
        diffs += [{"view": v, **d} for d in _cmp_set("reqs", a.get("reqs"), b.get("reqs"))]
        aa, bb = a.get("attrs", {}), b.get("attrs", {})
        for k in sorted(set(aa) | set(bb)):
            diffs += [{"view": v, **d} for d in _cmp_set("attr:" + k, aa.get(k), bb.get(k))]
        ga, gb = a.get("geom", {}), b.get("geom", {})
        for k in sorted(set(ga) | set(gb)):
            if ga.get(k) != gb.get(k):
                diffs.append({"view": v, "kind": "geom", "sel": k,
                              "before": ga.get(k), "after": gb.get(k)})
    print(json.dumps({"ok": not diffs, "diffs": diffs[:200], "n": len(diffs)},
                     ensure_ascii=False, indent=1))
    return 0 if not diffs else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("take"); t.add_argument("--out", required=True); t.set_defaults(fn=lambda a: take(a.out, a.port))
    c = sub.add_parser("cmp"); c.add_argument("--before", required=True); c.add_argument("--after", required=True)
    c.set_defaults(fn=lambda a: cmp(a.before, a.after))
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
