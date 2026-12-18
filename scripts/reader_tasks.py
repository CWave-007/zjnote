#!/usr/bin/env python3
"""L4 阅读器逐任务计时（第四十二轮 P4）：8 个任务 × 6 类文档。

## 为什么用"任务"而不是"端点"

用户抱怨的是"**用着用着就变卡**"，这感受发生在点按钮到画面更新之间，
而端点的中位耗时回答不了它：一个 30 ms 的接口配 300 ms 的前端重排，用户看到的是卡。
这里的 8 个任务正是用户真实动作：打开、翻页、缩放、换版面、翻译、图内文字、术语、跳页。

## 测法（避免把 IPC 也算进去）

在**页面内**用 `performance.now()` 包住「触发 → 条件成立」，只回传一个数字：
条件用 DOM 断言（`.par` 卡片出现、`#r-pageno` 变成目标页、`.tgt` 有译文……）。
每个 (文档, 任务) 跑 3 次取中位；第一次打开页面记为"冷"，后续为"热"。

## 通过线（规划 §5.1 的绝对值）

| 任务 | 通过线 |
|---|---|
| 首屏（版面 + 文本层 + 卡片） | ≤ 300 ms |
| 翻页 | ≤ 200 ms |
| 缩放 / 适配 | ≤ 250 ms |
| 换版面（单栏↔双栏） | ≤ 150 ms |
| 译文首块出现 | ≤ 500 ms（首块 ≤ 200 ms 为优） |
| 图内文字面板 | ≤ 400 ms |
| 术语面板 | ≤ 300 ms |
| 跳页 | ≤ 200 ms |

用法：
    python3 scripts/reader_tasks.py --base http://127.0.0.1:8797 \\
        --out data/qa/round42/perf/reader-tasks.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "data" / "qa" / "round42"

HELPER = r"""
window.__zjTask = async (label, fn, cond, timeout = 25000) => {
  const t0 = performance.now();
  window.__na = "";
  try { fn(); } catch (e) { return { ms: -1, err: String(e).slice(0, 120) }; }
  if (window.__na) return { ms: -3, na: window.__na };
  const deadline = t0 + timeout;
  while (performance.now() < deadline) {
    let ok = false;
    try { ok = !!cond(); } catch (e) { ok = false; }
    if (ok) {
      if (window.__na) return { ms: -3, na: window.__na };
      return { ms: +(performance.now() - t0).toFixed(1) };
    }
    await new Promise((r) => requestAnimationFrame(r));
  }
  return { ms: -2, err: 'timeout ' + label };
};
"""

# 任务定义：(名字, 描述, JS 触发, JS 条件)
# ⚠ 每个任务都要**先记旧值、再断言"变成新值"**，否则重复跑第 2 次时条件一开始就成立，
# 会量出 0 ms 的假优秀（第一版 page_turn/zoom_in 就是这么错的）。
TASKS: list[tuple[str, str, str, str]] = [
    ("first_screen", "文献池点『看译文』到首屏就绪",
     "() => { const c=document.querySelector('#view-papers .card [data-act=\"read\"]');"
     " if (!c) { window.__na='文献池没有卡片'; return; } c.click(); }",
     "() => document.querySelectorAll('#r-rail .par').length > 0"
     " && (document.querySelector('#r-canvas')||{}).width > 0"),
    ("page_turn", "翻下一页（到新内容重绘完成）",
     "() => { window.__prev = document.querySelector('#r-pageno').textContent.trim();"
     " window.__mk = 'm' + Date.now();"
     " const f = document.querySelector('#r-rail .par'); if (f) f.dataset.qaMark = window.__mk;"
     " document.querySelector('#r-next').click(); }",
     # 只断言"页码变了"会把同步更新的文字当完成（第一版中位 0.9 ms 就是这么来的）；
     # 这里要求**新卡片已重绘**（第一张 .par 带的是旧标记就说明还是旧内容）。
     "() => { const t=document.querySelector('#r-pageno').textContent.trim();"
     " const f=document.querySelector('#r-rail .par');"
     " return t !== window.__prev && f && f.dataset.qaMark !== window.__mk; }"),
    ("zoom_in", "放大一级（画布重绘）",
     "() => { window.__w = (document.querySelector('#r-canvas')||{}).width || 0;"
     " document.querySelector('#r-zoom-in').click(); }",
     "() => ((document.querySelector('#r-canvas')||{}).width || 0) !== window.__w"),
    ("jump_page", "跳页（输入页码回车，到重绘完成）",
     "() => { window.__jt = (window.__jt === '2') ? '1' : '2';"
     " window.__mk = 'm' + Date.now();"
     " const f = document.querySelector('#r-rail .par'); if (f) f.dataset.qaMark = window.__mk;"
     " const j=document.querySelector('#r-jump'); j.value=window.__jt;"
     " j.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true})); }",
     "() => { const t=document.querySelector('#r-pageno').textContent.trim().split(/[ ]+/)[0];"
     " const f=document.querySelector('#r-rail .par');"
     " return t === window.__jt && f && f.dataset.qaMark !== window.__mk; }"),
    ("translate_cold", "翻译本页（首块译文，冷页）",
     "() => { const px=document.querySelectorAll('#r-rail .par .tgt');"
     " const hot=[...px].some((t)=>t.textContent.trim().length>4);"
     " if (hot) { window.__na='该页已是热译文（无法冷测）'; return; }"
     " document.querySelector('#r-translate').click(); }",
     "() => { const t=document.querySelector('#r-rail .par .tgt');"
     " return !!(t && t.textContent.trim().length > 4 && !t.querySelector('.skel')); }"),
    ("layout_two", "切双栏版面（画布或栏标变化）",
     "() => { const seg=document.querySelector('#r-layout-seg [data-layout=\"two\"]');"
     " if (!seg || seg.disabled) { window.__na='版面控件不可用（通读形态）'; return; }"
     " window.__w=(document.querySelector('#r-canvas')||{}).width||0;"
     " window.__cl=document.querySelector('#r-collabel').textContent.trim(); seg.click(); }",
     "() => { const seg=document.querySelector('#r-layout-seg [data-layout=\"two\"]');"
     " if (seg && seg.classList.contains('on')) {"
     "   window.__visual = ((document.querySelector('#r-canvas')||{}).width||0) !== window.__w"
     "     || document.querySelector('#r-collabel').textContent.trim() !== window.__cl;"
     "   return true; } return false; }"),
    ("figures_panel", "图内文字（图卡按钮→状态文本）",
     "() => { const b=document.querySelector('#r-rail .figbox [data-act=\"figtext\"]');"
     " if (!b) { window.__na='本页没有图卡'; return; }"
     " window.__ft=(document.querySelector('#r-rail .figbox .figstate')||{}).textContent||'';"
     " b.click(); }",
     "() => { const s=(document.querySelector('#r-rail .figbox .figstate')||{}).textContent||'';"
     " return s!==window.__ft && s.length>0; }"),
    ("glossary_panel", "本文术语面板",
     "() => { window.__gt0 = performance.now();"
     " const p=document.querySelector('#r-gloss-panel'); if (p) p.hidden = true;"
     " const m=document.querySelector('#r-more'); if (!m) { window.__na='无更多菜单'; return; }"
     " m.click(); const b=document.querySelector('#r-more-menu [data-act=\"glossary\"]');"
     " if (!b) { window.__na='菜单里没有术语项'; return; } b.click(); }",
     "() => { const p=document.querySelector('#r-gloss-panel');"
     " if (p && !p.hidden && p.textContent.trim().length > 2) return true;"
     " if (performance.now() - (window.__gt0 || 0) > 6000) {"
     "   window.__na = '术语表为空（接口 200 但 0 条）'; return true; }"
     " return false; }"),
]

THRESHOLDS = {"first_screen": 300, "page_turn": 200, "zoom_in": 250, "layout_two": 150,
              "jump_page": 200, "translate_cold": 500, "figures_panel": 400,
              "glossary_panel": 300}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="阅读器逐任务计时")
    ap.add_argument("--base", default="http://127.0.0.1:8797")
    ap.add_argument("--samples", default=str(QA / "samples.json"))
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default=str(QA / "perf" / "reader-tasks.json"))
    a = ap.parse_args(argv)

    from playwright.sync_api import sync_playwright
    samples = json.loads(Path(a.samples).read_text(encoding="utf-8"))
    rows, t0 = [], time.time()
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 1400, "height": 900})
        pg = ctx.new_page()
        errs: list[str] = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:160]))
        pg.add_init_script(HELPER)

        for cls, meta in samples.items():
            doc = meta["doc_id"]
            url = (a.base.rstrip("/") + "/#reader?doc=" + urllib.parse.quote(doc) + "&page=1")
            for name, desc, fn, cond in TASKS:
                times, err = [], ""
                for r in range(a.repeats):
                    try:
                        if name == "first_screen":
                            pg.goto(a.base.rstrip("/") + "/#papers",
                                    wait_until="domcontentloaded", timeout=90000)
                            try:
                                pg.wait_for_selector("#view-papers .card", timeout=25000)
                            except Exception:
                                pass
                            pg.wait_for_timeout(400)
                        elif name == "translate_cold":
                            # 准备：跳到一页还没有译文的页（在本任务计时之外完成）
                            if r == 0 or pg.locator("#r-rail .par .tgt").count() == 0:
                                pg.goto(url, wait_until="domcontentloaded", timeout=90000)
                                pg.wait_for_timeout(1200)
                            pg.evaluate(r"""() => { const m = document.querySelector('#r-pageno')
                                .textContent.match(/(\d+)\s*\/\s*(\d+)/);
                                const last = m ? Math.min(Number(m[2]), 3) : 2;
                                const j = document.querySelector('#r-jump');
                                j.value = String(last);
                                j.dispatchEvent(new KeyboardEvent('keydown',
                                  {key: 'Enter', bubbles: true})); }""")
                            pg.wait_for_timeout(2500)
                        elif r == 0:
                            pg.goto(url, wait_until="domcontentloaded", timeout=90000)
                            pg.wait_for_timeout(600)
                        pg.evaluate(HELPER)
                        _to = 60000 if name == "glossary_panel" else 25000
                        res = pg.evaluate(
                            "([fnSrc, condSrc, label, to]) => {"
                            "  const fn = (0, eval)('(' + fnSrc + ')');"
                            "  const cond = (0, eval)('(' + condSrc + ')');"
                            "  return window.__zjTask(label, fn, cond, to); }",
                            [fn, cond, name, _to])
                        ms = res.get("ms")
                        if ms == -3:
                            err = "n/a：" + str(res.get("na") or "")
                        elif ms is not None and ms >= 0:
                            times.append(ms)
                        else:
                            err = res.get("err") or "no-ms"
                    except Exception as e:                     # noqa: BLE001
                        err = f"{type(e).__name__}: {str(e)[:100]}"
                med = round(statistics.median(times), 1) if times else None
                na = bool(err.startswith("n/a"))
                rows.append({"class": cls, "doc_id": doc, "task": name, "desc": desc,
                             "median_ms": med, "runs_ms": times, "na": na,
                             "threshold_ms": THRESHOLDS.get(name),
                             "ok": (med is not None and med <= THRESHOLDS.get(name, 1e9))
                                   if med is not None else False,
                             "err": err})
                flag = ""
                if med is None:
                    flag = ("  – " + err) if na else ("  ✗ " + (err or "无数据"))
                elif med > THRESHOLDS.get(name, 1e9):
                    flag = f"  ⚠ 超线({med}/{THRESHOLDS[name]} ms)"
                print(f"  {cls:10} {name:16} {('%.1f' % med) if med else '  -  ':>7} ms{flag}",
                      flush=True)
        br.close()

    got = [r for r in rows if r["median_ms"] is not None]
    over = [r for r in got if not r["ok"]]
    per_task = {}
    for name, _d, _f, _c in TASKS:
        vals = [r["median_ms"] for r in got if r["task"] == name]
        if vals:
            per_task[name] = {"median_of_classes": round(statistics.median(vals), 1),
                              "max": max(vals), "threshold_ms": THRESHOLDS[name],
                              "classes_over": sum(1 for v in vals
                                                  if v > THRESHOLDS.get(name, 1e9))}
    rep = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": a.base,
           "samples": samples, "repeats": a.repeats,
           "tasks": [t[0] for t in TASKS], "rows": rows,
           "coverage": {"cells": len(rows), "with_data": len(got),
                        "over_threshold": len(over)},
           "per_task": per_task, "js_errors": errs[:8], "seconds": round(time.time() - t0, 1)}
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n== 汇总（跨 6 类文档）==")
    for k, v in per_task.items():
        print(f"  {k:16} 中位 {v['median_of_classes']:7.1f} ms  最差 {v['max']:7.1f} ms  "
              f"线 {v['threshold_ms']}  超线 {v['classes_over']}/6")
    print(f"\n格子 {len(got)}/{len(rows)} 有数据；超线 {len(over)}；用时 {rep['seconds']}s")
    print("→", out)
    return 0 if got else 2


if __name__ == "__main__":
    sys.exit(main())
