#!/usr/bin/env python3
"""v1.53.0 满血阅读器证据：127 页 1440 全高截图 + 25 图页真实 hover 截图/状态。

用法：python3 scripts/v153_reader_shots.py --port 18910 --out .work/v153/full-feature
要求：服务为 zjnote + fitz + 已配置 Key（满血用户侧环境）；逐页校验顶栏页码，避免切换竞态。
"""
from __future__ import annotations
import argparse, json, sys, uuid
from pathlib import Path
from PIL import Image
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from r53_browser import Browser

DOCS = [("ml.attention/1706.03762", "attention", 15), ("ml.agent/2309.16609", "qwen", 59), ("machine_learning/2412.19437", "deepseek", 53)]
FIGS = {"attention": [3, 4, 13, 14, 15], "qwen": [3, 5, 6, 13, 59],
        "deepseek": [1, 7, 10, 12, 13, 15, 16, 23, 28, 47, 49, 50, 51, 52, 53]}
CSS = """
#view-reader{height:auto!important;min-height:100vh!important;overflow:visible!important}
#view-reader .reader{height:auto!important;min-height:0!important;align-items:flex-start!important;overflow:visible!important}
#view-reader .pane-pdf{height:100vh!important;position:sticky!important;top:0!important}
#view-reader .pane-text{height:auto!important;min-height:0!important}
#view-reader #r-rail{height:auto!important;max-height:none!important;overflow:visible!important}
#view-reader #pane-text .pane-head{position:sticky!important;top:0!important;z-index:5}
"""

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18910)
    ap.add_argument("--out", default=str(ROOT / ".work/v153/full-feature"))
    ap.add_argument("--skip-full", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true")
    a = ap.parse_args(argv)
    base = f"http://127.0.0.1:{a.port}"
    out = Path(a.out); full = out / "full"; tiles = out / "tiles"; hover = out / "hover"
    for d in (full, tiles, hover): d.mkdir(parents=True, exist_ok=True)
    meta = []; hmeta = []
    with Browser(port=a.port) as b:
        pg = b.page; pg.set_viewport_size({"width": 1440, "height": 1000})
        # 1) 127 full-height
        if not a.skip_full:
            for doc, short, n in DOCS:
                for p in range(1, n + 1):
                    got = ""; cards = 0; figbtn = 0
                    for attempt in range(2):
                        try:
                            pg.goto(f"{base}/?shot={uuid.uuid4().hex[:8]}#reader?doc={doc}&page={p}", wait_until="load")
                            pg.wait_for_timeout(500)
                            try:
                                pg.wait_for_function("(p)=>document.getElementById('view-reader').classList.contains('active') && (document.getElementById('r-pageno')||{}).textContent.startsWith(p+' / ')", arg=str(p), timeout=10000)
                            except Exception:
                                pass
                            pg.wait_for_timeout(1100)
                            got = (pg.locator("#r-pageno").inner_text() or "").strip()
                            cards = pg.locator("#r-rail .par").count()
                            figbtn = pg.locator('[data-act="figtext"]').count()
                            if got.startswith(f"{p} / ") and cards > 0:
                                break
                        except Exception as e:
                            print("retry", short, p, type(e).__name__, flush=True)
                    pg.add_style_tag(content=CSS); pg.wait_for_timeout(300)
                    cards = pg.locator("#r-rail .par").count(); figbtn = pg.locator('[data-act="figtext"]').count()
                    fname = f"{short}-p{p:02d}"; fp = full / f"{fname}.png"; pg.screenshot(path=str(fp), full_page=True)
                    im = Image.open(fp); w, h = im.size; tl = []
                    if h <= 2400:
                        tl = [fname]
                    else:
                        y = 0; i = 1
                        while y < h:
                            y2 = min(h, y + 2200); tp = tiles / f"{fname}-t{i:02d}.png"; im.crop((0, y, w, y2)).save(tp); tl.append(tp.name); i += 1; y = y2 - 80
                            if y2 >= h: break
                    meta.append({"paper": short, "page": p, "pageno": got, "height": h, "cards": cards, "figbtn": figbtn, "full": fname + ".png", "tiles": tl})
                    print(short, p, h, cards, figbtn, flush=True)
            if a.apply:
                (out / "full-meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        # 2) hover 25 figure pages
        for doc, short, n in DOCS:
            for p in FIGS[short]:
                pg.goto(f"{base}/?hover={uuid.uuid4().hex[:8]}#reader?doc={doc}&page={p}", wait_until="load")
                try:
                    pg.wait_for_function("(p)=>document.getElementById('view-reader').classList.contains('active') && (document.getElementById('r-pageno')||{}).textContent.startsWith(p+' / ')", arg=str(p), timeout=10000)
                except Exception:
                    pass
                pg.wait_for_timeout(1200)
                n_btn = pg.locator('[data-act="figtext"]').count(); rec = {"paper": short, "page": p, "figbtn": n_btn}
                if n_btn:
                    pg.locator('[data-act="figtext"]').first.click(); pg.wait_for_timeout(3500)
                    try:
                        pg.wait_for_function("()=>{const s=window.__figStatus; return s && (s.total||0)>0}", timeout=20000)
                    except Exception:
                        pass
                    st = pg.evaluate("window.__figStatus")
                    rec["stat"] = st
                    # 找一个有 data-tgt 的热区并悬停
                    tg = pg.evaluate("()=>{const e=[...document.querySelectorAll('.fh')].find(x=>(x.getAttribute('data-tgt')||'').trim()); return e?(e.getAttribute('data-tgt')||'').slice(0,80):null}")
                    rec["first_tgt"] = tg
                    idx = pg.evaluate("()=>[...document.querySelectorAll('.fh')].findIndex(x=>(x.getAttribute('data-tgt')||'').trim())")
                    if tg and idx is not None and idx >= 0:
                        try:
                            pg.locator(".fh").nth(int(idx)).hover(); pg.wait_for_timeout(500)
                            rec["tip"] = pg.locator(".fhtip").first.inner_text()[:100]
                        except Exception as e:
                            rec["tip"] = "ERR " + type(e).__name__
                    pg.screenshot(path=str(hover / f"{short}-p{p:02d}-hover.png"), full_page=False)
                hmeta.append(rec); print("HOVER", short, p, rec.get("stat"), rec.get("tip"), flush=True)
        if a.apply:
            (out / "hover-meta.json").write_text(json.dumps(hmeta, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE", len(meta), len(hmeta))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
