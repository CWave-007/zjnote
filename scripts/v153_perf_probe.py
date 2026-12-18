#!/usr/bin/env python3
"""v1.53.0 性能探针：与 v1.52 基线（.work/v153/baseline/perf-v1.52.json）同口径对比。

API p50/p95（health/papers/settings/layout/translation）+ 9 个阅读器页打开（1440×1000 reload，等页码+首卡）
+ 图卡首次点击（Att p3 / Qwen p59）。只读，不写库；用于“现有路径不得超出 A/A 噪声带退化”的实测。
用法：python3 scripts/v153_perf_probe.py --port 18910 --out .work/v153/perf-v1.53.json
"""
import argparse, json, statistics, sys, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts')); from r53_browser import Browser
ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=18910); ap.add_argument('--out', default=str(ROOT / '.work/v153/perf-v1.53.json')); a = ap.parse_args()
BASE=f'http://127.0.0.1:{a.port}'
def api(path,n=15):
 ts=[]
 for _ in range(n):
  t=time.perf_counter()
  with urllib.request.urlopen(BASE+path,timeout=30) as r: r.read()
  ts.append((time.perf_counter()-t)*1000)
 ts.sort(); return {'p50':round(statistics.median(ts),1),'p95':round(ts[int(len(ts)*0.95)-1],1),'n':n}
out={'api':{}}
for name,path in [('health','/api/v1/health'),('papers','/api/v1/papers?page=1&size=20'),('settings','/api/v1/settings'),('layout_att3','/api/v1/doc/layout?doc_id=ml.attention%2F1706.03762&page=3'),('translation_att3','/api/v1/doc/translation?doc_id=ml.attention%2F1706.03762&page=3&target=zh')]:
 try: out['api'][name]=api(path)
 except Exception as e: out['api'][name]={'error':str(e)[:80]}
pages=[('ml.attention/1706.03762',3,'att3'),('ml.attention/1706.03762',8,'att8'),('ml.attention/1706.03762',13,'att13'),('ml.agent/2309.16609',3,'q3'),('ml.agent/2309.16609',37,'q37'),('ml.agent/2309.16609',59,'q59'),('machine_learning/2412.19437',1,'ds1'),('machine_learning/2412.19437',10,'ds10'),('machine_learning/2412.19437',16,'ds16')]
out['reader']={}
with Browser(port=18900) as b:
 pg=b.page; pg.set_viewport_size({'width':1440,'height':1000})
 for doc,p,name in pages:
  t=time.perf_counter(); pg.goto(f'{BASE}/?shot={name}#reader?doc={doc}&page={p}',wait_until='domcontentloaded')
  try: pg.wait_for_function("(p)=>document.getElementById('view-reader').classList.contains('active') && (document.getElementById('r-pageno')||{}).textContent.startsWith(p+' / ') && document.querySelectorAll('#r-rail .par').length>0",arg=str(p),timeout=20000)
  except Exception: pass
  ms=round((time.perf_counter()-t)*1000,1); cards=pg.locator('#r-rail .par').count(); figbtn=pg.locator('[data-act="figtext"]').count()
  out['reader'][name]={'ms':ms,'cards':cards,'figbtn':figbtn}
 out['figure_click']={}
 for doc,p,name in [('ml.attention/1706.03762',3,'att3'),('ml.agent/2309.16609',59,'q59')]:
  pg.goto(f'{BASE}/?fig={name}#reader?doc={doc}&page={p}',wait_until='domcontentloaded'); pg.wait_for_function("(p)=>(document.getElementById('r-pageno')||{}).textContent.startsWith(p+' / ')",arg=str(p),timeout=20000); pg.wait_for_timeout(1200)
  n=pg.locator('[data-act="figtext"]').count()
  if n:
   t=time.perf_counter(); pg.locator('[data-act="figtext"]').first.click()
   try: pg.wait_for_function("()=>{const s=window.__figStatus; return s && (s.total||0)>0}",timeout=30000)
   except Exception: pass
   out['figure_click'][name]={'ms':round((time.perf_counter()-t)*1000,1),'figbtn':n,'stat':pg.evaluate('window.__figStatus')}
  else: out['figure_click'][name]={'figbtn':0}
Path(a.out).parent.mkdir(parents=True, exist_ok=True); Path(a.out).write_text(json.dumps(out,ensure_ascii=False,indent=1),encoding='utf-8')
print(json.dumps(out,ensure_ascii=False,indent=1))
