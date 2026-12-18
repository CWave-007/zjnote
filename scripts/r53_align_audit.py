#!/usr/bin/env python3
"""R53 对齐/整洁度审计：工具条控件垂直居中、卡片四行左对齐、表单标签/输入、按钮组高度。

用法: python3 scripts/r53_align_audit.py [--json out] [--port 8788]
退出码 0=无 FAIL，1=有 FAIL，3=SKIP（无 Chrome/服务）。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/"scripts"))
VIEWS=[("papers","#view-papers"),("ask","#view-ask"),("survey","#view-survey"),
       ("notes","#view-notes"),("recommend","#view-recommend"),("settings","#view-settings")]

JS = r"""(sel) => {
  const root = document.querySelector(sel); if (!root) return {error:"no view"};
  const vis = (e) => { if(!e) return false; const r=e.getBoundingClientRect(); const s=getComputedStyle(e);
    return r.width>0 && r.height>0 && s.visibility!=="hidden" && s.display!=="none"; };
  const box = (e) => { const r=e.getBoundingClientRect(); return {l:+r.left.toFixed(1),t:+r.top.toFixed(1),
    r:+r.right.toFixed(1),b:+r.bottom.toFixed(1),w:+r.width.toFixed(1),h:+r.height.toFixed(1),
    cy:+(r.top+r.height/2).toFixed(1)}; };
  const out={rows:[]};
  // 1) 工具条控件垂直居中
  for (const bar of [...root.querySelectorAll(".toolbar,.sv-bar,.reader-bar,.reader-bar-2")].filter(vis)) {
    const kids=[...bar.children].filter(vis).filter(e=>!e.classList.contains("grow"));
    if (kids.length>1) {
      const bs=getComputedStyle(bar), br=bar.getBoundingClientRect();
      const cy=br.top+parseFloat(bs.paddingTop)+(br.height-parseFloat(bs.paddingTop)-parseFloat(bs.paddingBottom))/2;
      const dev=Math.max(...kids.map(e=>Math.abs(box(e).cy-cy)));
      out.rows.push({kind:"toolbar_vcenter",bar:bar.className,dev:+dev.toFixed(1),n:kids.length});
    }
  }
  // 2) 卡片四行左缘对齐（papers）
  for (const c of [...root.querySelectorAll("#p-list .card")].slice(0,8)) {
    const els=[c.querySelector("h4"),c.querySelector(".row.meta"),c.querySelector(".row.status"),c.querySelector(".acts")].filter(Boolean).filter(vis);
    if (els.length>=3) {
      const ls=els.map(e=>box(e).l); out.rows.push({kind:"card_left",dev:+(Math.max(...ls)-Math.min(...ls)).toFixed(1)});
    }
  }
  // 3) 表单 label 宽/input 左缘一致（settings）
  const cols=[...root.querySelectorAll(".set-col")].filter(vis);
  if (!cols.length) cols.push(...[...root.querySelectorAll(".content")].filter(vis));
  for (const col of cols.slice(0,4)) {
    const rows=[...col.querySelectorAll(".form-row")].filter(vis);
    if (!rows.length) continue;
    const lab=rows.map(r=>r.querySelector("label")).filter(vis).map(e=>box(e).w);
    const inp=rows.map(r=>r.querySelector("input:not([type=checkbox]):not([type=radio]),select,textarea")).filter(vis).map(e=>box(e).l);
    if (lab.length && inp.length) out.rows.push({kind:"form",labelW:[Math.min(...lab),Math.max(...lab)],inputL:[Math.min(...inp),Math.max(...inp)]});
  }
  // 4) 按钮组高度/顶边
  for (const g of [...root.querySelectorAll(".acts,.tb-group,.form-actions,.vf-foot,.pager")].filter(vis)) {
    const bs=[...g.querySelectorAll("button")].filter(vis);
    if (bs.length>1) {
      const hs=bs.map(e=>box(e).h), ts=bs.map(e=>box(e).t);
      out.rows.push({kind:"btn_group",dh:+(Math.max(...hs)-Math.min(...hs)).toFixed(1),
                     dt:+(Math.max(...ts)-Math.min(...ts)).toFixed(1),n:bs.length});
    }
  }
  // 5) 页头 h1/sub 左缘
  const h=root.querySelector(".view-head h1"), sub=root.querySelector(".view-head .sub");
  if (h&&sub&&vis(h)&&vis(sub)) out.rows.push({kind:"head_left",d:+(box(sub).l-box(h).l).toFixed(1)});
  return out;
}"""

def run(port:int)->dict:
    from r53_browser import Browser
    res={"views":{}}
    try:
        with Browser(port) as b:
            for v,sel in VIEWS:
                b.viewport(1440,900); b.goto(v,2400)
                res["views"][v]=b.page.evaluate(JS, sel)
    except Exception as e:  # noqa: BLE001
        return {"gate":"R53-ALIGN","skipped":str(e)}
    fails=[]
    for v,d in res["views"].items():
        for r in (d or {}).get("rows",[]):
            if r["kind"]=="toolbar_vcenter" and r["dev"]>3: fails.append(f"{v}: 工具条控件垂直偏差 {r['dev']}px")
            if r["kind"]=="card_left" and r["dev"]>1.5: fails.append(f"{v}: 卡片行左缘不齐 {r['dev']}px")
            if r["kind"]=="form":
                if r["labelW"][1]-r["labelW"][0]>1: fails.append(f"{v}: 表单标签宽不一致 {r['labelW']}")
                if r["inputL"][1]-r["inputL"][0]>2: fails.append(f"{v}: 表单输入左缘不齐 {r['inputL']}")
            if r["kind"]=="btn_group" and (r["dh"]>2 or r["dt"]>2):
                fails.append(f"{v}: 按钮组高/顶差不齐 dh={r['dh']} dt={r['dt']}")
            if r["kind"]=="head_left" and abs(r["d"])>12: fails.append(f"{v}: 页头副标与标题左缘偏差 {r['d']}px")
    return {"gate":"R53-ALIGN","ok":not fails,"fails":fails,"raw":res}

def main()->int:
    ap=argparse.ArgumentParser(); ap.add_argument("--json",default=""); ap.add_argument("--port",type=int,default=8788)
    a=ap.parse_args(); r=run(a.port)
    txt=json.dumps({k:r[k] for k in r if k!="raw"},ensure_ascii=False,indent=1)+"\n"
    if a.json: Path(a.json).write_text(json.dumps(r,ensure_ascii=False,indent=1),encoding="utf-8")
    print(txt); return 0 if r.get("ok") else (3 if r.get("skipped") else 1)

if __name__=="__main__": raise SystemExit(main())
