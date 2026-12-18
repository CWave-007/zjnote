#!/usr/bin/env python3
"""v1.53.4 终版定向截图（图区/公式/对照/题注/占位页）。"""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / 'scripts'))
from r53_browser import Browser
PAGES = {
 'ml.attention/1706.03762': ('attention', [4, 8, 10, 14, 15]),
 'ml.agent/2309.16609': ('qwen', [1, 13, 15, 40, 44]),
 'machine_learning/2412.19437': ('deepseek', [1, 7, 8, 12, 30, 49, 53]),
}
CSS = """#view-reader{height:auto!important;min-height:100vh!important;overflow:visible!important}
#view-reader .reader{height:auto!important;min-height:0!important;align-items:flex-start!important;overflow:visible!important}
#view-reader .pane-pdf{height:100vh!important;position:sticky!important;top:0!important}
#view-reader .pane-text{height:auto!important;min-height:0!important}
#view-reader #r-rail{height:auto!important;max-height:none!important;overflow:visible!important}
#view-reader #pane-text .pane-head{position:sticky!important;top:0!important;z-index:5}"""
def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--port',type=int,default=18963); ap.add_argument('--out',default=str(ROOT/'.work/v153/v1.53.4/shots')); ap.add_argument('--apply',action='store_true'); ap.add_argument('--allow-real',action='store_true'); a=ap.parse_args()
 base=f'http://127.0.0.1:{a.port}'; out=Path(a.out); out.mkdir(parents=True,exist_ok=True); meta=[]
 with Browser(port=a.port) as b:
  pg=b.page; pg.set_viewport_size({'width':1440,'height':1000})
  for doc,(short,pages) in PAGES.items():
   for p in pages:
    for _ in range(2):
     pg.goto(f'{base}/?shot=f#reader?doc={doc}&page={p}', wait_until='load'); pg.wait_for_timeout(700)
     try: pg.wait_for_function("(p)=>{const e=document.getElementById('r-pageno'); return document.getElementById('view-reader').classList.contains('active') && e && e.textContent.startsWith(p+' / ')}", arg=str(p), timeout=10000)
     except Exception: pass
     pg.wait_for_timeout(1200)
     got=(pg.locator('#r-pageno').inner_text() or '').strip()
     if got.startswith(f'{p} / '): break
    pg.add_style_tag(content=CSS); pg.wait_for_timeout(400)
    cards=pg.locator('#r-rail .par').count(); tabs=pg.locator('#r-rail .tbl-wrap').count(); raw=pg.locator('#r-rail .raw-table').count(); form=pg.locator('#r-rail [data-role="formula"]').count(); figs=pg.locator('#r-rail .par figure, #r-rail .figcard, #r-rail .par .fig').count()
    fp=out/f'{short}-p{p:02d}.png'; pg.screenshot(path=str(fp), full_page=True)
    meta.append({'paper':short,'page':p,'pageno':got,'cards':cards,'tables':tabs,'raw':raw,'formula':form,'figs':figs,'file':fp.name}); print(short,p,'cards',cards,'tbl',tabs,'raw',raw,'formula',form,'file',fp.name,flush=True)
    if a.apply:
        (out/'meta.json').write_text(json.dumps(meta,ensure_ascii=False,indent=1),encoding='utf-8')
    print('DONE',len(meta))
if __name__=='__main__': main()
