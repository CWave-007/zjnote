import sys
sys.path.insert(0,'<repo>/scripts')
from v153_final_shots import Browser, CSS, ROOT
from pathlib import Path
PAGES={'ml.attention/1706.03762':('attention',[4,14,15]),'ml.agent/2309.16609':('qwen',[40,44]),'machine_learning/2412.19437':('deepseek',[7,8,30])}
def main():
 base='http://127.0.0.1:18963'; out=Path('<repo>/.work/v153/v1.53.4/shots2'); out.mkdir(parents=True,exist_ok=True)
 with Browser(port=18963) as b:
  pg=b.page; pg.set_viewport_size({'width':1440,'height':1000})
  for doc,(short,pages) in PAGES.items():
   for p in pages:
    for _ in range(2):
     pg.goto(f'{base}/?shot=f#reader?doc={doc}&page={p}',wait_until='load'); pg.wait_for_timeout(700)
     try: pg.wait_for_function("(p)=>{const e=document.getElementById('r-pageno'); return document.getElementById('view-reader').classList.contains('active') && e && e.textContent.startsWith(p+' / ')}",arg=str(p),timeout=10000)
     except Exception: pass
     pg.wait_for_timeout(1200)
     got=(pg.locator('#r-pageno').inner_text() or '').strip()
     if got.startswith(f'{p} / '): break
    pg.add_style_tag(content=CSS); pg.wait_for_timeout(500)
    pg.screenshot(path=str(out/f'{short}-p{p:02d}.png'),full_page=True); print(short,p,'ok',flush=True)
main()
