#!/usr/bin/env python3
"""dashboard.py —— 生成 index/dashboard.html（离线交互仪表盘，双击即用）。

内嵌全量论文行数据（id/title/domain/status/tags/bibkey/年份/有无PDF/有无笔记/
GB/T 7714 与 BibTeX 引用串），客户端完成 搜索 + 领域/状态/附件过滤 + 排序 +
一键复制引用。无需启动服务，file:// 直开可用；全文检索/AI问答/PDF 在线打开
等高级功能请用 `python3 scripts/kb.py serve`（见 notes/GUI.md）。

用法：
  python3 dashboard.py [-o index/dashboard.html]

规范真源：docs/2026-10-14-知识库架构规范.md §4、§11。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import common
import cite as cite_mod
import serve as serve_mod

_PAGE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Library 知识库仪表盘（离线版）</title>
<style>
:root{{--accent:#2563eb;--accent-soft:#e8effe;--bg:#f4f5f7;--panel:#fff;--line:#e3e6ea;
--ink:#1c2430;--ink2:#5b6572;--ink3:#8a94a3;--ok:#0a8a3f}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6}}
.wrap{{max-width:1140px;margin:0 auto;padding:18px 20px 60px}}
h1{{font-size:20px;margin:0 0 2px}} .hint{{color:var(--ink3);font-size:12.5px}}
.banner{{background:#fdf6e5;border:1px solid #f0e0b0;border-radius:8px;padding:8px 14px;margin:10px 0;font-size:13px}}
.kpis{{display:flex;gap:12px;flex-wrap:wrap;margin:14px 0}}
.kpi{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 18px;min-width:120px}}
.kpi .n{{font-size:1.6em;font-weight:700;color:var(--accent)}}
.bar{{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:12px 0}}
input[type=search]{{padding:8px 12px;border:1px solid var(--line);border-radius:8px;min-width:280px;font-size:14px}}
select,button{{padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:#fff;font-size:13px;cursor:pointer}}
table{{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
th,td{{border-bottom:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}}
th{{background:#f7f8fa;font-size:12.5px;color:var(--ink2);white-space:nowrap}}
tr:hover td{{background:#f7f9fc}}
.badge{{display:inline-block;border-radius:4px;padding:0 6px;font-size:12px;line-height:18px;background:#eef1f4;color:var(--ink2);margin:1px 2px}}
.badge.dom{{background:var(--accent-soft);color:var(--accent)}}
.badge.tag{{background:#f2ecfd;color:#6f42c1}}
.badge.pdf{{background:#e6f4ea;color:var(--ok)}}
td.t{{max-width:520px}}
.acts button{{padding:2px 8px;font-size:12px;margin:1px 2px}}
#toast{{position:fixed;left:50%;bottom:30px;transform:translateX(-50%);background:#222b36;color:#fff;padding:7px 16px;border-radius:8px;font-size:13px;opacity:0;transition:opacity .25s;pointer-events:none}}
.pager{{display:flex;gap:10px;align-items:center;justify-content:center;margin:14px 0}}
</style>
</head>
<body>
<div class="wrap">
<h1>Library 本地科研知识库 · 离线仪表盘</h1>
<div class="hint">生成时间 {generated} · 数据来自 papers/ 与 kb.sqlite · 共 {n} 篇</div>
<div class="banner">💡 这是<b>离线静态版</b>（file:// 直开）。全文检索、AI 问答、PDF 在线阅读等完整交互，
请在终端运行 <code>python3 scripts/kb.py serve</code> 后浏览器访问 <code>http://127.0.0.1:8787</code>（详见 notes/GUI.md）。</div>

<div class="kpis">
  <div class="kpi"><div class="n">{papers}</div>论文总数</div>
  <div class="kpi"><div class="n">{with_pdf}</div>有 PDF</div>
  <div class="kpi"><div class="n">{with_note}</div>有笔记</div>
  <div class="kpi"><div class="n">{chunks}</div>检索块</div>
</div>

<div class="bar">
  <input type="search" id="q" placeholder="🔍 搜索标题 / id / bibkey / 标签（客户端即时过滤）">
  <select id="dom"><option value="">全部领域</option></select>
  <select id="st"><option value="">全部状态</option></select>
  <label><input type="checkbox" id="pdf"> 有PDF</label>
  <label><input type="checkbox" id="note"> 有笔记</label>
  <select id="sort">
    <option value="added">按入库日期</option>
    <option value="year">按年份</option>
    <option value="title">按标题</option>
  </select>
  <button id="reset">重置</button>
</div>
<div class="hint" id="count"></div>
<table>
<thead><tr><th style="width:46%">标题</th><th>领域</th><th>状态</th><th>年</th><th>附件</th><th style="width:180px">操作</th></tr></thead>
<tbody id="rows"></tbody>
</table>
<div class="pager">
  <button id="prev">‹ 上一页</button><span id="pg" class="hint"></span><button id="next">下一页 ›</button>
</div>
<div id="toast"></div>
</div>
<script>
"use strict";
const DATA = {__DATA__};
let page=1; const PER=25;
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
function toast(msg){{const el=document.getElementById("toast");el.textContent=msg;el.style.opacity=1;
 setTimeout(()=>el.style.opacity=0,1500);}}
function copyText(txt,label){{const done=()=>toast((label||"内容")+"已复制");
 if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText(txt).then(done).catch(fb);}}else fb();
 function fb(){{const ta=document.createElement("textarea");ta.value=txt;ta.style.position="fixed";ta.style.opacity=0;
  document.body.appendChild(ta);ta.select();try{{document.execCommand("copy");done();}}catch(e){{toast("复制失败",true);}}
  document.body.removeChild(ta);}}}}
function cp(i,what){{const p=DATA[i];
 if(what==="key")copyText(p.k,"bibkey");else if(what==="bib")copyText(p.b,"BibTeX");else copyText(p.g,"GB/T 7714");}}
const doms={{}},sts={{}};DATA.forEach(p=>{{doms[p.d]=(doms[p.d]||0)+1;sts[p.s]=(sts[p.s]||0)+1;}});
document.getElementById("dom").innerHTML+Object.keys(doms).sort().map(d=>`<option value="${{esc(d)}}">${{esc(d)}} (${{doms[d]}})</option>`).join("");
document.getElementById("st").innerHTML+Object.keys(sts).sort().map(s=>`<option value="${{esc(s)}}">${{esc(s)}} (${{sts[s]}})</option>`).join("");
function rows(){{
 const q=document.getElementById("q").value.trim().toLowerCase();
 const dm=document.getElementById("dom").value, st=document.getElementById("st").value;
 const needPdf=document.getElementById("pdf").checked, needNote=document.getElementById("note").checked;
 let r=DATA.map((p,i)=>[p,i]).filter(([p])=>
   (!dm||p.d===dm)&&(!st||p.s===st)&&(!needPdf||p.p)&&(!needNote||p.n)
   &&(!q||p.t.toLowerCase().includes(q)||p.i.toLowerCase().includes(q)
      ||(p.k||"").toLowerCase().includes(q)||(p.gs||[]).some(t=>t.toLowerCase().includes(q))));
 const so=document.getElementById("sort").value;
 if(so==="added")r.sort((a,b)=>(b[0].a||"").localeCompare(a[0].a||""));
 else if(so==="year")r.sort((a,b)=>String(b[0].y).localeCompare(String(a[0].y)));
 else r.sort((a,b)=>a[0].t.localeCompare(b[0].t));
 return r;}}
function render(){{
 const r=rows(); const pages=Math.max(1,Math.ceil(r.length/PER)); page=Math.min(page,pages);
 document.getElementById("count").textContent=`命中 ${{r.length}} / ${{DATA.length}} 篇`;
 document.getElementById("pg").textContent=`第 ${{page}} / ${{pages}} 页（每页 ${{PER}}）`;
 document.getElementById("prev").disabled=page<=1; document.getElementById("next").disabled=page>=pages;
 document.getElementById("rows").innerHTML=r.slice((page-1)*PER,page*PER).map(([_p,i])=>{{
  const p=DATA[i];
  return `<tr>
   <td class="t"><div style="font-weight:600">${{esc(p.t||p.i)}}</div>
     <div class="hint">${{esc(p.i)}} · ${{esc(p.v||"")}} ${{(p.gs||[]).map(t=>`<span class="badge tag">${{esc(t)}}</span>`).join("")}}</div>
     <div class="hint" style="font-family:ui-monospace,monospace">${{esc(p.r)}}</div></td>
   <td><span class="badge dom">${{esc(p.d)}}</span></td>
   <td><span class="badge">${{esc(p.s)}}</span></td>
   <td>${{esc(String(p.y||""))}}</td>
   <td>${{p.p?'<span class="badge pdf">PDF</span>':""}}${{p.n?'<span class="badge">笔记</span>':""}}</td>
   <td class="acts">
     <button onclick="cp(${{i}},'key')">key</button>
     <button onclick="cp(${{i}},'bib')">BibTeX</button>
     <button onclick="cp(${{i}},'gbt')">GB/T 7714</button></td></tr>`;}}).join("");
 window.scrollTo({{top:0,behavior:"smooth"}});}}
["q","dom","st","pdf","note","sort"].forEach(id=>document.getElementById(id).addEventListener("input",()=>{{page=1;render();}}));
document.getElementById("reset").onclick=()=>{{["q","dom","st"].forEach(id=>document.getElementById(id).value="");
 document.getElementById("pdf").checked=document.getElementById("note").checked=false;
 document.getElementById("sort").value="added";page=1;render();}};
document.getElementById("prev").onclick=()=>{{page--;render();}};
document.getElementById("next").onclick=()=>{{page++;render();}};
render();
</script>
</body>
</html>
"""


def _query_stats(conn) -> dict:
    papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    return {"papers": papers, "chunks": chunks}


def _build_rows() -> list[dict]:
    """采集论文行 + 服务器端渲染好的引用串（离线页可复制）。"""
    rows = serve_mod.collect_papers()
    # 预热引用缓存，随后 O(1) 逐条渲染
    cite_mod._all_metas()
    out = []
    for r in rows:
        key = r["bibkey"] or r["id"]
        try:
            bib = cite_mod.cite([key], "bibtex")[0]
            gbt = cite_mod.cite([key], "gbt7714")[0]
        except Exception:
            bib, gbt = "", ""
        out.append({
            "i": r["id"], "t": r["title"], "d": r["domain"], "s": r["status"],
            "y": r["year"], "v": r["venue"], "a": r["added"],
            "k": r["bibkey"], "gs": r["tags"], "r": r["rel_path"],
            "p": 1 if r["has_pdf"] else 0, "n": 1 if r["has_note"] else 0,
            "b": bib, "g": gbt,
        })
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="生成离线交互仪表盘")
    p.add_argument("-o", "--output", default=str(common.ROOT / "index" / "dashboard.html"))
    args = p.parse_args(argv)

    chunks = None
    if common.INDEX_DB.exists():
        try:
            conn = sqlite3.connect(str(common.INDEX_DB))
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            conn.close()
        except Exception:
            pass

    rows = _build_rows()
    page = _PAGE.format(
        generated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        n=len(rows),
        papers=len(rows),
        with_pdf=sum(1 for r in rows if r["p"]),
        with_note=sum(1 for r in rows if r["n"]),
        chunks=chunks or "-",
        # "</" 转义为 "<\/"，防止内嵌 <script> 语境下数据中出现 "</script>" 截断脚本
        __DATA__=json.dumps(rows, ensure_ascii=False).replace("</", "<\\/"),
    )

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    print(f"离线仪表盘已生成: {out}（{len(rows)} 篇，引用串已内嵌）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
