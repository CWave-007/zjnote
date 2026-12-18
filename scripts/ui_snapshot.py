#!/usr/bin/env python3
"""ui_snapshot.py —— 打开真实页面截几张图，供**视觉复核**（第四十三轮 D37）。

为什么单独写一个：`ui_controls.py` 是"点遍所有控件"的重型扫描，而这次要的是
"把用户看到的界面**原样**拍下来"——包括设置页两个来源的状态徽标、是否有红色横幅、
按钮"测试连接"的真实返回文案。截图路径：`data/qa/availability/shots/`。

用法：
  python3 scripts/ui_snapshot.py [--base http://127.0.0.1:8788] [--test-conn]
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "qa" / "availability" / "shots"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="截取真实界面截图（设置页来源状态等）")
    ap.add_argument("--base", default="http://127.0.0.1:8788")
    ap.add_argument("--test-conn", action="store_true", help="顺便点每个来源的『测试连接』")
    a = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright

    base = a.base.rstrip("/")
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    made, notes = [], []
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 1400, "height": 950},
                             device_scale_factor=1)
        pg = ctx.new_page()
        errs: list[str] = []
        pg.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errs.append(f"pageerror: {str(e)[:160]}"))

        pg.goto(base + "/", wait_until="domcontentloaded", timeout=60000)
        try:
            pg.wait_for_selector("#view-papers .card", timeout=20000)
        except Exception:                                       # noqa: BLE001
            pass
        pg.wait_for_timeout(1200)
        f1 = OUT / f"{stamp}-papers.png"
        pg.screenshot(path=str(f1))
        made.append(f1)

        # 设置页
        nav = pg.locator('#nav button[data-view="settings"]')
        if nav.count():
            nav.first.click(timeout=8000, no_wait_after=True)
        pg.wait_for_timeout(2500)
        f2 = OUT / f"{stamp}-settings.png"
        pg.screenshot(path=str(f2), full_page=True)
        made.append(f2)

        # 每个来源：点开卡片，截表单；可选点『测试连接』并记录返回文案
        cards = pg.locator("#set-provider-list .prov")
        n = cards.count()
        notes.append(f"providers_in_list={n}")
        for i in range(min(n, 4)):
            try:
                cards.nth(i).click(timeout=5000, no_wait_after=True)
                pg.wait_for_timeout(1200)
                prof = cards.nth(i).get_attribute("data-p") or f"p{i}"
                f3 = OUT / f"{stamp}-provider-{prof.replace('/', '_')}.png"
                pg.screenshot(path=str(f3))
                made.append(f3)
                if a.test_conn:
                    btn = pg.locator("#pf-test")
                    if btn.count():
                        btn.first.click(timeout=8000, no_wait_after=True)
                        pg.wait_for_timeout(9000)
                        out = pg.locator("#pf-test-out").inner_text(timeout=3000) \
                            if pg.locator("#pf-test-out").count() else ""
                        notes.append(f"{prof}:test={out.strip()[:120]!r}")
                        f4 = OUT / f"{stamp}-provider-{prof.replace('/', '_')}-tested.png"
                        pg.screenshot(path=str(f4))
                        made.append(f4)
            except Exception as e:                              # noqa: BLE001
                notes.append(f"provider_card_{i}_error={type(e).__name__}:{str(e)[:80]}")
        ctx.close()
        br.close()
    print("截图：")
    for f in made:
        print("  ", f)
    print("观察：", "; ".join(notes))
    print("控制台错误：", errs[:4] or "无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
