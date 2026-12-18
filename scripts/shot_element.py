#!/usr/bin/env python3
"""用 Playwright **按元素**截图（v1.29.0 / 第二十八轮，P5 配套）。

## 为什么不能用 `--screenshot`（本轮实测两次失败）

`zjnote.qa.render.probe` 用的是 headless Chrome CLI：`--screenshot=<path> --dump-dom`。
它只拍**视口首屏**，而阅读器的图卡/状态行/P5 的图上浮层都在页面下方：

* 滚动不生效（页面内 `scrollIntoView` 不影响 CLI 截图时刻的位置）；
* 探针读数与截图**不同步**——把窗口加到 1400×2600 让 `moreRect` 落在 y=391 后，
  按该坐标裁出来的区域**墨迹 0.00%**（截图里那块是空白），即两者量的是不同布局。

结论：**要在页面任意位置做像素级复核，必须用 Playwright 的元素截图**（`locator.screenshot()`），
它按元素自身的包围盒出图，与滚动位置无关。`qa/browser.py` 已经在用 Playwright，这里复用同一套。

## 用法

    python3 scripts/shot_element.py --url "#reader?doc=math.optimization%2F2609.30914&page=4&figtext=1" \\
        --click '#r-rail .figbox [data-act="figtext"]' --wait '.figzpanel' \\
        --selector '.figbox' --tag p5-card-p4

产物：`.work/shots/<tag>.png`（元素截图，可选 `--expand` 展开 `<details>` 后再拍）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="hash 路由，如 `#reader?doc=...&page=4`")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--selector", required=True, help="要截图的元素选择器")
    ap.add_argument("--click", default="", help="截图前点一下（可选）")
    ap.add_argument("--wait", default="", help="等这个选择器出现（可选）")
    ap.add_argument("--expand", action="store_true", help="展开所有 <details> 再截图")
    ap.add_argument("--tag", default="shot")
    ap.add_argument("--width", type=int, default=1400)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--timeout", type=int, default=45000)
    ap.add_argument("--settle", type=int, default=800,
                    help="等页面稳定（异步渲染会重建块，停太短会拍到半成品）")
    a = ap.parse_args()

    # 与 `qa/browser.py` 同一套启动姿势：浏览器路径 + 共享库路径都要先备好，
    # 否则 `pw.chromium.launch()` 直接报 "Executable doesn't exist"（第一次跑就这么挂的）。
    import os
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright"))
    try:
        from zjnote.qa.browser import _ensure_libs
        from zjnote.config import load_settings
        _ld, _err = _ensure_libs(load_settings())
        if _ld:
            os.environ["LD_LIBRARY_PATH"] = _ld + (":" + os.environ["LD_LIBRARY_PATH"]
                                                   if os.environ.get("LD_LIBRARY_PATH") else "")
    except Exception as _e:                                  # noqa: BLE001
        print(f"[warn] 库路径准备失败 {type(_e).__name__}: {_e}")

    from playwright.sync_api import sync_playwright

    out = ROOT / ".work" / "shots"
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"{a.tag}.png"
    png.unlink(missing_ok=True)
    url = f"http://127.0.0.1:{a.port}/{a.url}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": a.width, "height": a.height})
        page.goto(url, wait_until="domcontentloaded", timeout=a.timeout)
        if a.click:
            try:
                page.locator(a.click).first.click(timeout=a.timeout)
            except Exception as e:                      # noqa: BLE001
                print(f"[warn] 点击失败 {type(e).__name__}: {str(e)[:120]}")
        if a.wait:
            try:
                page.wait_for_selector(a.wait, timeout=a.timeout, state="attached")
            except Exception as e:                      # noqa: BLE001
                print(f"[warn] 等待 {a.wait} 失败 {type(e).__name__}: {str(e)[:120]}")
        page.wait_for_timeout(a.settle)
        if a.expand:
            page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
            page.wait_for_timeout(300)
        loc = page.locator(a.selector).first
        try:
            loc.scroll_into_view_if_needed(timeout=8000)
        except Exception:                               # noqa: BLE001
            pass
        loc.screenshot(path=str(png))
        info = loc.bounding_box() or {}
        browser.close()
    if not png.exists():
        print("[fail] 没有生成截图")
        return 1
    print(f"[out] {png.relative_to(ROOT)}  box={info}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
