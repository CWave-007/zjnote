import sys, json; from pathlib import Path as _P
ROOT=_P(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT)); sys.path.insert(0,str(ROOT/'.pylibs'))
from zjnote.config import load_settings
from zjnote.reading import layout as L
s=load_settings()
def dump(doc,pg):
    print(f"\n===== {doc} p{pg}")
    pb=L.page_blocks(s,doc,pg); blocks=pb.get('blocks') or []
    print(f"  blocks={len(blocks)} cols={(pb.get('columns') or {}).get('kind')} cached={pb.get('cached_blocks')}")
    for b in blocks:
        f=b.get('fig') or {}
        tag='FIG' if f else ''
        t=(b.get('text') or '').replace('\n',' ')[:44]
        r=b.get('rect') or {}
        print(f"   {b.get('block_id'):<5} {str(b.get('role')):<10} y={float(r.get('y0') or 0):.2f}-{float(r.get('y1') or 0):.2f} x={float(r.get('x0') or 0):.2f}-{float(r.get('x1') or 0):.2f} {tag:<4} {t}")
    side=s.data_dir/'figures'/doc.replace('/','__')/f'p{pg}.zh.json'
    print('  sidecar exists:', side.exists())
    if side.exists():
        d=json.loads(side.read_text())
        print('  stage=',d.get('stage'),'regions=',len(d.get('regions') or []),'manifest=',len(d.get('manifest') or []))
        for r in (d.get('regions') or []):
            print('   region',r.get('region_id'),r.get('reason'),'texts=',len(r.get('texts') or []),'rect=',{k:(round(float(v),3) if isinstance(v,(int,float)) else v) for k,v in (r.get("rect") or {}).items()})
        for m in (d.get('manifest') or []):
            print('   manifest fig_idx=',m.get('fig_idx'),'->',m.get('region_id'),'texts=',m.get('texts_total'),'draw=',m.get('texts_renderable'),'err=',str(m.get('error'))[:40],'binding_missing=',m.get('binding_missing'))
for a in sys.argv[1:]:
    d,p=a.split('|'); dump(d,int(p))
