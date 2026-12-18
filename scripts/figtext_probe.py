import sys, os, json, time
from pathlib import Path as _P
ROOT=_P(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT)); sys.path.insert(0,str(ROOT/'.pylibs'))
from pathlib import Path
from zjnote.config import load_settings
from zjnote.qa import browser as B
s=load_settings()
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home()/".cache"/"ms-playwright"))
ld,err=B._ensure_libs(s)
if ld: os.environ["LD_LIBRARY_PATH"]=ld+((":"+os.environ["LD_LIBRARY_PATH"]) if os.environ.get("LD_LIBRARY_PATH") else "")
from playwright.sync_api import sync_playwright
cases=[("math.optimization/2609.30914",6),("math.optimization/2609.30914",7),
       ("ml.efficiency/2609.30998",6),("ml.efficiency/2609.30998",8),
       ("ml.efficiency/2609.30998",12),("ml.efficiency/2609.30998",13),
       ("ml.hardware/2609.36111",3)]
out=[]
with sync_playwright() as pw:
    br=pw.chromium.launch(headless=True); ctx=br.new_context(viewport={"width":1500,"height":1000})
    for doc,pg in cases:
        page=ctx.new_page(); errs=[]
        page.on("pageerror", lambda e: errs.append(str(e)[:120]))
        page.goto(f"http://127.0.0.1:8788/#reader?doc={doc.replace('/','%2F')}&page={pg}", wait_until="domcontentloaded", timeout=45000)
        for _ in range(40):
            time.sleep(0.5)
            if page.evaluate("() => document.querySelectorAll('#r-rail .figbox').length"): break
        n=page.evaluate("() => document.querySelectorAll('#r-rail .figbox').length")
        rows=[]
        for i in range(n):
            page.evaluate("(i)=>{const b=document.querySelectorAll('#r-rail .figbox')[i]; const t=b.querySelector('[data-act=\"figtext\"]'); if(t&&!t.disabled) t.click();}", i)
            txt=""
            for _ in range(24):
                time.sleep(0.5)
                txt=page.evaluate("(i)=>{const b=document.querySelectorAll('#r-rail .figbox')[i]; return ((b.querySelector('.figstate')||{}).textContent||'').trim();}", i)
                if ("识别中" not in txt and "准备中" not in txt
                        and "识别图内文字" not in txt and txt.strip()): break
            hot=page.evaluate("(i)=>document.querySelectorAll('#r-rail .figbox')[i].querySelectorAll('.fighot .fh').length", i)
            dbg=page.evaluate("(i)=>{const b=document.querySelectorAll('#r-rail .figbox')[i]; return b.__figDbg||null;}", i)
            rows.append({"card":i,"state":txt[:90],"hot":hot,"from_manifest":bool((dbg or {}).get("from_manifest")),"best":(dbg or {}).get("best")})
        out.append({"doc":doc,"page":pg,"figs":n,"rows":rows,"errors":errs[:2]})
        print(json.dumps(out[-1], ensure_ascii=False), flush=True)
        page.close()
    br.close()
Path('<repo>/data/qa/figtext_probe.json').write_text(json.dumps(out,ensure_ascii=False,indent=1),encoding='utf-8')
