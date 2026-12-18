#!/usr/bin/env python3
"""R53：异常态截图夹具（P0-05）。

原则：
- 用 Playwright `page.route` mock 指定 API（不写用户库、不改产品）；
- 每次 mock 后**整页重载**（hash 变化不触发重载，故用 `?state=` 查询串强制新文档）；
- loading 态用 CDP 网络延迟模拟，不用假时钟；
- 每个状态截图后校验“状态确实出现”（文案/类/spinner），未出现则记 skipped，不伪造。

用法：python3 scripts/r53_states.py [--outdir .work/r53/baseline2/states] [--port 8788]
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def _json_route(page, pattern, body, status=200):
    def handler(route):
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps(body, ensure_ascii=False))
    page.route(pattern, handler)


def _check(page, js: str) -> bool:
    try:
        return bool(page.evaluate(js))
    except Exception:                                            # noqa: BLE001
        return False


def run(outdir: Path, port: int) -> dict:
    from r53_browser import Browser
    base = f"http://127.0.0.1:{port}"
    outdir.mkdir(parents=True, exist_ok=True)
    rows, skipped = [], []
    t0 = time.time()
    with Browser(port) as b:
        pg = b.page
        b.viewport(1440, 900)

        def shot(name: str, js_check: str, note: str = ""):
            path = outdir / f"{name}.png"
            pg.wait_for_timeout(500)
            pg.screenshot(path=str(path))
            ok = _check(pg, js_check)
            row = {"name": name, "bytes": path.stat().st_size, "state_seen": ok,
                   "note": note, "png": str(path)}
            (rows if ok and path.stat().st_size > 10_000 else skipped).append(row)
            pg.unroute_all(behavior="ignoreErrors")

        # papers-empty
        _json_route(pg, "**/api/v1/papers**", {"total": 0, "page": 1, "per": 40, "items": []})
        pg.goto(f"{base}/?state=papers-empty#papers", wait_until="domcontentloaded")
        shot("papers-empty", "() => /共\\s*0\\s*篇|没有|暂无/.test(document.querySelector('#p-count')?.textContent||document.querySelector('#p-list')?.textContent||'')")

        # papers-error
        _json_route(pg, "**/api/v1/papers**", {"error": "P0-05 注入错误"}, 500)
        pg.goto(f"{base}/?state=papers-error#papers", wait_until="domcontentloaded")
        shot("papers-error", "() => /加载失败|失败/.test(document.querySelector('#p-list')?.textContent||'')")

        # notes-empty
        _json_route(pg, "**/api/v1/notes**", {"items": []})
        pg.goto(f"{base}/?state=notes-empty#notes", wait_until="domcontentloaded")
        shot("notes-empty", "() => /还没有笔记|0\\s*\\/\\s*0/.test(document.body.textContent||'')")

        # settings-error
        _json_route(pg, "**/api/v1/settings**", {"error": "P0-05 注入错误"}, 500)
        pg.goto(f"{base}/?state=settings-error#settings", wait_until="domcontentloaded")
        shot("settings-error", "() => /失败|错误|重试/.test(document.body.textContent||'')")

        # ask-empty（真实空态）
        pg.goto(f"{base}/?state=ask-empty#ask", wait_until="domcontentloaded")
        shot("ask-empty", "() => !!(document.querySelector('#a-q') && !document.querySelector('#a-out')?.children?.length)")

        # recommend-empty（真实空态）
        pg.goto(f"{base}/?state=recommend-empty#recommend", wait_until="domcontentloaded")
        shot("recommend-empty", "() => /尚未|没有|生成/.test(document.body.textContent||'')")

        # import-disabled（打开导入框；未选文件时主按钮应禁用）
        pg.goto(f"{base}/?state=import-disabled#papers", wait_until="domcontentloaded")
        pg.wait_for_timeout(1200)
        pg.click("#p-import")
        pg.wait_for_timeout(400)
        shot("import-disabled", "() => { const m=document.querySelector('#import-mask'); const ok=m && !m.hidden; const btn=m && m.querySelector('[data-x=ok]'); return ok && btn && (btn.disabled || btn.getAttribute('aria-disabled')==='true'); }")

        # notes-error
        _json_route(pg, "**/api/v1/notes**", {"error": "P0-05 注入错误"}, 500)
        pg.goto(f"{base}/?state=notes-error#notes", wait_until="domcontentloaded")
        shot("notes-error", "() => /加载失败|失败/.test(document.body.textContent||'')")

        # recommend-error
        _json_route(pg, "**/api/v1/recommend**", {"error": "P0-05 注入错误"}, 500)
        pg.goto(f"{base}/?state=recommend-error#recommend", wait_until="domcontentloaded")
        shot("recommend-error", "() => /失败|错误|重试/.test(document.body.textContent||'')")

        # survey-error
        _json_route(pg, "**/api/v1/surveys**", {"error": "P0-05 注入错误"}, 500)
        pg.goto(f"{base}/?state=survey-error#survey", wait_until="domcontentloaded")
        shot("survey-error", "() => /失败|错误|重试/.test(document.body.textContent||'')")

        # loading 态：CDP 延迟 2.5s，1s 截图
        try:
            cdp = b.ctx.new_cdp_session(pg)
            cdp.send("Network.enable")
            cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 2500,
                      "downloadThroughput": 200_000, "uploadThroughput": 100_000})
            pg.goto(f"{base}/?state=papers-loading#papers", wait_until="domcontentloaded")
            pg.wait_for_timeout(900)
            path = outdir / "papers-loading.png"
            pg.screenshot(path=str(path))
            ok = _check(pg, "() => !!document.querySelector('#p-list .spinner') || /加载|载入/.test(document.querySelector('#p-list')?.textContent||'')")
            (rows if ok and path.stat().st_size > 10_000 else skipped).append(
                {"name": "papers-loading", "bytes": path.stat().st_size, "state_seen": ok,
                 "note": "CDP latency 2500ms", "png": str(path)})
            cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0,
                      "downloadThroughput": -1, "uploadThroughput": -1})
            pg.unroute_all(behavior="ignoreErrors")
        except Exception as e:                                   # noqa: BLE001
            skipped.append({"name": "papers-loading", "reason": f"{type(e).__name__}: {e}"})

    manifest = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "viewport": [1440, 900], "ok": len(rows), "skipped": len(skipped),
                "rows": rows, "skipped_rows": skipped,
                "elapsed_s": round(time.time() - t0, 1)}
    (outdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir", default=".work/r53/baseline2/states")
    ap.add_argument("--port", type=int, default=8788)
    a = ap.parse_args()
    try:
        m = run(Path(a.outdir), a.port)
    except RuntimeError as e:
        print(json.dumps({"skipped": str(e)}, ensure_ascii=False)); return 3
    print(json.dumps({"ok": m["ok"], "skipped": m["skipped"],
                      "names": [r["name"] for r in m["rows"]]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
