#!/usr/bin/env python3
"""v1.53.1 表格/公式页定向截图（修复后机器+视觉证据）。"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from r53_browser import Browser
PAGES = {
 'ml.agent/2309.16609': ('qwen', [7,8,9,10,11,12,13,14,15,18,19,37,38,39,40]),
 'machine_learning/2412.19437': ('deepseek', [13,25,30,31,32,33,34]),
 'ml.attention/1706.03762': ('attention', [6,8,9,10]),
}
HOVER = [('ml.agent/2309.16609','qwen',13),('machine_learning/2412.19437','deepseek',13)]
CSS = """
#view-reader{height:auto!important;min-height:100vh!important;overflow:visible!important}
#view-reader .reader{height:auto!important;min-height:0!important;align-items:flex-start!important;overflow:visible!important}
#view-reader .pane-pdf{height:100vh!important;position:sticky!important;top:0!important}
#view-reader .pane-text{height:auto!important;min-height:0!important}
#view-reader #r-rail{height:auto!important;max-height:none!important;overflow:visible!important}
#view-reader #pane-text .pane-head{position:sticky!important;top:0!important;z-index:5}
"""
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--port',type=int,default=18960); ap.add_argument('--out',default=str(ROOT/'.work/v153/v1.53.1/shots')); ap.add_argument('--apply',action='store_true'); ap.add_argument('--allow-real',action='store_true'); a=ap.parse_args()
    base=f'http://127.0.0.1:{a.port}'; out=Path(a.out); (out/'full').mkdir(parents=True,exist_ok=True); (out/'hover').mkdir(parents=True,exist_ok=True)
    meta=[]
    with Browser(port=a.port) as b:
        pg=b.page; pg.set_viewport_size({'width':1440,'height':1000})
        for doc,(short,pages) in PAGES.items():
            for p in pages:
                for _ in range(2):
                    pg.goto(f'{base}/?shot=t{p}#reader?doc={doc}&page={p}', wait_until='load'); pg.wait_for_timeout(700)
                    try: pg.wait_for_function("(p)=>{const e=document.getElementById('r-pageno'); return document.getElementById('view-reader').classList.contains('active') && e && e.textContent.startsWith(p+' / ')}", arg=str(p), timeout=10000)
                    except Exception: pass
                    pg.wait_for_timeout(1000)
                    got=(pg.locator('#r-pageno').inner_text() or '').strip()
                    if got.startswith(f'{p} / '): break
                pg.add_style_tag(content=CSS); pg.wait_for_timeout(300)
                cards=pg.locator('#r-rail .par').count(); tables=pg.locator('#r-rail .tbl-wrap').count(); raw=pg.locator('#r-rail .raw-table').count(); formula=pg.locator('#r-rail [data-role="formula"]').count()
                fp=out/'full'/f'{short}-p{p:02d}.png'; pg.screenshot(path=str(fp), full_page=True)
                meta.append({'paper':short,'page':p,'pageno':got,'cards':cards,'table_cards':tables,'raw_tables':raw,'formula_cards':formula,'file':fp.name})
                print(short,p,'cards',cards,'tbl',tables,'raw',raw,'formula',formula,flush=True)
        for doc,short,p in HOVER:
            pg.goto(f'{base}/?hover=t#reader?doc={doc}&page={p}', wait_until='load'); pg.wait_for_timeout(700)
            try: pg.wait_for_function("(p)=>{const e=document.getElementById('r-pageno'); return e && e.textContent.startsWith(p+' / ')}", arg=str(p), timeout=10000)
            except Exception: pass
            pg.wait_for_timeout(1200)
            btn=pg.locator('[data-act="figtext"]')
            rec={'paper':short,'page':p,'figbtn':btn.count()}
            if btn.count():
                btn.first.click(); pg.wait_for_timeout(3500)
                try: pg.wait_for_function("()=>{const s=window.__figStatus; return s && (s.total||0)>0}", timeout=20000)
                except Exception: pass
                rec['stat']=pg.evaluate('window.__figStatus')
                idx=pg.evaluate("()=>[...document.querySelectorAll('.fh')].findIndex(x=>(x.getAttribute('data-tgt')||'').trim())")
                if idx is not None and idx>=0:
                    try:
                        pg.locator('.fh').nth(int(idx)).hover(); pg.wait_for_timeout(400); rec['tip']=pg.locator('.fhtip').first.inner_text()[:90]
                    except Exception as e: rec['tip']='ERR '+type(e).__name__
                pg.screenshot(path=str(out/'hover'/f'{short}-p{p:02d}-hover.png'), full_page=False)
            print('HOVER',short,p,rec,flush=True); meta.append({'kind':'hover',**rec})
    if a.apply:
        (out/'meta.json').write_text(json.dumps(meta,ensure_ascii=False,indent=1),encoding='utf-8')
    print('DONE',len(meta))
if __name__=='__main__': main()
