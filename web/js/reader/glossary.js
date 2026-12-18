// 阅读器 · 术语表面板（v1.34.0 / 第 33 轮·P3）
//
// 用户原话（2026-11-14）：
//   "我希望能在阅读器界面中，该篇文章和该领域的术语表均显示点击可看（术语，中文译文，简要说明），
//    就在页面上端比较空的位置，加两个按钮，一个对应本文术语表，一个对应领域术语表，
//    点击可弹出术语表下拉页，再点击则术语表收回。术语表中术语按照首字母排序。"
//
// 设计约束（避免碰阅读器几何）：
//   · 面板是**推挤布局**（`.gloss-panel` 放在两条工具条之后、`.reader` 之前），
//     不覆盖正文、不改 canvas 坐标、不参与热区；
//   · 只读接口：本文 `/doc/terms`、领域 `/glossary/domain`；未建模时给"立即建模/生成"按钮
//     （各 1 次模型调用，按钮文案里写明，点了才花钱）；
//   · 排序：服务端已按"首字母 A→Z、非字母归 # 且排最后"返回；前端只做**分组标题**渲染。
import { api } from "../api.js";
import { esc, toast } from "../util.js";
import { st } from "./model.js";

const $ = (s) => document.querySelector(s);
let cur = "";              // "" | "doc" | "domain"  当前展开的是哪本

function groupOf(term) {
  const c = String(term || "").trim()[0] || "";
  return /[A-Za-z]/.test(c) ? c.toUpperCase() : "#";
}

function sortRows(rows) {
  // 双保险：即使服务端顺序变了，这里也按"字母段 + # 最后；同段内字母序"再排一次
  return rows.slice().sort((a, b) => {
    const ga = a.group || groupOf(a.term);
    const gb = b.group || groupOf(b.term);
    if ((ga === "#") !== (gb === "#")) return ga === "#" ? 1 : -1;
    if (ga !== gb) return ga < gb ? -1 : 1;
    return String(a.term).toLowerCase().localeCompare(String(b.term).toLowerCase());
  });
}

function table(rows) {
  let html = `<table class="tbl"><thead><tr><th style="width:32%">术语</th>
    <th style="width:26%">中文</th><th>简要说明</th></tr></thead><tbody>`;
  let last = "";
  for (const r of rows) {
    const g = r.group || groupOf(r.term);
    if (g !== last) {
      html += `<tr><td colspan="3" class="gp-group">${esc(g)}</td></tr>`;
      last = g;
    }
    const alt = (r.alts || []).length
      ? `<span class="muted small">（另有译法：${esc((r.alts || []).slice(0, 3).join(" / "))}）</span>`
      : "";
    const cnt = r.docs > 1
      ? `<span class="muted small" title="该领域 ${r.docs} 篇论文都用了这个译法"> ·${r.docs}</span>` : "";
    html += `<tr data-term="${esc(r.term)}"><td><code>${esc(r.term)}</code></td>
      <td>${esc(r.zh)}${cnt}</td><td>${esc(r.note || "—")} ${alt}</td></tr>`;
  }
  html += "</tbody></table>";
  return html;
}

function setExpanded(kind) {
  for (const [k, id] of [["doc", "#r-gloss-doc"], ["domain", "#r-gloss-dom"]]) {
    const b = $(id);
    if (!b) continue;
    b.setAttribute("aria-expanded", String(kind === k));
    b.classList.toggle("on", kind === k);
  }
}

function hide() {
  const p = $("#r-gloss-panel");
  if (p) {
    p.hidden = true;
    p.innerHTML = "";
  }
  cur = "";
  setExpanded("");
}

async function showDoc() {
  const p = $("#r-gloss-panel");
  const docId = st.docId || "";
  if (!p) return;
  p.hidden = false;
  p.innerHTML = `<div class="gp-head"><b>本文术语表</b>
    <span class="muted small"><span class="spinner small"></span> 读取中…</span></div>`;
  if (!docId) {
    p.innerHTML = `<div class="gp-head"><b>本文术语表</b></div>
      <div class="muted small">先在左侧选择一篇文献。</div>`;
    return;
  }
  let d = null;
  try { d = await api.docTerms(docId); } catch (e) { d = null; }
  const terms = Object.entries((d && d.terms) || {});
  const head = `<div class="gp-head"><b>本文术语表</b>
    <span class="muted small">${esc(docId)} · ${terms.length} 条 ·
      按英文首字母排序</span>
    <span class="grow"></span>
    <button class="ghost small" id="gp-close">收起</button></div>`;
  if (!terms.length) {
    p.innerHTML = head + `<div class="muted small" style="margin:4px 0 6px">
      这篇还没有术语表${d && d.enabled === false ? "（设置里已关闭「术语表增强翻译」）" : "：翻译时才会自动建模"}。
      </div>${d && d.enabled === false ? "" :
        `<button class="primary small" id="gp-build">立即建模（1 次模型调用）</button>`}`;
    bindCommon(p);
    const b = $("#gp-build");
    if (b) b.onclick = async () => {
      b.disabled = true;
      b.textContent = "建模中…";
      try {
        const r = await api.docTermsBuild(docId);
        if (r && r.count) { toast(`已建模 ${r.count} 条术语`); await showDoc(); }
        else { toast((r && r.error) || "建模失败", false); b.disabled = false; b.textContent = "重新建模"; }
      } catch (e) { toast("建模失败：" + e.message, false); b.disabled = false; b.textContent = "重试"; }
    };
    return;
  }
  const rows = sortRows(terms.map(([term, v]) => ({
    term, zh: String((v || {}).zh || ""), note: String((v || {}).note || ""),
    docs: 1, alts: [], group: groupOf(term),
  })));
  p.innerHTML = head + table(rows);
  bindCommon(p);
}

async function showDomain() {
  const p = $("#r-gloss-panel");
  const docId = st.docId || "";
  const domain = docId.includes("/") ? docId.slice(0, docId.indexOf("/")) : "";
  if (!p) return;
  p.hidden = false;
  p.innerHTML = `<div class="gp-head"><b>领域术语表</b>
    <span class="muted small"><span class="spinner small"></span> 读取中…</span></div>`;
  if (!domain) {
    p.innerHTML = `<div class="gp-head"><b>领域术语表</b></div>
      <div class="muted small">先在左侧选择一篇文献（领域由文献所属方向决定）。</div>`;
    return;
  }
  let d = null;
  try { d = await api.domainGlossary(domain); } catch (e) { d = null; }
  const rows = sortRows((d && d.terms) || []);
  const src = (d && d.sources) || {};
  const head = `<div class="gp-head"><b>领域术语表</b>
    <span class="muted small">${esc(domain)} · ${rows.length} 条 ·
      聚合自 ${src.docs || 0} 篇${src.domain_file ? " + 领域表" : ""}${src.md ? ` + 人工表 ${src.md} 条` : ""} ·
      按英文首字母排序</span>
    <span class="grow"></span>
    <button class="ghost small" id="gp-close">收起</button></div>`;
  if (!rows.length) {
    p.innerHTML = head + `<div class="muted small" style="margin:4px 0 6px">
      该领域还没有可聚合的术语表（先翻译几篇，或直接生成一份领域表）。</div>
      <button class="primary small" id="gp-build-domain">生成领域术语表（1 次模型调用）</button>`;
    bindCommon(p);
    const b = $("#gp-build-domain");
    if (b) b.onclick = async () => {
      b.disabled = true;
      b.textContent = "生成中…";
      try {
        const r = await api.domainGlossaryBuild(domain);
        toast(`已生成 ${r.count || 0} 条领域术语`);
        await showDomain();
      } catch (e) { toast("生成失败：" + e.message, false); b.disabled = false; b.textContent = "重试"; }
    };
    return;
  }
  p.innerHTML = head + table(rows)
    + `<div class="muted small" style="margin:6px 0 2px">
       想要更完整的一张？<button class="ghost small" id="gp-build-domain">生成/更新领域术语表（1 次模型调用）</button>
       </div>`;
  bindCommon(p);
  const b = $("#gp-build-domain");
  if (b) b.onclick = async () => {
    b.disabled = true;
    b.textContent = "生成中…";
    try {
      const r = await api.domainGlossaryBuild(domain, true);
      toast(`已更新 ${r.count || 0} 条领域术语`);
      await showDomain();
    } catch (e) { toast("生成失败：" + e.message, false); b.disabled = false; b.textContent = "重试"; }
  };
}

function bindCommon(p) {
  const c = p.querySelector("#gp-close");
  if (c) c.onclick = () => hide();
}

export function toggle(kind) {
  // "再点击则术语表收回"：同一个按钮点第二次收起；换按钮则切到另一本
  if (cur === kind) { hide(); return; }
  cur = kind;
  setExpanded(kind);
  if (kind === "doc") showDoc(); else showDomain();
}

export function init() {
  const bDoc = $("#r-gloss-doc"), bDom = $("#r-gloss-dom");
  if (bDoc) bDoc.onclick = (e) => { e.stopPropagation(); toggle("doc"); };
  if (bDom) bDom.onclick = (e) => { e.stopPropagation(); toggle("domain"); };
  // 点击面板外部收起（面板内部点击不收起，便于选中术语文本复制）
  document.addEventListener("click", (e) => {
    if (!cur) return;
    if (e.target.closest("#r-gloss-panel") || e.target.closest("#r-gloss-doc")
        || e.target.closest("#r-gloss-dom")) return;
    hide();
  });
}

export function closeIfOpen() { if (cur) hide(); }
export function state() { return { open: cur }; }
