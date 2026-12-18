#!/usr/bin/env python3
"""第三十二轮（v1.33.0）视觉/几何取证：截图 + 尺寸量测（供 flash 视觉专员复核）。

为什么要单独写：本轮 5 条里有 3 条是**界面表现**（顶栏换行、引用下拉、经典渠道标识、切片红黄点），
而 `qa browser` 的 V 门只查"元素在不在/点得动"。这里补两件事：
  ① **几何量测**（顶栏是否单行、是否溢出、下拉菜单是否在视口内）—— 可机器判定，不靠眼睛；
  ② **截图**（给视觉专员看），每视图一张，控制在 4 张（成本纪律）。

用法：
    PYTHONPATH=.pylibs:. python3 scripts/vis_round32.py           # 默认 1500×1000
    PYTHONPATH=.pylibs:. python3 scripts/vis_round32.py --narrow  # 追加 390 宽（顶栏挤压测试）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]
OUT = ROOT / "data" / "qa" / "shots"
BASE = "http://127.0.0.1:8788/"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--narrow", action="store_true")
    ap.add_argument("--port", default="")
    a = ap.parse_args()
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright"))
    from zjnote.config import load_settings
    from zjnote.qa import browser as B

    s = load_settings()
    ld, err = B._ensure_libs(s)
    if ld:
        os.environ["LD_LIBRARY_PATH"] = ld + (":" + os.environ["LD_LIBRARY_PATH"]
                                              if os.environ.get("LD_LIBRARY_PATH") else "")
    base = f"http://127.0.0.1:{a.port}/" if a.port else BASE
    OUT.mkdir(parents=True, exist_ok=True)
    res: dict = {"base": base, "shots": [], "measure": {}}

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
        page = ctx.new_page()
        page.goto(base, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)

        def shot(name: str) -> str:
            p = OUT / f"r32_{name}.png"
            page.screenshot(path=str(p))
            res["shots"].append(str(p.relative_to(ROOT)))
            return str(p)

        # ---- ① 顶栏：单行 + 不溢出（先量"无任务"，再注入 3 个任务条重量一次）----
        def topstat() -> dict:
            return page.evaluate("""() => {
                const el = document.getElementById('topstat');
                const bar = document.getElementById('taskbar');
                if (!el) return {missing: true};
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return {w: Math.round(r.width), h: Math.round(r.height),
                        sw: el.scrollWidth, cw: el.clientWidth,
                        lh: Math.round(parseFloat(cs.lineHeight) || 0),
                        text: (el.innerText || '').replace(/\\s+/g, ' ').trim(),
                        bar_h: bar ? Math.round(bar.getBoundingClientRect().height) : 0};
            }""")

        res["measure"]["topstat_idle"] = topstat()
        shot("01_home")
        # 真实形态：`#taskbar` 是**一个按钮**（`hidden` → 有任务才显示），文案在 `#taskbar-text`。
        # 这里按真实形态把它显示出来并填最长的那类文案（"导入 3 篇 · 第 2/3 · 正在解析 PDF"）。
        page.evaluate("""() => {
            const bar = document.getElementById('taskbar');
            const t = document.getElementById('taskbar-text');
            if (!bar) return;
            bar.hidden = false;
            if (t) t.textContent = '导入 3 篇 · 2/3 · 正在解析 PDF（大文件可能较慢）';
        }""")
        page.wait_for_timeout(400)
        res["measure"]["topstat_with_tasks"] = topstat()
        shot("02_topbar_tasks")

        # ---- ② 文献池：卡片上的「文献引用 ▾」下拉 ----
        page.evaluate("() => { location.hash = '#papers'; }")
        page.wait_for_timeout(400)
        page.evaluate("() => { document.querySelector('#nav button[data-view=\"papers\"]').click(); }")
        page.wait_for_timeout(3000)
        cite = {"ok": False}
        try:
            btn = page.query_selector('[data-act="cite"]')
            if btn:
                btn.click()
                page.wait_for_timeout(1500)
                cite = page.evaluate("""() => {
                    const m = document.querySelector('[data-citemenu]:not([hidden])');
                    if (!m) return {ok: false, why: 'menu 没打开'};
                    const r = m.getBoundingClientRect();
                    return {ok: true, items: m.querySelectorAll('[data-cite]').length,
                            labels: [...m.querySelectorAll('[data-cite]')].map(b => b.textContent.trim()),
                            in_viewport: r.top >= 0 && r.bottom <= innerHeight + 1};
                }""")
        except Exception as e:                                   # noqa: BLE001
            cite = {"ok": False, "why": f"{type(e).__name__}: {e}"}
        res["measure"]["cite_menu"] = cite
        shot("03_cite_menu")

        # ---- ③ 设置页：术语表增强翻译 ----
        try:
            page.evaluate("() => { document.querySelector('#nav button[data-view=\"settings\"]').click(); }")
            page.wait_for_timeout(2500)
            page.evaluate("""() => {
                const el = document.getElementById('set-doc-terms');
                if (el && el.scrollIntoView) el.scrollIntoView({block: 'center'});
            }""")
            page.wait_for_timeout(600)
            res["measure"]["doc_terms_ui"] = page.evaluate("""() => {
                const cb = document.getElementById('set-doc-terms');
                const sel = document.getElementById('set-doc-terms-think');
                return {checkbox: !!cb, checked: cb ? cb.checked : null,
                        select: !!sel, options: sel ? [...sel.options].map(o => o.value) : []};
            }""")
        except Exception as e:                                   # noqa: BLE001
            res["measure"]["doc_terms_ui"] = {"error": f"{type(e).__name__}: {e}"}
        shot("04_settings_terms")

        # ---- ④ 综述页：切片行的"未纳入数（红）/ 总数" ----
        try:
            page.evaluate("() => { document.querySelector('#nav button[data-view=\"survey\"]').click(); }")
            page.wait_for_timeout(3500)
            res["measure"]["churn"] = page.evaluate("""() => {
                const el = document.querySelector('.slice.on .churn-new')
                        || document.querySelector('.churn-new');
                const row = el ? el.closest('tr,div') : null;
                const all = [...document.querySelectorAll('.churn-new')].slice(0, 40)
                    .map(x => x.textContent.trim());
                return {found: !!el, value: el ? el.textContent.trim() : '',
                        color: el ? getComputedStyle(el).color : '',
                        nonzero: all.filter(v => v !== '0').slice(0, 8),
                        row: row ? (row.innerText || '').replace(/\\s+/g,' ').slice(0, 90) : ''};
            }""")
        except Exception as e:                                   # noqa: BLE001
            res["measure"]["churn"] = {"error": f"{type(e).__name__}: {e}"}
        shot("05_survey_slices")

        if a.narrow:
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(1200)
            res["measure"]["topstat_390"] = topstat()
            shot("06_narrow")

        ctx.close()
        browser.close()

    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
