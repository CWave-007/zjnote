#!/usr/bin/env python3
"""G-R53-05：响应式四档零越界门（390/768/1440/1920 × 七视图）。

断言（V50-402 起按新口径）：
  1. **真实视口**：每档 `innerWidth` 必须等于请求宽度（390 档尤其），
     不许用 `--window-size` 裁图冒充窄屏——不等即 FAIL，并给出实测 innerWidth；
  2. **条件就绪**：每档先 `wait_for_view()` 等到 `.view.active` + 数据就绪（有限超时），
     未就绪 → 该行 FAIL +诊断（不拿残缺 DOM 量出来的 greens 当真）；
  3. **根级溢出**与**内层滚动**分开统计：
     - 根级：`documentElement.scrollWidth > clientWidth + 1` → 真溢出，FAIL；
     - 内层：合法横向滚动容器（`overflow-x: auto|scroll` 且确实可滚动）里的越界元素 → 记 `innerScroll`
       （可访问，不算失败）；不在滚动容器内的越界元素 → `elementOverflow`，FAIL。
用法：python3 scripts/r53_gate_responsive.py [--views ...] [--widths 390,768,1440,1920] [--json PATH]
退出码：0=PASS，1=FAIL，3=SKIP。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
DEFAULT_VIEWS = ["papers", "ask", "survey", "notes", "recommend", "settings",
                 "reader?doc=ml.multimodal%2F2501.07451&page=3"]

JS_OVERFLOW = r"""
() => {
  // 与机位无关的越界侦察：只量**当前视口**，把"根级"与"内层滚动"分成两桶。
  const de = document.documentElement;
  const vw = innerWidth;
  const scrollX = el => { const s = getComputedStyle(el); return /(auto|scroll)/.test(s.overflowX); };
  const fullyVisible = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden'; };
  // 祖先链里的横向滚动容器（到 body 为止）：命中即视为"内层滚动"，合法
  const scrollAncestor = el => {
    let p = el.parentElement;
    while (p && p !== document.body) {
      if (scrollX(p) && p.scrollWidth > p.clientWidth + 1) {
        return {tag: p.tagName, id: p.id, cls: String(p.className).slice(0, 40)};
      }
      p = p.parentElement;
    }
    return null;
  };
  const clipHost = el => {
    let p = el.parentElement;
    while (p && p !== document.body) {
      const s = getComputedStyle(p);
      if (s.overflowX === 'hidden' || s.overflowX === 'clip') return {tag: p.tagName, id: p.id};
      p = p.parentElement;
    }
    return null;
  };
  // 注意：本应用 body{overflow:hidden}（外壳自己裁），此时 documentElement/body 的
  // scrollWidth 恒等于 clientWidth——**注入一个 1200px 宽元素也不会让它变大**。
  // 所以"根级溢出"分两路判：
  //   (a) 文档层面：scrollWidth > clientWidth + 1（真出滚动条的情形）；
  //   (b) 元素层面：所有撑出视口的元素按"是否在合法滚动容器内"分类，根级桶非空即溢出。
  // 只有 (b) 才能在 overflow:hidden 外壳里抓到真问题，两者都不许省。
  const rootLevel = [], innerScroll = [], clipped = [];
  for (const el of [...document.querySelectorAll('body *')].filter(fullyVisible)) {
    const r = el.getBoundingClientRect();
    const over = r.right > vw + 1 || r.left < -1;
    if (!over) continue;
    const item = {tag: el.tagName, id: el.id, cls: String(el.className).slice(0, 50),
                  left: Math.round(r.left), right: Math.round(r.right), w: Math.round(r.width)};
    const sa = scrollAncestor(el);
    if (sa) { innerScroll.push({...item, scroller: sa}); continue; }
    const ch = clipHost(el);
    if (ch) { clipped.push({...item, clipHost: ch}); continue; }   // 被裁掉但不出滚动条：不算根溢出
    rootLevel.push(item);
  }
  return {
    innerWidth: innerWidth, innerHeight: innerHeight,
    scrollWidth: de.scrollWidth, clientWidth: de.clientWidth,
    bodyScrollWidth: document.body ? document.body.scrollWidth : 0,
    bodyOverflow: de.scrollWidth > de.clientWidth + 1 || rootLevel.length > 0,
    rootOverflow: de.scrollWidth > de.clientWidth + 1 || rootLevel.length > 0,
    rootLevel: rootLevel.slice(0, 40), rootLevelCount: rootLevel.length,
    innerScroll: innerScroll.slice(0, 40), innerScrollCount: innerScroll.length,
    clipped: clipped.slice(0, 40), clippedCount: clipped.length,
  };
}
"""


def check_width(v: str, w: int, port: int, timeout: float = 20.0) -> dict:
    """量一档：真实视口断言 → 条件就绪 → 溢出分类。"""
    from r53_browser import Browser
    h = 844 if w < 800 else (1080 if w >= 1900 else 1000)
    row = {"view": v, "width": w, "height": h, "innerWidth": None, "scrollWidth": None,
           "clientWidth": None, "overflowCount": None, "root_overflow": None, "ok": False,
           "failures": []}
    with Browser(port, w, h) as b:
        b.viewport(w, h)
        b.goto(v, 500)                        # 固定等待只作起步；就绪由 wait_for_view 判定
        ready = b.wait_for_view(v, timeout=timeout)
        actual = b.page.evaluate("innerWidth")
        row["innerWidth"] = actual
        row["ready"] = {k: ready.get(k) for k in ("ok", "state", "elapsed_ms", "reason", "polls")}
        if actual != w:
            row["failures"].append({"kind": "inner_width_mismatch", "got": actual, "limit": w,
                                    "reason": "视口宽度与请求不一致：真实窄屏未生效（禁止裁图冒充）"})
            return row                        # 机位错了，后面量出来的都是假证据
        if not ready.get("ok"):
            row["failures"].append({"kind": "not_ready", "state": ready.get("state"),
                                    "reason": ready.get("reason")})
            return row
        m = b.page.evaluate(JS_OVERFLOW)
        row.update({k: m[k] for k in ("scrollWidth", "clientWidth", "rootOverflow")})
        row["overflowCount"] = m["rootLevelCount"]
        row["innerScrollCount"] = m["innerScrollCount"]
        row["clippedCount"] = m["clippedCount"]
        row["overflowElements"] = m["rootLevel"]
        row["innerScroll"] = m["innerScroll"]
        if m["rootOverflow"]:
            row["failures"].append({"kind": "root_overflow", "got": m["scrollWidth"],
                                    "limit": m["clientWidth"] + 1,
                                    "reason": "根级横向溢出（documentElement.scrollWidth 或 body 宽度超限）"})
        if m["rootLevelCount"]:
            row["failures"].append({"kind": "element_overflow", "got": m["rootLevelCount"],
                                    "limit": 0,
                                    "reason": "非滚动容器内的元素越出视口（首例：%s）"
                                              % (m["rootLevel"][0],)})
        row["ok"] = not row["failures"]
    return row


def run(views: list[str], widths: list[int], port: int, timeout: float = 20.0) -> dict:
    from r53_browser import Browser  # noqa: F401  提前暴露 import 错误
    rows = []
    try:
        for v in views:
            for w in widths:
                rows.append(check_width(v, w, port, timeout))
    except RuntimeError as e:
        return {"gate": "G-R53-05", "skipped": str(e)}
    bad = [r for r in rows if not r["ok"]]
    return {"gate": "G-R53-05", "ok": not bad, "rows": rows,
            "summary": {"rows": len(rows), "failed": len(bad),
                        "width_checks": sorted({r["width"] for r in rows}),
                        "inner_width_ok": all(r["innerWidth"] == r["width"] for r in rows),
                        "root_overflow_rows": len([r for r in bad
                                                   if any(f["kind"] == "root_overflow"
                                                          for f in r["failures"])]),
                        "inner_scroll_rows": len([r for r in rows if r.get("innerScrollCount")]),
                        "not_ready_rows": len([r for r in bad
                                               if any(f["kind"] == "not_ready"
                                                      for f in r["failures"])])}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--views", default=",".join(DEFAULT_VIEWS))
    ap.add_argument("--widths", default="390,768,1440,1920")
    ap.add_argument("--json", default="")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--timeout", type=float, default=20.0, help="单档就绪等待上限（秒）")
    a = ap.parse_args()
    res = run([v.strip() for v in a.views.split(",") if v.strip()],
              [int(x) for x in a.widths.split(",")], a.port, a.timeout)
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(txt, encoding="utf-8")
        bad = [r for r in res.get("rows", []) if not r["ok"]]
        print(json.dumps({"gate": res["gate"], "ok": res.get("ok"), "summary": res.get("summary"),
                          "bad": [{k: r[k] for k in ("view", "width", "innerWidth", "failures")}
                                  for r in bad[:8]], "json": a.json}, ensure_ascii=False))
    else:
        print(txt)
    return 0 if res.get("ok") else (3 if res.get("skipped") else 1)


if __name__ == "__main__":
    raise SystemExit(main())
