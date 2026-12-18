// 文献池：筛选、分页、详情抽屉（引用三格式 + 笔记 + 进入阅读器）
import { api } from "./api.js";
import { openModal, closeModal } from "./modal.js";
import { esc, md, shortTitle, toast, debounce, copyText, placePopover, menuA11y } from "./util.js";
import { attachDrawer, closeDrawer, rememberOpener } from "./drawer.js";

let state = { q: "", page: 1, per: 40, domain: "", translated: "", total: 0, items: [],
              tax: "", collection: "", sel: new Set(),
              // v1.48.0（B2-04）：类型 / 元数据状态筛选（metaStatus="pending" 即"待补"）
              docType: "", metaStatus: "",
              // v1.29.0（P6/P7）：排序（入库/发表 × 升降，默认入库降序）+ 服务端给的 is_new
              sort: "added", order: "desc" };
let domainsLoaded = false;
let taxLoaded = false;
let colsLoaded = false;
let taxTree = null;          // /api/v1/taxonomy 结果（方向下拉 + 详情改分类）

const $ = (s) => document.querySelector(s);
// R52 性能验收（默认关闭）：`/?perf=1#papers` 会自动翻 4 页并把耗时写进 #perf-json，
// 供无头 Chrome --dump-dom 抓取。仅用于门禁/回归，正常使用路径逐字节不变。
const PERF_MODE = /(?:[?&])perf=1(?:[&#]|$)/.test(location.search + location.hash);
window.__perfT0 = performance.now();

export async function show() {
  // v1.36.0（B1）：**每次进入文献池都重挂一次菜单**（幂等）。
  // 之前只定义了 `initBatchMenu()` 却没有调用点 —— 菜单永远不出现，属于典型"写了没接"。
  try { initBatchMenu(); } catch (e) { /* 菜单挂了不影响列表 */ }
  if (!domainsLoaded) await loadDomains();
  if (!taxLoaded) await loadTax();
  if (!colsLoaded) await loadCollections();
  await load();
  if (PERF_MODE && !window.__perfStarted) {
    window.__perfStarted = true;
    setTimeout(() => { runPerf().catch(() => {}); }, 300);
  }
}

/** R52：无头浏览器性能采样（`?perf=1` 时启用；4 次翻页的端到端毫秒 + 资源耗时）。 */
async function runPerf() {
  const out = { initial_ms: Math.round(performance.now() - (window.__perfT0 || 0)),
                samples: [], api: [] };
  const waitText = async (sel, prev, ms = 30000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      const el = $(sel);
      if (el && el.textContent !== prev) return true;
      await new Promise((r) => setTimeout(r, 20));
    }
    return false;
  };
  // 2 次热身（不计入）+ 6 次**翻到新页**的计量（每次都真的走一次取数，避免"来回翻缓存"虚快）
  for (let i = 0; i < 8; i++) {
    const before = ($("#p-page") || {}).textContent || "";
    const t = performance.now();
    const btn = $("#p-next");
    if (btn) btn.click();
    await waitText("#p-page", before);
    const dt = Math.round(performance.now() - t);
    out.samples.push(dt);
    if (i === 0) out.first_turn_ms = dt;
  }
  out.samples = out.samples.slice(2);   // 去掉两个热身样本
  out.api = performance.getEntriesByType("resource")
    .filter((e) => e.name.includes("/api/v1/papers"))
    .map((e) => Math.round(e.duration));
  const pre = document.createElement("pre");
  pre.id = "perf-json";
  pre.textContent = JSON.stringify(out);
  document.body.appendChild(pre);
  document.title = "PERF " + JSON.stringify(out);
  try { console.log("PERF " + JSON.stringify(out)); } catch (e) { /* 无控制台环境 */ }
  try {
    await fetch("/api/v1/diag/client-perf", { method: "POST",
      headers: { "content-type": "application/json" }, body: JSON.stringify(out) });
  } catch (e) { /* 诊断端点未启用时忽略 */ }
}

/** v1.18.0（R17-③）：规范门类下拉（学科方向）。 */
async function loadTax() {
  const sel = $("#p-tax");
  if (!sel) return;
  try {
    taxTree = await api.taxonomy();
    const opts = [`<option value="">全部方向</option>`]
      .concat((taxTree.topics || []).map((t) =>
        `<option value="${esc(t.slug)}">${esc(t.name)}（${esc(t.slug)}）</option>`));
    sel.innerHTML = opts.join("");
    sel.onchange = () => { state.tax = sel.value; state.page = 1; load(); };
    taxLoaded = true;
  } catch (e) { /* 分类接口不可用时保持"全部方向" */ }
}

/** 门类库里的中文一级名（徽章/详情都用它，别把 slug 直接显示给用户）。 */
function fieldCn(slug) {
  if (!slug || !taxTree) return slug || "";
  for (const d of (taxTree.disciplines || [])) {
    for (const f of (d.fields || [])) if (f.slug === slug) return f.name || slug;
  }
  return slug;
}

function topicCn(slug) {
  const t = (taxTree && (taxTree.topics || []).find((x) => x.slug === slug)) || null;
  return t ? (t.name || slug) : slug;
}

/** v1.18.0（R17-③）：我的分类（手动）面板：列表 + 新建/改名/删除。 */
async function loadCollections() {
  const box = $("#p-cols");
  if (!box) return;
  try {
    const d = await api.collections();
    const items = d.items || [];
    box.innerHTML =
      `<div class="cols-head"><span class="muted small">我的分类</span>
         <button id="p-col-new" class="small ghost" title="新建研究分类">＋</button></div>`
      + (items.length
        ? items.map((c) => `
          <div class="colrow${state.collection === c.slug ? " on" : ""}" data-slug="${esc(c.slug)}">
            <span class="colname" title="${esc(c.note || "")}">${esc(c.name)}</span>
            <span class="n">${c.docs}</span>
            <button class="mini" data-act="rename" title="改名">✎</button>
            <button class="mini" data-act="del" title="删除（不删论文）">✕</button>
          </div>`).join("")
        : '<div class="muted small" style="padding:4px 2px">还没有分类，点 ＋ 新建</div>')
      + (state.collection
        ? `<div class="colclear" id="p-col-clear">✕ 取消分类筛选</div>` : "");
    box.querySelector("#p-col-new").onclick = newCollection;
    const clr = box.querySelector("#p-col-clear");
    if (clr) clr.onclick = () => { state.collection = ""; state.page = 1; loadCollections(); load(); };
    box.querySelectorAll(".colrow").forEach((row) => {
      const slug = row.dataset.slug;
      row.querySelector(".colname").onclick = () => {
        state.collection = state.collection === slug ? "" : slug;
        state.page = 1; loadCollections(); load();
      };
      row.querySelector('[data-act="rename"]').onclick = async (ev) => {
        ev.stopPropagation();
        const cur = items.find((x) => x.slug === slug) || {};
        const name = prompt("分类新名称", cur.name || "");
        if (!name || name === cur.name) return;
        try { await api.collectionUpdate(slug, { name }); toast("已改名"); loadCollections(); }
        catch (e) { toast("改名失败：" + e.message, false); }
      };
      row.querySelector('[data-act="del"]').onclick = async (ev) => {
        ev.stopPropagation();
        // v1.22.0（R21-①）：说清连带影响——分类删了，它的综述切片与已编译版本也一并删除。
        if (!confirm(`删除分类「${row.querySelector(".colname").textContent}」？\n` +
                     "· 论文本身不会被删除（仍留在文献池与学科分类里）\n" +
                     "· 该分类在综述页的切片、以及它的历史版本会一并删除，**不可恢复**")) return;
        try {
          await api.collectionDelete(slug);
          if (state.collection === slug) state.collection = "";
          toast("已删除分类"); loadCollections(); load();
        } catch (e) { toast("删除失败：" + e.message, false); }
      };
    });
    colsLoaded = true;
  } catch (e) {
    box.innerHTML = `<div class="muted small">分类加载失败：${esc(e.message)}</div>`;
  }
}

/** 新建分类：**面板内联表单**（v1.18.0，R17-⑤ 视觉/门禁双重要求）。
 *  历史实现用 `window.prompt`：原生对话框既不显示已有分类，也无法被 Playwright 稳定驱动
 *  （上一版门禁因此多留了一个空分类在库里 = 尾巴）。这里改成一行输入 + 保存/取消。 */
function newCollection() {
  const box = $("#p-cols");
  if (!box) return;
  if (box.querySelector("#p-colnew")) { box.querySelector("#p-colnew input").focus(); return; }
  const head = box.querySelector(".cols-head");
  const form = document.createElement("div");
  form.id = "p-colnew";
  form.className = "colnew";
  form.innerHTML = `<input id="p-colnew-name" placeholder="新分类名（如 MoE 推理与通信）" maxlength="40">
    <input id="p-colnew-note" placeholder="这一类是什么？（可留空）" maxlength="120">
    <div class="colnew-acts">
      <button class="small primary" id="p-colnew-save">保存</button>
      <button class="small ghost" id="p-colnew-cancel">取消</button>
    </div>`;
  head.insertAdjacentElement("afterend", form);
  const nameEl = form.querySelector("#p-colnew-name");
  nameEl.focus();
  form.querySelector("#p-colnew-cancel").onclick = () => form.remove();
  form.querySelector("#p-colnew-save").onclick = async () => {
    const name = (nameEl.value || "").trim();
    if (!name) { toast("分类名不能为空", false); return; }
    const note = (form.querySelector("#p-colnew-note").value || "").trim();
    try {
      const r = await api.collectionNew({ name, note });
      toast(`已新建分类：${name}`);
      let added = 0;
      if (state.sel.size) {                     // 有勾选就顺手把它们加进去
        added = state.sel.size;
        await api.collectionDocs(r.slug, [...state.sel], "add");
      }
      form.remove();
      // P5/V51-504：成功统一收尾（清勾选 + 刷新选择条/列表），不再各写一套
      if (added) batchCommitSucceeded();
      if (added) toast(`并把 ${added} 篇加入该分类`);
      loadCollections(); load();
    } catch (e) { toast("新建失败：" + e.message, false); }
  };
}

/** 勾选条（多选 → 加入分类）。 */
function updateSelBar() {
  const bar = $("#p-selbar");
  const del = $("#p-seldel");
  const n = state.sel.size;
  if (bar) {
    bar.hidden = n === 0;
    const c = $("#p-selcount");
    if (c) c.textContent = `已选 ${n} 篇`;
  }
  if (del) {
    // v1.24.1（R24-①）：删除入口**只在勾选后出现**——卡片上不再常驻红色删除按钮，
    // 用户要删必须"勾选 → 删除所选 → 二次确认"，把误删概率压到最低。
    del.hidden = n === 0;
    del.textContent = n > 1 ? `删除所选（${n}）` : "删除所选";
  }
}

/** 加入分类：用**行内菜单**而不是 `prompt()`（v1.18.0，R17-⑤）。
 *  `prompt()` 既不显示分类篇数、也没法点"新建"，门禁也没法确定性点击
 *  （上一版只能输入序号，一改排序就点错，把论文加进了用户已有的分类）。
 *  菜单里每个分类一行 + 「＋ 新建分类并加入…」，全部可点、可被 Playwright 精确定位。 */
async function addSelectedToCollection() {
  if (!state.sel.size) return;
  const menu = $("#p-colmenu");
  if (!menu) return;
  let items = [];
  try { items = (await api.collections()).items || []; } catch (e) { items = []; }
  menu.innerHTML = items.map((c) =>
      `<button class="menu-item" data-slug="${esc(c.slug)}">${esc(c.name)}
         <span class="muted small">${c.docs} 篇</span></button>`).join("")
    + `<button class="menu-item" data-new="1">＋ 新建分类并加入…</button>`
    + `<div class="menu-foot muted small">已选 ${state.sel.size} 篇</div>`;
  // v1.37.0（C2）：`#p-colmenu` 与批量处理菜单同一个坑（`.menu{position:fixed}` 没坐标 →
  // 会弹在左上角）。这里按触发点定位；没有触发按钮时（从批量处理菜单进入）用批量处理按钮。
  const anchor = $("#p-batchmenu") || $("#p-seldel");
  try {
    if (anchor) {
      const r = anchor.getBoundingClientRect();
      const w = menu.offsetWidth || 220;
      menu.style.top = `${Math.round(r.bottom + 6)}px`;
      menu.style.left = `${Math.round(Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)))}px`;
    }
  } catch (e) { /* 定位失败不影响功能 */ }
  menu.hidden = false;
  // 第四十五轮 E1：**显式定位**（旧实现只置 hidden，`position:fixed` + `top/left:auto`
  // 用的是打开那一刻的静态位置，列表一滚/卡片一重绘就"漂走"）。
  // P5 修复：旧代码这里写的是 `placePopover(btn, …)` —— `btn` 根本不在作用域内，
  // ReferenceError 被 try 吞掉，等于从未跟随滚动/缩放重新定位（"低级错误"清扫项）。
  let _unplace = () => {};
  try {
    _unplace = placePopover(anchor, menu, { gap: 6 });
  } catch (e) { /* 定位失败不影响菜单可用 */ }
  menu.querySelectorAll("[data-slug]").forEach((b) => {
    b.onclick = async () => {
      menu.hidden = true;
      try { _unplace(); } catch (e) { /* 已清理 */ }
      try {
        const r = await api.collectionDocs(b.dataset.slug, [...state.sel], "add");
        batchCommitSucceeded();            // P5/V51-504：清勾选 + 刷新选择条/列表 + 任务条
        toast(`已加入 ${r.added} 篇（该分类共 ${r.total} 篇）`);
        loadCollections();
      } catch (e) { toast("加入失败：" + e.message, false); }
    };
  });
  const nw = menu.querySelector("[data-new]");
  if (nw) nw.onclick = async () => { menu.hidden = true; await newCollection(); };
}

document.addEventListener("click", (ev) => {
  const menu = document.getElementById("p-colmenu");
  if (!menu || menu.hidden) return;
  if (menu.contains(ev.target)) return;
  menu.hidden = true;
});

/** V40 门禁探针（v1.18.0，R17-③）：学科分类徽章 + 手动分类面板必须在页面上**真的出现**。
 *  用户第 3 条："不要再出现其实改了，但网页还保留旧信息的低级错误"——
 *  所以这里只报 DOM 实测值，不做任何"应该存在"的推断。 */
window.__taxProbe = () => {
  const cards = [...document.querySelectorAll("#p-list .card")];
  const badges = [...document.querySelectorAll("#p-list .badge.tax")];
  const opts = [...document.querySelectorAll("#p-tax option")].map((o) => o.value).filter(Boolean);
  const colRows = [...document.querySelectorAll("#p-cols .colrow")];
  return {
    cards: cards.length,
    taxBadges: badges.length,
    // 第四十四轮 A5d：**没学科的卡片有多少张**（`tax.status=pending_topic` 或 discipline 为空）。
    // V40 旧判据要求"每张卡都有徽章"，用户手动把某篇学科置空后就必然红 —— 那不是缺陷。
    noTax: cards.filter((c) => !c.querySelector(".badge.tax")).length,
    pendingTax: cards.filter((c) => {
      const b = c.querySelector(".badge.tax");
      return !b || /未分类|待定|pending/i.test((b.textContent || ""));
    }).length,
    taxTexts: badges.slice(0, 5).map((b) => (b.textContent || "").trim()),
    taxOptions: opts.length,
    taxSample: opts.slice(0, 3),
    colRows: colRows.length,
    colNames: colRows.map((r) => (r.querySelector(".colname") || {}).textContent || ""),
    pickBoxes: document.querySelectorAll("#p-list [data-pick]").length,
    hasPanel: !!document.getElementById("p-cols"),
    apiOk: typeof api.taxonomy === "function" && typeof api.collections === "function",
    // V44（v1.19.0，R18-③）：旧分类逻辑必须**彻底下线**
    domBadges: document.querySelectorAll("#p-list .badge.dom").length,
    filtersHTML: (document.getElementById("p-filters") || {}).innerHTML || "",
    // 只看**可见文本**：`net.dc-network` 是新门类里的方向 slug，不算旧域；
    // doc_id 属性里的旧域名会在搬目录后自动消失（V-M 系列另有断言）
    legacyVisible: (() => {
      const t = document.body.innerText || "";
      const bad = [/optical-interconnect/, /model-perf/, /(?<!net\.)\bdc-network\b/];
      return bad.filter((re) => re.test(t)).map((re) => String(re));
    })(),
  };
};

async function loadDomains() {
  // v1.19.0（R18-③）：**旧领域筛选整块下线**——领域（optical-interconnect / model-perf /
  // dc-network）是 v1.17 及以前的文件夹分类；现在只作"存档路径"出现在详情页。
  // 筛选只保留「学科方向」与「我的分类」。
  const box = $("#p-filters");
  if (box) box.innerHTML = "";
  domainsLoaded = true;
}

// R52：翻页体验——① 已有列表不清空（只轻微变淡），② AbortController 取消在途请求，
// ③ 4s 内的同参数翻页直接用内存快照（来回翻页瞬时），④ 任何写操作后 `load(true)` 强制刷新。
const NAV_TTL = 4000;
const navCache = new Map();
let loadAbort = null;
function _navKey() {
  return JSON.stringify([state.q, state.page, state.per, state.domain, state.translated,
                         state.tax, state.collection, state.sort, state.order,
                         state.docType, state.metaStatus]);
}
let prefetchTimer = null;
function schedulePrefetch() {
  // 预取是**真实优化**（用户点下一页时命中缓存），性能采样也必须包含它——否则量的是
  // "关掉优化之后"的假慢。
  if (prefetchTimer) clearTimeout(prefetchTimer);
  prefetchTimer = setTimeout(async () => {
    const next = state.page + 1;
    if (!state.total || next > Math.ceil(state.total / state.per)) return;
    const saved = state.page;
    state.page = next;
    const key = _navKey();
    state.page = saved;
    if (navCache.has(key)) return;
    try {
      const d = await api.papers(state.q, next, state.per, state.domain, state.translated,
                                 state.tax, state.collection, state.sort, state.order,
                                 state.docType, state.metaStatus);
      if (!navCache.has(key)) navCache.set(key, { t: Date.now(), d });
    } catch (e) { /* 预取失败不影响主流程 */ }
  }, 600);
}

document.addEventListener("click", (ev) => {
  const r = ev.target.closest && ev.target.closest("[data-retry]");
  if (r) { ev.preventDefault(); load(true); }
});

async function load(force = false) {
  const list = $("#p-list");
  const key = _navKey();
  if (!force) {
    const hit = navCache.get(key);
    if (hit && Date.now() - hit.t < NAV_TTL) {
      state.items = hit.d.items || [];
      state.total = hit.d.total || 0;
      render();
      return;
    }
  }
  if (loadAbort) { try { loadAbort.abort(); } catch (e) { /* ignore */ } }
  const _t0 = performance.now();
  const ctl = (typeof AbortController === "function") ? new AbortController() : null;
  loadAbort = ctl;
  const hasOld = !!(list && list.querySelector(".card"));
  if (list && !hasOld) list.innerHTML = `<div class="ui-state--loading ui-skel" aria-busy="true">
      ${Array.from({ length: 5 }, () => '<div class="ui-skel-row"><span class="skel w60"></span><span class="skel w90"></span></div>').join("")}
      <div class="muted small">载入文献…</div></div>`;
  if (list && hasOld) list.classList.add("loading-dim");
  try {
    const d = await api.papers(state.q, state.page, state.per, state.domain, state.translated,
                              state.tax, state.collection, state.sort, state.order,
                              state.docType, state.metaStatus, ctl ? ctl.signal : null);
    if (ctl && ctl.signal.aborted) return;
    navCache.set(key, { t: Date.now(), d });
    if (navCache.size > 60) navCache.delete(navCache.keys().next().value);
    // R53 P2-12：骨架立即渲染、数据到即替换（不做人为延迟——性能红线优先于"防闪"）
    state.items = d.items || [];
    state.total = d.total || 0;
    render();
    schedulePrefetch();          // R52：空闲时预取下一页，点击时命中 navCache
  } catch (e) {
    if (ctl && ctl.signal.aborted) return;
    if (list) list.innerHTML = `<div class="empty is-error">加载失败：${esc(e.message)}<br>${esc(e.hint || "")}<button class="small ghost retry" data-retry>重试</button></div>`;
  } finally {
    if (loadAbort === ctl) loadAbort = null;
    if (list) list.classList.remove("loading-dim");
  }
}

/** v1.48.0（B2-04）：文献类型徽标——`paper/thesis/book/report` 给中文名，
 *  `slides`/`unknown` 归"幻灯片/其他"；`doc_type` 为空（存量未判定）不显示类型徽标。 */
const DOC_TYPE_LABEL = { paper: "论文", thesis: "学位论文", book: "专著",
                         report: "报告", slides: "幻灯片", unknown: "其他" };
function typeBadge(dt) {
  const v = String(dt || "");
  if (!v) return "";
  const label = DOC_TYPE_LABEL[v] || "其他";
  return `<span class="badge dtype" title="文献类型：${esc(label)}（doc_type=${esc(v)}）">${esc(label)}</span>`;
}
/** "待补"徽标（B2-04）：`meta_status=pending` = 类型未定或标题/作者有硬缺陷。 */
function pendingBadge(ms) {
  if (String(ms || "") !== "pending") return "";
  return '<span class="badge pending" title="元数据待补：类型未定或标题/作者有硬缺陷；点「编辑元数据」可纠正">待补</span>';
}

function render() {
  const list = $("#p-list");
  $("#p-count").textContent = `共 ${state.total} 篇`
    + (state.translated === "1" ? "（有译文，含仅部分页已译）"
      : state.translated === "0" ? "（未译）" : "")
    + (state.metaStatus === "pending" ? "（待补元数据）" : "")
    + (state.docType ? `（${DOC_TYPE_LABEL[state.docType] || state.docType}）` : "");
  const _pages = Math.max(1, Math.ceil(state.total / state.per));
  $("#p-page").textContent = `第 ${state.page} / ${_pages} 页`;
  try {
    const _g = document.getElementById("p-guide");
    if (_g) _g.hidden = !(state.total > 0 && state.total <= 5);
  } catch (e) { /* ignore */ }
  const _prev = $("#p-prev"), _next = $("#p-next");
  if (_prev) _prev.disabled = state.page <= 1;
  if (_next) _next.disabled = state.page >= _pages;
  if (!state.items.length) {
    list.innerHTML = `<div class="empty">没有符合条件的文献</div>`;
    return;
  }
  list.innerHTML = state.items.map((p) => {
    const tx = p.tax || {};
    const taxLabel = tx.topic ? topicCn(tx.topic)
      : (tx.field ? `${fieldCn(tx.field)} · 方向待定`
        : (tx.status === "unclassified" ? "未分类" : ""));
    const taxTitle = tx.topic
      ? `学科方向：${taxLabel}（规则匹配度（非概率，未校准）${tx.confidence}，${tx.source === "manual" ? "手动" : "自动"}${(tx.topics || []).length > 1 ? "，并列 " + (tx.topics || []).slice(1).join(" / ") : ""}）`
      : "学科分类：待定（可在详情里手动指定）";
    const cols = (p.collections || []).slice(0, 2).map((n) => `<span class="chip col">${esc(n)}</span>`).join("");
    const sel = state.sel.has(p.doc_id);
    return `
    <div class="card${sel ? " selected" : ""}" data-doc="${esc(p.doc_id)}" data-sort-key="${esc(
      state.sort === "title" ? String(p.title || "").toLowerCase()
      : state.sort === "year" ? String(p.year || 0)
      : String(p.added_ts || p.added || ""))}">
      <label class="pick"><input type="checkbox" data-pick="${esc(p.doc_id)}"${sel ? " checked" : ""}></label>
      <div class="card-body">
        <h4>${esc(shortTitle(p.title, 140))}</h4>
        <div class="row meta">
          ${p.year ? `<span>${esc(p.year)}</span>` : ""}
          ${p.venue ? `<span class="venue">${esc(shortTitle(p.venue, 46))}</span>` : ""}
          ${p.has_pdf ? '<span class="meta-flag">PDF</span>' : ""}
          ${p.has_note ? '<span class="meta-flag">笔记</span>' : ""}
          ${p.has_translation
            ? `<span class="badge tr" title="已翻译 ${p.translated_pages}/${p.total_pages} 页">已译 ${p.translated_pages}/${p.total_pages}</span>`
            : ""}
          ${p.is_new ? '<span class="badge new" title="一周内新入库">NEW</span>' : ""}
        </div>
        <div class="row status">
          ${typeBadge(p.doc_type)}
          ${pendingBadge(p.meta_status)}
          ${taxLabel ? `<span class="badge tax${tx.status === "unclassified" ? " weak" : ""}" title="${esc(taxTitle)}">${esc(taxLabel)}</span>` : ""}
          ${cols}
        </div>
        <div class="acts">
          <button class="small${p.has_translation ? " primary" : ""}" data-act="read">${p.has_translation ? "看译文" : "打开阅读器"}</button>
          <button class="small ghost" data-act="detail">详情</button>
          <button class="small ghost act-more" data-act="more" aria-expanded="false" title="更多操作">⋯</button>
          <button class="small ghost act-extra" data-act="meta"
                  title="改标题/作者/年份/类型/出版社/ISBN/学位/导师（非标准 PDF 可在这里纠正）">编辑元数据</button>
          <span class="colmenu-wrap act-extra">
            <button class="small ghost" data-act="cite">文献引用 ▾</button>
            <div class="menu" data-citemenu hidden></div>
          </span>
          <button class="small ghost act-extra" data-act="ask">就此提问</button>
        </div>
      </div>
    </div>`;
  }).join("");

  list.querySelectorAll("[data-pick]").forEach((cb) => {
    cb.onchange = () => {
      if (cb.checked) state.sel.add(cb.dataset.pick);
      else state.sel.delete(cb.dataset.pick);
      const _c = cb.closest(".card");
      if (_c) _c.classList.toggle("selected", cb.checked);
      updateSelBar();
    };
  });
  list.querySelectorAll(".card").forEach((card) => {
    const docId = card.dataset.doc;
    const p = state.items.find((x) => x.doc_id === docId);
    card.querySelector('[data-act="detail"]').onclick = () => openDetail(docId);
    const _more = card.querySelector('[data-act="more"]');
    if (_more) _more.onclick = (ev) => {
      ev.stopPropagation();
      const on = card.classList.toggle("show-extra");
      _more.setAttribute("aria-expanded", on ? "true" : "false");
    };
    card.querySelector('[data-act="meta"]').onclick = () => openDetail(docId, { focusMeta: true });
    card.querySelector('[data-act="read"]').onclick = () => window.zjnote.openReader(docId, 1);
    card.querySelector('[data-act="ask"]').onclick = () =>
      window.zjnote.askAbout(`《${p.title}》的主要方法是什么？`);
    card.querySelector('[data-act="cite"]').onclick = async (ev) => {
      ev.stopPropagation();
      try {
        // v1.33.0（第 32 轮·C）：只取引用（`/doc/citations`），不再为了一次复制去拉整份详情
        const d = await api.citations(docId);
        openCiteMenu(card.querySelector('[data-act="cite"]'), d);
      } catch (e) { toast("读取引用失败：" + e.message, false); }
    };
  });
}

/** v1.24.1（R24-①）：**勾选 → 删除所选**（用户第 1 条）。
 *
 * 为什么改成两步：卡片上常驻的红色「删除」按钮既突兀、又把"误点一次就进删除流程"的概率拉满。
 * 现在删除入口只在勾选后出现在选择条里，且多选时要键入 `DELETE` 才解锁——
 * 而单篇仍走原来的"键入标题前 12 字"（更严）。
 */
async function deleteSelected() {
  const ids = [...state.sel];
  if (!ids.length) return;
  if (ids.length === 1) return openDelete(ids[0]);
  const imps = [];
  for (const id of ids) {
    try {
      const imp = await api.paperDeleteImpact(id);
      if (imp && imp.ok !== false) imps.push(imp);
    } catch (e) { /* 单篇影响清单失败不影响其余 */ }
  }
  if (!imps.length) return toast("读取影响清单失败，未删除任何文献", false);
  const lines = [`将**彻底删除** ${imps.length} 篇文献（不可恢复）：`, ""];
  for (const imp of imps.slice(0, 15)) {
    lines.push(`· ${imp.title || imp.doc_id}`);
    lines.push(`    ${imp.pages} 页 · ${imp.chunks} 块 · ${imp.tables} 张表 · ${imp.notes} 条笔记`
      + ` · 被 ${imp.survey_runs} 个综述版本引用`);
  }
  if (imps.length > 15) lines.push(`… 另有 ${imps.length - 15} 篇`);
  lines.push("", "确认请输入 DELETE（大写）：");
  const typed = window.prompt(lines.join("\n"), "");
  if (typed === null) return;
  if (String(typed).trim().toUpperCase() !== "DELETE") {
    return toast("未输入 DELETE，已取消删除", false);
  }
  let ok = 0, fail = 0, dirs = 0, rows = 0, slices = 0;
  for (const imp of imps) {
    const docId = imp.doc_id || imp.docId;
    try {
      const r = await api.paperDelete(docId, String(imp.confirm_hint || ""));
      if (r && r.ok === false) { fail++; continue; }
      ok++;
      dirs += (r.dirs_removed || []).length;
      rows += Object.values(r.rows_removed || {}).reduce((a, b) => a + b, 0);
      slices += (r.slices_marked || []).length;
    } catch (e) { fail++; }
  }
  // P5/V51-504：统一成功收尾（清勾选 + 刷新选择条/列表 + 任务条），列表从服务端重取
  batchCommitSucceeded({ reload: true });
  loadCollections();
  toast(`已删除 ${ok} 篇（${dirs} 个目录 · ${rows} 行记录 · ${slices} 个切片待重编）`
    + (fail ? ` · 失败 ${fail} 篇` : ""));
}

/** v1.24.0（R23-E）：删除文献的**影响清单 + 输入标题确认**（用户决策：彻底删、不可恢复）。
 *
 * 为什么这么重：一次删除会清掉 PDF / 译文 / 图内文字 / 版面 / 分类归属，
 * 并把引用它的综述切片标 stale。旧库**没有删除入口**，所以这里宁慢勿错。
 */
async function openDelete(docId) {
  let imp;
  try {
    imp = await api.paperDeleteImpact(docId);
  } catch (e) { return toast("读取影响清单失败：" + e.message, false); }
  if (!imp || imp.ok === false) return toast(imp?.error || "文献不存在", false);
  // v1.54.0：confirm_hint 可能是带尾随空格的标题前缀（如 "Audit Extra "）；旧前端用 trim 后的输入
  // 去比未 trim 的 hint → 永远不匹配、删除被取消（用户侧实测）。统一 trim 后再展示/比较/提交。
  const hint = String(imp.confirm_hint || "").trim();
  const lines = [
    `标题：${imp.title || docId}`,
    "",
    "将**彻底删除**（不可恢复）：",
    `· 元数据 / 检索块 / 版面 / 表格 / 分类：${imp.chunks} 块 · ${imp.pages} 页版面 · ${imp.tables} 张表`,
    `· 笔记：${imp.notes} 条`,
    `· 分类归属：${(imp.collections || []).join("、") || "无"}`,
    `· 引用它的综述版本：${imp.survey_runs} 个（切片 ${(imp.survey_slugs || []).join("、") || "无"} 会被标记为"需重编"）`,
    "",
    `请输入标题前 ${hint.length} 个字符以确认：`,
  ];
  const typed = window.prompt(lines.join("\n"), "");
  if (typed === null) return;
  if (String(typed).trim().toLowerCase() !== hint.toLowerCase()) {
    return toast("确认串不匹配，已取消删除", false);
  }
  try {
    const r = await api.paperDelete(docId, hint);
    if (r && r.ok === false) return toast(r.error || "删除失败", false);
    const dirs = (r.dirs_removed || []).length;
    const rows = Object.values(r.rows_removed || {}).reduce((a, b) => a + b, 0);
    // P5/V51-504：统一成功收尾（清勾选 + 刷新选择条/列表 + 任务条）
    batchCommitSucceeded({ reload: true });
    toast(`已彻底删除（${dirs} 个目录 · ${rows} 行记录 · 标记 ${ (r.slices_marked || []).length } 个切片待重编）`);
  } catch (e) { toast("删除失败：" + e.message, false); }
}

async function openDetail(docId, opts = {}) {
  const box = $("#p-detail");
  // v1.22.0（R21-⑤）：记住打开者，关闭后焦点回原按钮（键盘/读屏用户不迷路）
  if (box.hidden) rememberOpener(box);
  box.hidden = false;
  box.innerHTML = `<div class="empty"><span class="spinner"></span> 载入详情…</div>`;
  try {
    const d = await api.paper(docId);
    const m = d.meta || {};
    const c = d.citations || {};
    const _tx = d.tax || {};
    const taxDetail = _tx.topic
      ? `${esc(topicCn(_tx.topic))} <span class="muted small">（${esc(_tx.topic)} · 规则匹配度（非概率，未校准）${esc(String(_tx.confidence))} · ${_tx.source === "manual" ? "手动" : "自动"}）</span>`
      : (_tx.status === "unclassified" ? '<span class="muted">未分类（待定）</span>'
        : `<span class="muted">方向待定${_tx.field ? "（" + esc(fieldCn(_tx.field)) + "）" : ""}</span>`);
    box.innerHTML = `
      <h3>${esc(m.title || docId)}</h3>
      <dl class="kv">
        <dt>文档</dt><dd>${esc(docId)}</dd>
        <dt>作者</dt><dd>${(m.authors || []).filter(Boolean).length
          ? esc((m.authors || []).filter(Boolean).join(", "))
          : '<span class="txt-bad">⚠ 作者缺失（元数据不全，引用里会显示「[作者缺失]」）</span>'}</dd>
        <dt>发表</dt><dd>${esc(m.venue || "—")} ${esc(String(m.year || ""))}</dd>
        <dt>DOI</dt><dd>${m.doi ? `<a href="https://doi.org/${esc(m.doi)}" target="_blank">${esc(m.doi)}</a>` : "—"}</dd>
        <dt>arXiv</dt><dd>${m.arxiv ? `<a href="https://arxiv.org/abs/${esc(m.arxiv)}" target="_blank">${esc(m.arxiv)}</a>` : "—"}</dd>
        <dt>标题键</dt><dd>${esc(m.bibkey || "")}</dd>
        <dt>文档类型</dt><dd>${typeBadge(d.doc_type) || '<span class="muted">未判定</span>'}
          ${d.meta_status === "pending" ? pendingBadge(d.meta_status) : ""}</dd>
        <dt>学科分类</dt><dd>${taxDetail}</dd>
        <dt>存档路径</dt><dd class="muted small">papers/${esc(docId)}/</dd>
      </dl>
      <div class="acts" style="display:flex;gap:8px;margin:8px 0 12px">
        <select id="d-tax-disc" style="max-width:180px" title="学科门类">
          <option value="">（门类…）</option>
          ${((taxTree && taxTree.disciplines) || []).map((x) =>
            `<option value="${esc(x.slug)}">${esc(x.name)}</option>`).join("")}
        </select>
        <select id="d-tax" style="max-width:260px">
          <option value="">（手动指定方向…）</option>
        </select>
        <button class="small" id="d-tax-save">保存分类</button>
        <button class="small ghost" id="d-tax-auto" title="清空手动指定，按关键词自动分类">恢复自动</button>
      </div>
      ${(() => {
        // v1.48.0（B2-04）：「编辑元数据」表单（基础/出版/学位三组）。字段白名单与下拉选项
        // 全部来自 `/api/v1/paper` 的 `meta_edit`（不把后端枚举抄到前端）；保存只提交改过的字段。
        const me = d.meta_edit || {};
        const dts = me.doc_types || ["paper", "thesis", "book", "report", "slides", "unknown"];
        const mss = me.meta_statuses || ["pending", "confirmed"];
        const _dtCur = String(d.doc_type || m.doc_type || "");
        const _msCur = String(d.meta_status || m.meta_status || "");
        const inp = (id, label, val, attrs = "") =>
          `<div class="mrow" style="display:flex;gap:8px;align-items:center;margin:5px 0">
             <label class="paper-form-label">${label}</label>
             <input id="${id}" type="text" style="flex:1;min-width:0" value="${esc(val || "")}" ${attrs}>
           </div>`;
        return `
      <details id="d-meta-box" style="margin:10px 0 12px;border:1px solid var(--line);border-radius:9px;padding:8px 12px">
        <summary style="cursor:pointer"><b>编辑元数据</b>
          <span class="muted small">（非标准 PDF 可在这里纠正标题/作者/类型/出版社/学位；保存后列表·详情·引用立刻刷新）</span></summary>
        <div id="d-meta-form" style="margin-top:8px">
          <div class="muted small" style="margin:8px 0 2px"><b>基础</b></div>
          ${inp("d-m-title", "标题", m.title || "")}
          ${inp("d-m-authors", "作者", (m.authors || []).filter(Boolean).join("; "), 'placeholder="多人用 ; 或 , 分隔"')}
          <div class="mrow" style="display:flex;gap:8px;align-items:center;margin:5px 0">
            <label class="paper-form-label">年份</label>
            <input id="d-m-year" type="number" min="1800" max="2100" style="flex:1;min-width:0"
                   value="${esc(String(m.year || ""))}">
          </div>
          ${inp("d-m-venue", "出处", m.venue || "")}
          <div class="muted small" style="margin:10px 0 2px"><b>出版</b></div>
          <div class="mrow" style="display:flex;gap:8px;align-items:center;margin:5px 0">
            <label class="paper-form-label">文献类型</label>
            <select id="d-m-doctype" style="flex:1;min-width:0">
              ${dts.map((t) => `<option value="${esc(t)}"${t === _dtCur ? " selected" : ""}>${esc(DOC_TYPE_LABEL[t] || t)}（${esc(t)}）</option>`).join("")}
            </select>
          </div>
          <div class="mrow" style="display:flex;gap:8px;align-items:center;margin:5px 0">
            <label class="paper-form-label">元数据状态</label>
            <select id="d-m-metastatus" style="flex:1;min-width:0">
              ${mss.map((s) => `<option value="${esc(s)}"${s === _msCur ? " selected" : ""}>${s === "pending" ? "待补（pending）" : "已确认（confirmed）"}</option>`).join("")}
            </select>
          </div>
          ${inp("d-m-publisher", "出版社/机构", m.publisher || "")}
          ${inp("d-m-isbn", "ISBN", m.isbn || "")}
          ${inp("d-m-doi", "DOI", m.doi || "")}
          ${inp("d-m-arxiv", "arXiv", m.arxiv || "")}
          <div class="muted small" style="margin:10px 0 2px"><b>学位</b></div>
          ${inp("d-m-degree", "学位", m.degree || "", 'placeholder="硕士 / 博士"')}
          ${inp("d-m-advisor", "导师", m.advisor || "")}
          <div class="acts" style="display:flex;gap:8px;align-items:center;margin-top:10px">
            <button class="primary small" id="d-m-save">保存元数据</button>
            <button class="small ghost" id="d-m-reset">还原</button>
            <span class="muted small" id="d-m-hint">只提交改动过的字段；保存后生成审计行</span>
          </div>
        </div>
      </details>`;
      })()}
      <div class="acts" style="display:flex;gap:8px;margin:10px 0">
        <button class="primary small" id="d-read">打开阅读器</button>
        ${d.has_pdf ? `<a class="small" style="padding:6px 10px;border:1px solid var(--line);border-radius:7px" href="${api.pdfUrl(docId)}" target="_blank">原始 PDF</a>` : ""}
      </div>
      <h3>引用${(d.missing && d.missing.length) ? `
        <span class="small txt-bad" style="font-weight:600"
              title="缺少：${esc(d.missing.join(", "))}">
          ⚠ 缺 ${d.missing.length} 项（${esc(d.missing.join(" / "))}）</span>` : ""}</h3>
      ${Object.keys(c).some((k) => String(c[k] || "").includes("[作者缺失]")) ? `
        <div class="small txt-bad" style="margin:0 0 8px">
          ⚠ 该条目缺作者元数据：引用按规范**显式标注**「[作者缺失]」而不是省略作者栏。
          补全作者可修剪录入库（会优先读 PDF 内置 /Author 与 arXiv 元数据）。
        </div>` : ""}
      ${["auto", "gbt7714", "ieee", "acl", "bibtex"].map((k) => `
        <div class="row small muted" style="display:flex;gap:8px;align-items:center">
          <b>${k}</b><span class="grow"></span>
          <button class="small ghost" data-copy="${k}">复制</button>
        </div>
        <pre class="cite" id="cite-${k}">${esc(c[k] || "")}</pre>`).join("")}
      <h3>我的笔记（${(d.notes || []).length}）</h3>
      <div>${(d.notes || []).map((n) => `
        <div class="note-item"><div class="meta">${esc(n.kind)} · p.${esc(n.page || "—")} · ${esc(n.created_at || "")}</div>
        <div>${esc(n.content)}</div></div>`).join("") || '<div class="muted small">暂无</div>'}</div>
      <h3>精读笔记</h3>
      <div class="md" style="border:0;padding:0">${md(d.note_md || "（暂无 note.md）")}</div>`;
    // v1.22.0（R21-⑤）：统一抽屉行为——右上角吸顶 ×、Esc、点外部关闭、焦点回归
    attachDrawer(box, { title: "论文详情" });
    const taxSel = box.querySelector("#d-tax");
    const taxDisc = box.querySelector("#d-tax-disc");
    const taxSave = box.querySelector("#d-tax-save");
    // 第四十五轮 P2（D-3）：**两级选择器**。旧实现把 177 个方向平铺进一个下拉，
    // 既找不到、也体现不出"门类→方向"的层级；用户明确要求能跨学科迁移。
    const _topics = (taxTree && taxTree.topics) || [];
    const _fillTopics = (disc, selected) => {
      if (!taxSel) return;
      const rows = _topics.filter((t) => !disc || t.discipline === disc);
      const byField = new Map();
      for (const t of rows) {
        const k = t.field || "";
        if (!byField.has(k)) byField.set(k, []);
        byField.get(k).push(t);
      }
      const opts = [`<option value="">（手动指定方向…）</option>`];
      for (const [f, list] of byField) {
        const label = f ? f : "（未归入一级）";
        opts.push(`<optgroup label="${esc(label)}">`);
        for (const t of list) {
          opts.push(`<option value="${esc(t.slug)}"${(selected === t.slug || _tx.topic === t.slug) ? " selected" : ""}>`
            + `${esc(t.name)}（${esc(t.slug)}）</option>`);
        }
        opts.push("</optgroup>");
      }
      taxSel.innerHTML = opts.join("");
      if (selected) taxSel.value = selected;
    };
    if (taxDisc && taxSel) {
      const cur = _topics.find((t) => t.slug === _tx.topic);
      taxDisc.value = (cur && cur.discipline) || "";
      _fillTopics(taxDisc.value, _tx.topic || "");
      taxDisc.onchange = () => _fillTopics(taxDisc.value, "");
    }
    if (taxSel && taxSave) {
      taxSave.onclick = async () => {
        if (!taxSel.value) { toast("先选一个方向", false); return; }
        try {
          const r = await api.setPaperTax(docId, taxSel.value);
          if (r && r.doc_id && r.doc_id !== docId) {
            // 跨学科会自动迁移目录/doc_id/侧车（relocate.move_paper），必须如实告诉用户
            toast(`已迁到「${topicCn(taxSel.value)}」，存档路径更新为 ${r.doc_id}`);
            box.hidden = true;
            load(true);
          } else {
            toast(`已设为「${topicCn(taxSel.value)}」（手动分类不会被自动覆盖）`);
            load(true);
          }
        } catch (e) { toast("保存失败：" + e.message, false); }
      };
      const auto = box.querySelector("#d-tax-auto");
      if (auto) auto.onclick = async () => {
        try {
          await api.setPaperTax(docId, "");
          toast("已恢复自动分类（下次全量重分类会重算）");
          load(true);
        } catch (e) { toast("操作失败：" + e.message, false); }
      };
    }
    // v1.48.0（B2-04）：**编辑元数据**表单接线。只提交改动过的字段（未编辑字段逐字节不变），
    // 保存成功后 `load()` 刷新列表 + 重开详情（引用随后端派生刷新一起变）。
    const mBox = box.querySelector("#d-meta-box");
    const mSave = box.querySelector("#d-m-save");
    if (mBox && opts.focusMeta) {
      mBox.open = true;
      try { mBox.scrollIntoView({ block: "start" }); } catch (e) { /* 老浏览器忽略 */ }
    }
    if (mSave) {
      const v = (id) => String((box.querySelector(id) || {}).value ?? "");
      mSave.onclick = async () => {
        const payload = { doc_id: docId };
        const tNew = v("#d-m-title").trim();
        if (tNew !== String(m.title || "").trim()) payload.title = tNew;
        const auNew = v("#d-m-authors").split(/[;；,，、]/).map((s) => s.trim()).filter(Boolean);
        const auOld = (m.authors || []).filter(Boolean).map((s) => String(s).trim());
        if (JSON.stringify(auNew) !== JSON.stringify(auOld)) payload.authors = auNew;
        const yRaw = v("#d-m-year").trim();
        const yNew = yRaw ? Number(yRaw) : null;
        const yOld = (m.year === "" || m.year == null) ? null : Number(m.year);
        if (yNew !== yOld) payload.year = yNew;
        const venueNew = v("#d-m-venue").trim();
        if (venueNew !== String(m.venue || "").trim()) payload.venue = venueNew;
        for (const [id, key] of [["#d-m-publisher", "publisher"], ["#d-m-isbn", "isbn"],
                                 ["#d-m-doi", "doi"], ["#d-m-arxiv", "arxiv"],
                                 ["#d-m-degree", "degree"], ["#d-m-advisor", "advisor"]]) {
          const nv = v(id).trim();
          if (nv !== String(m[key] || "").trim()) payload[key] = nv;
        }
        const dtNew = v("#d-m-doctype");
        const dtCur = String(d.doc_type || m.doc_type || "");
        if (dtNew && dtNew !== dtCur) payload.doc_type = dtNew;
        const msNew = v("#d-m-metastatus");
        const msCur = String(d.meta_status || m.meta_status || "");
        if (msNew && msNew !== msCur) payload.meta_status = msNew;
        if (Object.keys(payload).length === 1) return toast("没有改动任何字段", { type: "info" });
        mSave.disabled = true;
        try {
          const r = await api.paperMetaEdit(payload);
          if (r && r.ok === false) throw new Error(r.error || "保存失败");
          const chg = (r && r.changed) || [];
          toast(`已保存元数据：${chg.join(" / ") || "无变化"}`
                + (r && r.audit ? "（已记审计）" : ""));
          await load(true);
          await openDetail(docId, { focusMeta: true });
        } catch (e) {
          mSave.disabled = false;
          toast("保存失败：" + e.message, false);
        }
      };
      const mReset = box.querySelector("#d-m-reset");
      if (mReset) mReset.onclick = () => openDetail(docId, { focusMeta: true });
    }
    box.querySelector("#d-read").onclick = () => { box.hidden = true; window.zjnote.openReader(docId, 1); };
    box.querySelectorAll("[data-copy]").forEach((b) => {
      b.onclick = async () => {
        await navigator.clipboard.writeText(c[b.dataset.copy] || "");
        toast(`已复制 ${b.dataset.copy}`);
      };
    });
    // 综述式引用记号可点击
    box.querySelectorAll(".cite[data-k]").forEach((a) => {
      a.onclick = () => toast("该引用键：" + a.dataset.k);
    });
  } catch (e) {
    box.innerHTML = `<div class="empty">详情加载失败：${esc(e.message)}</div>`;
  }
}

$("#p-q").addEventListener("input", debounce((e) => { state.q = e.target.value; state.page = 1; load(); }, 320));
$("#p-refresh").onclick = () => load(true);
/** 译文筛选（v1.12.0，L1）：此前 select 只触发 load() 却没把值传进 API——
 *  选了「已译」等于没选（用户反馈"文献池没有已译选项"的真实原因）。
 *  现在 select 与快捷 chip 共用 state.translated，二者必须同源。 */
function setTranslated(v) {
  state.translated = v;
  state.page = 1;
  const sel = document.getElementById("p-translated");
  if (sel && sel.value !== v) sel.value = v;
  document.querySelectorAll("#p-trchips [data-tr]").forEach((b) => {
    const on = b.dataset.tr === v;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  load();
}
/** 门禁用钩子（W15）：切到指定译文筛选并等列表落定，返回可断言的量测。 */
window.__papersFilter = async (v) => {
  setTranslated(v);
  for (let i = 0; i < 60; i++) {                     // 最多等 6s
    await new Promise((r) => setTimeout(r, 100));
    if (!document.querySelector("#p-list .empty .spinner")) break;
  }
  const cards = [...document.querySelectorAll("#p-list .card")];
  const withTr = cards.filter((c) => c.querySelector(".badge.tr")).length;
  return {
    filter: state.translated,
    total: state.total,
    cards: cards.length,
    withTr,
    allTranslated: cards.length > 0 && withTr === cards.length,
    count: String((document.querySelector("#p-count") || {}).textContent || ""),
    chips: document.querySelectorAll("#p-trchips [data-tr]").length,
    onChip: (document.querySelector("#p-trchips .chip.on") || {}).dataset
      ? document.querySelector("#p-trchips .chip.on").dataset.tr : null,
  };
};

const trSel = document.getElementById("p-translated");
if (trSel) trSel.onchange = () => setTranslated(trSel.value);
/** 排序（v1.29.0，P6/P7）：下拉值是 `sort:order` 复合串，拆开存进 state。
 *  切换排序必须把页码打回第 1 页，否则会停在"新排序的第 3 页"上，用户以为没生效。 */
function setSort(v) {
  const [s0, o0] = String(v || "added:desc").split(":");
  state.sort = s0 || "added";
  state.order = o0 === "asc" ? "asc" : "desc";
  state.page = 1;
  const el = document.getElementById("p-sort");
  if (el && el.value !== v) el.value = v;
  load();
}
const sortSel = document.getElementById("p-sort");
if (sortSel) {
  sortSel.value = `${state.sort}:${state.order}`;
  sortSel.onchange = () => setSort(sortSel.value);
}
/** 门禁用钩子（W64）：切排序并等列表落定，返回可断言的量测（顺序 + NEW 徽标一致性）。 */
window.__papersSort = async (v) => {
  setSort(v);
  for (let i = 0; i < 80; i++) {                     // 最多等 8s
    await new Promise((r) => setTimeout(r, 100));
    if (!document.querySelector("#p-list .empty .spinner")) break;
  }
  const cards = [...document.querySelectorAll("#p-list .card")];
  const seq = cards.map((c) => String((c.dataset.sortKey || "")));
  const news = cards.filter((c) => c.querySelector(".badge.new")).length;
  const items = state.items || [];
  return {
    sort: state.sort, order: state.order, value: sortSel ? sortSel.value : null,
    cards: cards.length, seq,
    news,
    isNew: items.filter((p) => p.is_new).length,
    addedSeq: items.map((p) => String(p.added_ts || p.added || "")),
    yearSeq: items.map((p) => p.year || 0),
    total: state.total,
  };
};
document.querySelectorAll("#p-trchips [data-tr]").forEach((b) => {
  b.onclick = () => setTranslated(b.dataset.tr);
});
/** v1.48.0（B2-04）：**类型筛选** + **「待补」快捷筛选**（meta_status=pending）。
 *  与译文 chips 同一形态：`state` 是唯一真源，控件只是它的视图；切换必须回第 1 页
 *  （否则会停在"新筛选的第 3 页"上，用户以为筛选没生效）。 */
function setDocType(v) {
  state.docType = v || "";
  state.page = 1;
  const sel = document.getElementById("p-doctype");
  if (sel && sel.value !== state.docType) sel.value = state.docType;
  load();
}
function setPending(on) {
  state.metaStatus = on ? "pending" : "";
  state.page = 1;
  const chip = document.getElementById("p-pending");
  if (chip) {
    chip.classList.toggle("on", !!on);
    chip.setAttribute("aria-pressed", on ? "true" : "false");
  }
  load();
}
const dtSel = document.getElementById("p-doctype");
if (dtSel) dtSel.onchange = () => setDocType(dtSel.value);
const pendChip = document.getElementById("p-pending");
if (pendChip) pendChip.onclick = () => setPending(state.metaStatus !== "pending");
const delBtn = $("#p-seldel");
if (delBtn) delBtn.onclick = () => { deleteSelected(); };
const batchBtn = $("#p-batchtr");
if (batchBtn) batchBtn.onclick = () => openBatchTranslate();
const selAll = $("#p-selall");
if (selAll) selAll.onclick = () => {
  state.items.forEach((p) => state.sel.add(p.doc_id));
  render(); updateSelBar();
};
/* v1.36.0（L）：**全选所有**（跨页）。实现要点：
   ① 复用 `api.papers(...)` 的同一组筛选参数，只把 `per` 放大到 `state.total` 一次取全（不自己拼 query）；
   ② 上限守卫：若总数超过批量上限（沿用 batch dry_run 的 409 语义，这里只做前端提示），
      按钮置灰并说明原因，**不静默截断**；
   ③ 取数失败时不清空既有选择，只 toast 报错。 */
/* v1.36.0（B1/B2）：统一「批量处理 ▾」菜单。
   五项全部复用既有后端：翻译走 `openBatchTranslate(mode)`（`/batch/translate` 新增 mode）；
   精读走 `notes_gen` 的既有链路（`/batch/notes` 薄封装，按 doc 逐篇排队）；
   加入分类直接复用 `addSelectedToCollection()`。**不新造任务类型**。 */
function _batchIdsOrWarn() {
  const ids = [...state.sel];
  if (!ids.length) { toast("先勾选文献（可用「全选本页 / 全选所有」）", false); return null; }
  return ids;
}
async function runBatchNotes(kind) {
  const ids = _batchIdsOrWarn(); if (!ids) return;
  const note = kind === "full" ? "full" : "tldr";
  const label = kind === "full" ? "批量精读·完整" : "批量精读·TL;DR";
  // P5/V51-504：与批量翻译同一约定 —— 成功后清勾选、刷新选择条/列表、按钮/菜单复位；
  // 失败保留勾选只报原因（用户可重试）。前端幂等：同一批在途只发一次请求。
  try {
    const r = await batchInflightRun(`batchNotes|${note}|${ids.join(",")}`,
      () => api.batchNotes({ doc_ids: ids, note }));
    batchCommitSucceeded();
    toast(r && r.deduped ? `已有同批任务在跑（${label}）` : `${label}：已排队 ${ids.length} 篇`);
  } catch (e) { toast("排队失败：" + e.message, false); }
}
function initBatchMenu() {
  const btn = $("#p-batchmenu"), pop = $("#p-batchpop");
  if (!btn || !pop) return;
  const items = [
    ["notes-tldr", "精读（TL;DR）", "快，用量少"],
    ["notes-full", "精读（完整精读）", "较慢，用量大"],
    ["tr-full", "翻译（全量）", "含参考文献与附录"],
    ["tr-body", "翻译（仅正文）", "跳过参考文献与附录"],
    ["addcol", "加入分类…", "把所选加入已有/新建分类"],
  ];
  pop.innerHTML = items.map(([k, t, s]) =>
    `<button class="menu-item" data-bk="${k}">${esc(t)}<span class="muted small">${esc(s)}</span></button>`
  ).join("");
  try { menuA11y(pop, btn); } catch (e) { /* ignore */ }
  // `.menu` 是 `position:fixed` 且**没有坐标** → 默认弹在左上角（视觉上等于"没出现"，
  // Playwright 也判 not visible）。打开时按按钮矩形定位，并夹在视口内。
  const _place = () => {
    const r = btn.getBoundingClientRect();
    pop.style.top = `${Math.round(r.bottom + 6)}px`;
    const w = pop.offsetWidth || 220;
    const left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8));
    pop.style.left = `${Math.round(left)}px`;
  };
  btn.onclick = (e) => {
    e.stopPropagation();
    const willOpen = pop.hidden;
    if (willOpen) { pop.hidden = false; _place(); } else { pop.hidden = true; }
  };
  if (!initBatchMenu._docBound) {
    document.addEventListener("click", () => { pop.hidden = true; });
    initBatchMenu._docBound = true;
  }
  pop.addEventListener("click", (e) => {
    const b = e.target.closest("[data-bk]"); if (!b) return;
    e.stopPropagation(); pop.hidden = true;
    const k = b.dataset.bk;
    if (k === "notes-tldr") runBatchNotes("tldr");
    else if (k === "notes-full") runBatchNotes("full");
    else if (k === "tr-full") openBatchTranslate(null, "full");
    else if (k === "tr-body") openBatchTranslate(null, "body");
    else if (k === "addcol") addSelectedToCollection();
  });
}
try { window.__zjOpenBatchMenu = initBatchMenu; } catch (e) { /* 非浏览器环境 */ }
/* v1.36.0（R1）：给阅读器一个确定的调用点（避免它去依赖 papers 模块内部状态） */
try { window.__zjOpenBatchTranslate = (ids) => openBatchTranslate(ids); } catch (e) { /* 非浏览器环境 */ }
const selAllAll = $("#p-selall-all");
if (selAllAll) selAllAll.onclick = async () => {
  const total = Number(state.total || 0);
  if (!total) return;
  const cap = Number(window.__zjBatchCap || 0);
  if (cap && total > cap) {
    toast(`共 ${total} 篇，超过单次批量上限 ${cap} 篇：请先缩小筛选条件`, false);
    return;
  }
  const old = selAllAll.textContent;
  selAllAll.textContent = "选取中…";
  selAllAll.disabled = true;
  try {
    const d = await api.papers(state.q, 1, total, state.domain, state.translated,
                              state.tax, state.collection, state.sort, state.order);
    (d.items || []).forEach((p) => state.sel.add(p.doc_id));
    toast(`已选中 ${state.sel.size} 篇（当前筛选共 ${d.total ?? total} 篇）`);
    render(); updateSelBar();
  } catch (e) {
    toast("全选失败：" + e.message, false);
  } finally {
    selAllAll.textContent = old;
    selAllAll.disabled = false;
  }
};
const selNone = $("#p-selnone");
if (selNone) selNone.onclick = () => batchClearSelection();   // P5：选择清空只有一个真源
$("#p-prev").onclick = () => { if (state.page > 1) { state.page--; load(); } };
$("#p-next").onclick = () => {
  if (state.page * state.per < state.total) { state.page++; load(); }
};


/** v1.33.0（第 32 轮·C）：**文献引用下拉**。
 *
 * 用户 2026-11-14："当前 GB/T 串中英混杂，既不能用于中文引用，也不能用于英文引用"。
 * 现在给出**直接可用**的格式：中文论文（GB/T 7714）/ 英文 IEEE / 英文 ACL / BibTeX / 纯文本；
 * 默认项 `auto` = 中文条目 → GB/T，英文条目 → IEEE。
 */
/* v1.37.0（P1/诉求 4①）：**删掉 `auto` 项**。
   用户问"复制引用（自动：中文 GB/T · 英文 IEEE）存在的意义是什么" —— 它的唯一价值是
   省一次选择，代价是把一个**不确定的格式**塞进一次点击（同一按钮对不同文献复制出不同体系）。
   现在菜单只列确定的 5 种；`auto` 仍保留在 API 默认值里（脚本/外部调用不受影响），
   但界面上改为**按钮直接显示**这条文献将会复制的格式。 */
const CITE_LABELS = [
  ["gbt7714", "中文论文 · GB/T 7714"],
  ["ieee", "英文论文 · IEEE"],
  ["acl", "英文论文 · ACL"],
  ["bibtex", "BibTeX"],
  ["plain", "纯文本（标题 · 作者 · 出处）"],
];
const CITE_SHORT = { auto: "自动引用", gbt7714: "GB/T 7714", ieee: "IEEE", acl: "ACL",
                     bibtex: "BibTeX", plain: "纯文本" };

function openCiteMenu(btn, d) {
  const wrap = btn.closest(".colmenu-wrap");
  const menu = wrap && wrap.querySelector("[data-citemenu]");
  if (!menu) return;
  const c = d.citations || {};
  // 推荐项 = 中文条目 GB/T / 英文条目 IEEE（与 API 的 `auto` 同一规则），
  // 但**显式标出来**，让用户知道"这条文献该用哪种"，而不是靠一个"自动"按钮去猜。
  const rec = d.is_cjk ? "gbt7714" : "ieee";
  menu.innerHTML = CITE_LABELS.map(([k, label]) =>
    `<button class="menu-item" data-cite="${k}" title="${esc(String(c[k] || "（无）").slice(0, 240))}">
       ${esc(label)}${k === rec ? '<span class="muted small">推荐</span>' : ""}</button>`).join("")
    + ((d.missing && d.missing.length)
        ? `<div class="menu-foot small" style="color:#c0392b">⚠ 本条缺：${esc(d.missing.join(" / "))}
             —— 引用里**留空不编造**，补全后可再复制</div>`
        : `<div class="menu-foot muted small">复制后可直接粘进论文/申报书</div>`);
  menu.hidden = false;
  // P5 修复：旧代码 `_close` 里调用 `_unplace()`，但这个变量**从未声明** → 每次关菜单都抛
  // ReferenceError 并被 try 吞掉，等于复制菜单从不跟随滚动/缩放重新定位（"低级错误"清扫项）。
  let _unplace = () => {};
  try { _unplace = placePopover(btn, menu, { gap: 6 }); } catch (e) { /* 定位失败不影响复制 */ }
  // v1.38.0（P1 ①）：**点菜单外 / 按 Esc 关闭**（用户原话"无法通过点击屏幕上的其他位置取消下拉"）。
  // 三个约束：
  //   ① 只在菜单打开期间挂监听、关闭即自摘 —— 不留常驻全局监听（否则每张卡片各挂一个）；
  //   ② 用**冒泡阶段**而不是捕获：触发按钮自己 `stopPropagation()`，捕获阶段会先于它执行、
  //      导致点开就被立刻关掉；
  //   ③ 点菜单内部（含空白处、复制按钮）不关 —— 用户只是想换个格式复制。
  const _close = () => {
    document.removeEventListener("click", _onDocClick);
    document.removeEventListener("keydown", _onKey);
    try { _unplace(); } catch (e) { /* 忽略 */ }
    menu.hidden = true;
  };
  const _onDocClick = (ev) => {
    if (menu.contains(ev.target)) return;          // 菜单内部点击交给菜单自己处理
    _close();
  };
  const _onKey = (ev) => { if (ev.key === "Escape") _close(); };
  document.addEventListener("click", _onDocClick);
  document.addEventListener("keydown", _onKey);
  menu.querySelectorAll("[data-cite]").forEach((b) => {
    b.onclick = async (ev) => {
      ev.stopPropagation();
      const style = b.dataset.cite;
      const text = String((d.citations || {})[style] || "");
      _close();                                    // 走同一个收尾，保证监听被摘掉
      if (!text) { toast("这种格式暂无内容（缺元数据）", false); return; }
      const ok = await copyText(text);
      toast(ok ? `已复制：${CITE_SHORT[style] || style}` : "复制不可用（请手动选中）", !!ok);
    };
  });
}

// ---------------------------------------------------------------- 提交类动作的统一生命周期（v1.51.0 / P5）
// >>> P5_BATCH_LIFECYCLE (v1.51.0 / P5 V51-501：统一 modal/selection/按钮收尾) >>>
/** 在途表：同一个键在途时复用同一个 Promise（**前端幂等**：双击/重入只发一次请求）。
 *
 * 为什么需要：用户实测"批量处理 → 翻译（仅正文）→ 后台已开始，但确认框不消失、勾选不清空"。
 * 其中"连点两次发起两个任务"是同一类低级错误的另一面。后端的 `request_id` 幂等尚未支持
 * （api.js 不在 P5 写域，无法把 request_id 透传进 `/batch/translate`），所以这一层是**前端**
 * 兜底；跨页面/跨设备的真幂等留给后端——见 `.work/v151/P5/result.json` 的 residual。 */
const BATCH_INFLIGHT = new Map();
function batchInflightRun(key, fn) {
  const k = String(key || "");
  if (BATCH_INFLIGHT.has(k)) return BATCH_INFLIGHT.get(k);
  let p;
  try { p = Promise.resolve(fn()); } catch (e) { p = Promise.reject(e); }
  const done = () => { BATCH_INFLIGHT.delete(k); };
  p.then(done, done);
  BATCH_INFLIGHT.set(k, p);
  return p;
}

/** 前端 request_id：用于排查/日志与未来后端幂等透传（当前 api.js 未透传，见上方注释）。 */
function batchRequestId() {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
  } catch (e) { /* 老浏览器无 crypto → 退化 */ }
  return "req-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
}

/** 清勾选 + 刷新选择条 + 重绘卡片（**全文件唯一的 selection 清空真源**）。 */
function batchClearSelection() {
  state.sel.clear();
  updateSelBar();
  try { render(); } catch (e) { /* 列表未渲染（其他视图）不影响选择状态 */ }
}

/** 提交类动作**成功**后的统一收尾（V51-501/502/504）：
 *  ① 先关临时 UI（modal/菜单）② 清勾选 ③ 刷新选择条 + 列表 ④ 立即刷新任务条。
 *  全部**同步**完成 —— 不等 toast、不等网络（用户看到的就是"确认框立刻消失、勾选立刻清空"）。
 *  失败/409 **不调用**本函数：保留 modal/菜单与原因，让用户能改参数重试。 */
function batchCommitSucceeded({ close = null, reload = false } = {}) {
  const n = state.sel.size;
  try { if (typeof close === "function") close(); } catch (e) { /* 关窗异常不阻塞清理 */ }
  batchClearSelection();
  if (reload) { try { load(true); } catch (e) { /* 刷新失败交给任务条/轮询 */ } }
  try { if (typeof window !== "undefined" && window.__taskPollNow) window.__taskPollNow(); }
  catch (e) { /* 任务条未就绪不影响本次提交 */ }
  return n;
}

/** 按钮忙态（防双击）：返回 restore()；成功/失败都必须在 finally 里调用它复位。 */
function batchButtonBusy(btn, label) {
  if (!btn) return () => {};
  const old = { text: btn.textContent, disabled: !!btn.disabled };
  btn.disabled = true;
  if (label) btn.textContent = label;
  return (text) => {
    btn.disabled = old.disabled;
    btn.textContent = text === undefined ? old.text : text;
  };
}
// <<< P5_BATCH_LIFECYCLE <<<

// ---------------------------------------------------------------- 批量翻译（v1.30.0 / P4）
/** 批量翻译对话框：**先估算、再确认**（用户 2026-11-12 锁定的口径）。
 *
 * 三条硬约束（都来自本轮决策与 v1.29.0 的教训）：
 * ① 默认**只翻缺译文的页**；"强制重译"是独立勾选框（整本重翻 + 服务端 `use_cache=False`）；
 * ② 点"开始"之前**必须**先拿到服务端估算（`dry_run`），篇数/页数/估算 token/单次上限全部写出来；
 * ③ 估算不过（409）**原样显示理由并禁用开始**——绝不"先跑一点点再说"。
 */
// >>> P5_BATCH_TRANSLATE (v1.51.0 / P5 V51-502：成功立即关窗+清选择，失败保留原因) >>>
function openBatchTranslate(idsOverride, mode) {
  // v1.36.0（R1）：允许调用方直接给一组 doc_id（阅读器「翻译本文」用），
  // 不传则沿用列表里的勾选（原行为不变）。
  const ids = Array.isArray(idsOverride) && idsOverride.length ? [...idsOverride] : [...state.sel];
  if (!ids.length) { toast("先勾选要翻译的文献（可用列表上方的「全选本页」）", false); return; }
  const reqId = batchRequestId();     // 前端 request_id：api.js 未透传（写域限制），先落 DOM 供排障
  const wrap = document.createElement("div");
  wrap.className = "modal-mask";
  // `id` 给门禁/排障一个**确定**的定位点：页面里 `#imp-zot` 那套也有 `.modal-mask`，
  // 只按类名点会命中隐藏的那个（本轮实测：`wait_for_selector` 解析到 2 个元素）。
  wrap.id = "p-batchtr-modal";
  wrap.dataset.reqId = reqId;
  wrap.innerHTML = `<div class="modal" role="dialog" aria-modal="true" style="max-width:560px">
    <h3 style="margin:2px 0 8px">批量翻译${mode === "body" ? "（仅正文）" : "（全量）"}</h3>
    <div class="muted small" style="margin-bottom:8px">
      已选 <b>${ids.length}</b> 篇。默认<b>只翻缺译文的页</b>（没有译文的页 + 译文落后于版面的页）。
      ${mode === "body"
        ? '<br><b>仅正文</b>：跳过<b>参考文献</b>与<b>附录</b>（与设置页同一判定）。'
        : '<br><b>全量</b>：含参考文献与附录。'}
    </div>
    <label class="small" style="display:flex;gap:8px;align-items:center;margin:6px 0">
      <input type="checkbox" id="bt-force">
      <span>强制重译（整本重翻，且不走模型缓存 —— 花费更高）</span>
    </label>
    <div id="bt-llm" class="small" style="margin:6px 0;padding:7px 9px;border-radius:7px;background:#fff8e6;border:1px solid #f3d48a" hidden></div>
    <div id="bt-out" class="small muted" style="min-height:64px;margin:8px 0">点「估算」先看要花多少。</div>
    <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:6px">
      <button class="ghost" data-x="cancel">取消</button>
      <button class="ghost" data-x="est">估算</button>
      <button class="primary" data-x="go" disabled>开始翻译</button>
    </div>
  </div>`;
  const out = wrap.querySelector("#bt-out");
  const llmBox = wrap.querySelector("#bt-llm");
  const go = wrap.querySelector('[data-x="go"]');
  const est = wrap.querySelector('[data-x="est"]');
  const forceEl = wrap.querySelector("#bt-force");
  let lastPlan = null;
  let llmReady = null;      // v1.52.0：先看能力再允许开始；不因“先估算”误放行
  let estGen = 0;           // v1.52.0（UI 审查 F-08）：估算代次，迟到响应不得覆盖新操作
  let closed = false;
  const onEsc = (e) => { if (e.key === "Escape") { e.preventDefault(); close(); } };
  const close = () => {
    if (closed) return;
    closed = true;
    if (document && typeof document.removeEventListener === "function") {
      document.removeEventListener("keydown", onEsc);
    }
    wrap.remove();
  };
  if (document && typeof document.addEventListener === "function") {
    document.addEventListener("keydown", onEsc);
  }

  /** 按钮回到"可点/不可点"的稳定态：只有估算通过（lastPlan.ok）才允许开始。 */
  const setGoIdle = () => {
    go.textContent = "开始翻译";
    go.disabled = !(lastPlan && lastPlan.ok) || llmReady !== true;
  };
  // v1.52.0：弹窗打开即提示模型能力；无 Key 时保留“估算”（只读），禁止“开始翻译”。
  api.llmStatus().then((st) => {
    if (closed) return;
    const bad = (st.tasks || []).filter((t) => !t.ok && t.task === "translate");
    if (!st.ok && (bad.length || (st.missing_tasks || []).includes("translate"))) {
      llmReady = false;
      llmBox.hidden = false;
      llmBox.innerHTML = `未配置可用模型：<b>全文翻译</b>暂时不可用。`
        + ` <a href="#" id="bt-go-settings" style="text-decoration:underline">去设置配置 Key</a>`
        + `<div class="muted small" style="margin-top:3px">仍可点「估算」查看页数与 token 计划，但不会启动空跑任务。</div>`;
      const a = llmBox.querySelector("#bt-go-settings");
      if (a) a.onclick = (ev) => { ev.preventDefault(); close(); const nav = document.querySelector('#nav [data-view="settings"]'); if (nav) nav.click(); };
    } else {
      llmReady = true; llmBox.hidden = true;
    }
    setGoIdle();
  }).catch(() => { /* 状态查询失败不阻止估算；start 仍由后端 409 兜底 */ });

  const show = (pl, refused) => {
    lastPlan = pl || null;
    const e = (pl && pl.est) || {};
    const t = (pl && pl.totals) || {};
    const hasPlan = !!(pl && (pl.est || pl.totals));
    const head = hasPlan ? `<div>需翻译 <b>${t.docs_with_work || 0}</b>/${t.docs || 0} 篇
      · 计划翻译 <b>${t.pages_planned || 0}</b>/${t.pages_total || 0} 页
      · 估算 <b>${(e.tokens || 0).toLocaleString()}</b> token
      · 单次上限 ${(pl.cap_tokens || 0).toLocaleString()} token</div>` : "";
    const basis = e.basis === "global_sample"
      ? `<div class="muted">（该批里有文献还没有任何译文，字符/块数按全库抽样均值估）</div>` : "";
    out.className = "small";
    if (refused || !pl.ok) {
      const _why = pl.reason || pl.error || "估算未通过";
      const _hint = pl.hint ? `<div class="muted" style="margin-top:3px">${esc(pl.hint)}</div>` : "";
      // v1.52.0：能力闸 409 没有 est/totals；不要渲染一堆 0 覆盖当前估算。
      out.innerHTML = `${head}<div class="txt-bad" style="margin-top:4px">拒绝启动：${esc(_why)}</div>${_hint}${basis}`;
      go.disabled = true;
      return;
    }
    out.innerHTML = `${head}
      <div class="muted">每块提示开销 ${e.block_prompt_tokens || 0} token ·
        输出比 ${e.out_ratio || 0} · 安全系数 ${e.safety || 0}</div>${basis}
      <div class="txt-ok" style="margin-top:4px">估算通过，可以开始。</div>`;
    setGoIdle();
  };

  const doEst = async () => {
    if (est.disabled) return;
    const g = ++estGen;
    est.disabled = true;
    go.disabled = true;
    out.className = "small muted";
    out.textContent = "估算中（只读本地版面与侧车，不调模型）…";
    try {
      const pl = await api.batchTranslate(ids, { mode, force: !!forceEl.checked, dryRun: true });
      if (g !== estGen || closed) return;
      show(pl, false);
    } catch (e) {
      if (g !== estGen || closed) return;
      // 409 = 估算没通过：服务端把完整计划放在响应体里（`e.data`），原样展示
      if (e.status === 409 && e.data) show(e.data, true);
      else {
        out.innerHTML = `<span style="color:#c53030">估算失败：${esc(e.message)}</span>`;
        go.disabled = true;
      }
    } finally {
      if (g === estGen && !closed) { est.disabled = false; setGoIdle(); }
    }
  };
  forceEl.onchange = () => { estGen++; lastPlan = null; setGoIdle(); out.className = "small muted"; out.textContent = "参数已变更，请重新点「估算」。"; };

  const startKey = () => `batchTranslate|${mode || "full"}|${ids.join(",")}|${forceEl.checked ? 1 : 0}`;

  const start = async () => {
    if (closed) return;                       // 已关窗：不再发起
    if (go.disabled) return;                  // 双击/重入：同步拦下（第二下点不动）
    if (est.disabled) return;                 // 估算在途：不得用旧 lastPlan 开始
    if (!lastPlan || !lastPlan.ok) return;
    const restore = batchButtonBusy(go, "提交中…");   // **任何 await 之前**同步上锁
    est.disabled = true;
    out.className = "small muted";
    out.innerHTML = `<span class="spinner"></span> 提交中…（大批量时后端要先算计划，可能需要几十秒；`
      + `右上角任务条出现即表示已开始）`;
    try {
      const r = await batchInflightRun(startKey(),
        () => api.batchTranslate(ids, { mode, force: !!forceEl.checked }));
      if (r && r.ok === false) {              // 200 但拒绝：保留 modal + 原因（不允许静默"跑一点点"）
        lastPlan = r;
        out.className = "small";
        out.innerHTML = `<span style="color:#c53030">启动失败：${esc(r.reason || r.error || "未知原因")}</span>`;
        toast(r.reason || r.error || "启动失败", false);
        return;
      }
      // **成功**：同步关窗 + 清勾选 + 刷新选择条/列表 + 刷新任务条，然后才提示。
      // 这正是用户实测的病灶（旧实现只 toast，state.sel 从不清、确认框不一定消失）。
      batchCommitSucceeded({ close });
      toast(`已开始：${(r.totals || {}).pages_planned || 0} 页 · 估算 `
            + `${((r.est || {}).tokens || 0).toLocaleString()} token（右上角任务条跟进）`);
    } catch (e) {
      const d = (e.status === 409 && e.data) ? e.data : null;
      if (d) {                                 // 409：保留 modal，原样显示拒绝理由
        show(d, true);
        toast("启动失败：" + (d.reason || d.error || "估算未通过"), false);
      } else {                                 // 网络/超时：保留 modal + 原因 + 恢复提示
        out.className = "small";
        out.innerHTML = `<span style="color:#c53030">启动失败：${esc(e.message)}</span>`
          + (e.timeout
            ? `<div class="muted" style="margin-top:4px">后端可能仍在执行：稍后看右上角任务条；`
              + `若任务条没有出现，可再次点「开始翻译」。</div>`
            : `<div class="muted" style="margin-top:4px">可点「估算」重试，或点「取消」稍后再来。</div>`);
        toast("启动失败：" + e.message, false);
      }
    } finally {
      restore();                               // 成功/失败都复位文案与可用性
      if (!closed) setGoIdle();                // 失败/409：按 lastPlan 决定还能不能点
      est.disabled = closed;
    }
  };

  wrap.addEventListener("click", (ev) => {
    if (ev.target === wrap) return close();
    const x = ev.target.closest("[data-x]")?.dataset.x;
    if (x === "cancel") return close();        // 取消：关窗但**不中止**已提交的后端任务
    if (x === "est") return doEst();
    if (x === "go") { start(); return; }
  });
  forceEl.onchange = () => {
    lastPlan = null;
    go.disabled = true;
    out.className = "small muted";
    out.textContent = "勾选变了，请重新点「估算」。";
  };
  document.body.appendChild(wrap);
  doEst();                       // 打开即先算一次（用户不必猜要不要点）
}
// <<< P5_BATCH_TRANSLATE <<<

// ---------------------------------------------------------------- 文献导入
const $imp = (s) => document.querySelector(s);

function b64(file) {
  return new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => res(String(fr.result).split(",")[1] || "");
    fr.onerror = () => rej(new Error("读取文件失败"));
    fr.readAsDataURL(file);
  });
}

const zotPrev = $imp("#imp-zot-preview");
if (zotPrev) zotPrev.onclick = (e) => { e.preventDefault(); zoteroImport(true); };
const zotRun = $imp("#imp-zot-run");
if (zotRun) zotRun.onclick = (e) => { e.preventDefault(); zoteroImport(false); };
// v1.54.0：选择 .json/.bib 后启用「预览去重 / 导入 Zotero 条目」；旧实现按钮永远 disabled，
// 选文件后没有任何接线（用户侧实测：Zotero 导入入口完全不可用）。
const _zotFile = $imp("#imp-zot-file");
if (_zotFile) _zotFile.onchange = () => {
  const has = !!((_zotFile.files || []).length);
  if (zotPrev) zotPrev.disabled = !has;
  if (zotRun) zotRun.disabled = !has;
  const o = $imp("#imp-zot-out");
  if (o && !has) o.textContent = "";
};
const _filtersToggle = document.getElementById("p-filters-toggle");
if (_filtersToggle) {
  _filtersToggle.onclick = (e) => {
    e.stopPropagation();
    const side = document.querySelector("#view-papers .side");
    if (!side) return;
    const open = side.classList.toggle("open");
    _filtersToggle.setAttribute("aria-expanded", open ? "true" : "false");
  };
}

const impBtn = document.getElementById("p-import");
if (impBtn) {
  impBtn.onclick = () => {
    const _m = $imp("#import-mask");
    _m.hidden = false;
    (typeof openModal === "function" ? openModal : (() => null))(_m, { onEscape: () => { impState.abort = true; _m.hidden = true; (typeof closeModal === "function" ? closeModal(_m) : (_m.hidden = true)); resetImportUi(); } });
    resetImportUi();
    if (typeof refreshImportCapability === "function") refreshImportCapability();
  };
}

// ---------------------------------------------------------------- 导入状态机（v1.31.0 / 第 30 轮；r50/B1-03 改）
/** 导入对话框的阶段：`idle → uploading → ready →（点击即关窗）→ 后台 running`。
 *
 * 用户实测（2026-11-13）：选完 25 个 PDF 后"读条动画十分慢"，等不及连点 4 次、
 * 上传完又点 2 次 → **6 个重复入库任务**排了 3 小时。根因有三条：
 *   ① 旧实现在 click 里才做 base64（87 MB 编码 + 116 MB 单请求），点击后长时间没反馈；
 *   ② 按钮没有 disabled/在途锁；
 *   ③ 客户端 30 s 超时 abort，服务端却已经建了任务。
 * v1.31.0：**选完文件立刻开始逐个上传**（真进度条，`XHR.upload.onprogress`），
 * 上传期间「开始导入」灰色不可点；全部就绪后才允许提交，点击瞬间再锁一次。
 * r50/B1-03（2026-12-08）：点「开始导入」→ **同步关窗**（不等任何网络），预检/提交转后台；
 * 失败 toast + 列表内「重新打开导入」（复用已上传的 staging）；重复项默认自动跳过、不再阻塞弹窗。
 * 阶段 `submitting` 随之取消（不再有"对话框停在提交中"的状态）。
 */
const impState = { phase: "idle", files: [], staged: [], failed: [], busy: false, jobId: "",
                   loaded: 0, total: 0, abort: false,
                   // r50/B1-03：「重新打开导入」复用服务端 staging 时置 true（见 importBeginUpload）
                   reuse: false };

function impStatus(html) {
  const el = $imp("#imp-status");
  if (el) el.innerHTML = html;
}

function impBar(pct, text) {
  const p = Math.max(0, Math.min(100, Number(pct) || 0));
  return `<div style="margin-top:6px">
    <div style="height:8px;background:#e6eaf2;border-radius:4px;overflow:hidden">
      <div data-imp-bar style="height:100%;width:${p.toFixed(1)}%;background:#2b6cb0;transition:width .15s"></div>
    </div>
    <div class="muted small" style="margin-top:3px" data-imp-cap>${esc(text)}</div>
  </div>`;
}

/** 「开始导入」按钮的可用性（**这是本轮的核心交互**：不可用时必须是灰的）。 */
function impSetOk(on, label) {
  const b = $imp('[data-x="ok"]');
  if (!b) return;
  b.disabled = !on;
  b.textContent = label || (on ? "开始导入" : "开始导入（等待上传完成）");
  b.setAttribute("aria-disabled", on ? "false" : "true");
}

/** 导入任务完成后给一份**可读的结论**：成功/待补/失败（点名 + 原因）。
 *  旧实现要么不报（提交即关窗），要么把 25 篇都算成功（坏 PDF 会被算进"待补元数据"）。 */
async function watchImportJob(jid, total, failedAtUpload = []) {
  const t0 = Date.now();
  for (;;) {
    await new Promise((r) => setTimeout(r, 2000));
    let j = null;
    try { j = await api.job(jid); } catch (e) { j = null; }
    if (!j) continue;
    if (!["done", "error", "cancelled", "interrupted", "timeout"].includes(j.status)) {
      if (Date.now() - t0 > 30 * 60 * 1000) return;      // 兜底，不无限盯
      continue;
    }
    const res = j.result || {};
    // 上传阶段就被拒的（预检 422）也要出现在报告里
    const failed = [...(failedAtUpload || []).map((x) => ({
      name: x.name, reason: x.error || "PDF 无法解析（已跳过）" })), ...(res.failed_items || [])];
    const okN = res.ok || 0;
    const partN = res.partial || 0;
    let line = `导入结束：成功 ${okN}`;
    if (partN) line += ` · 待补元数据 ${partN}`;
    if (failed.length) line += ` · <span style="color:#c53030">失败 ${failed.length}</span>`;
    // r48 P2-A：两阶段导入 —— 阶段一只做"可用"（落盘/元数据/索引/分类），
    // 精读笔记与整篇翻译由后台"导入增强"任务补，这里明说一句，免得用户以为笔记丢了。
    const enhanceN = Number(res.enhance_queued || 0);
    if (enhanceN) {
      line += ` · <span style="color:#a15c00">增强任务已排队（${enhanceN} 篇的笔记/整篇翻译在后台生成）</span>`;
    }
    if (j.status === "cancelled") line = `<span style="color:#a15c00">导入已撤销</span>（成功 ${okN} 篇）`;
    // v1.32.0：服务端的拒绝理由本身以"<文件名>："开头（`{name}：{reason}`），
    // 直接拼会出现"a.pdf —— a.pdf: PDF 无法解析"的重复（视觉验收指出）。这里去掉重复前缀。
    const _cleanReason = (nm, reason) => {
      let r = String(reason || "");
      const n = String(nm || "");
      if (n && r.startsWith(n + "：")) r = r.slice(n.length + 1);
      else if (n && r.startsWith(n + ":")) r = r.slice(n.length + 1);
      return r.slice(0, 100);
    };
    const detail = failed.slice(0, 6).map((x) =>
      `<li>${esc(x.name || x.doc_id || "?")} —— ${esc(_cleanReason(x.name, x.reason))}</li>`).join("");
    const box = document.createElement("div");
    box.id = "p-import-report";
    box.className = "muted small";
    box.style.cssText = "margin:6px 0 10px;padding:8px 10px;border:1px solid #e6eaf2;"
      + "border-radius:8px;background:#f8fafc";
    box.innerHTML = `<b>${line}</b>`
      + (detail ? `<ul style="margin:6px 0 0 18px">${detail}</ul>` : "")
      + `<a href="#" style="margin-left:8px;text-decoration:underline" id="pur-report-x">知道了</a>`;
    const old = document.getElementById("p-import-report");
    if (old) old.remove();
    const list = document.getElementById("p-list");
    if (list && list.parentNode) list.parentNode.insertBefore(box, list);
    const x = box.querySelector("#pur-report-x");
    if (x) x.onclick = (ev) => { ev.preventDefault(); box.remove(); };
    toast(`导入结束：成功 ${okN}` + (failed.length ? `，失败 ${failed.length}` : "")
      + (enhanceN ? `，${enhanceN} 篇的增强任务已排队` : ""));
    if (typeof load === "function") load();
    return;
  }
}

let _impCap = null;   // {ok, missing:[...]}: 仅针对**当前选项所需任务**的导入能力快照
let _impCapGen = 0;
function _impMetaOnly() { const el = $imp("#imp-meta-only"); return !!(el && el.checked); }
function _impSetAiDisabled(dis) {
  for (const sel of ["#imp-note", "#imp-translate", "#imp-propose"]) {
    const el = $imp(sel); if (el) el.disabled = !!dis;
  }
  const mask = $imp("#import-mask");
  if (mask) mask.classList.toggle("meta-only", !!dis);
  const flow = $imp("#imp-flow");
  if (flow) flow.textContent = dis
    ? "仅元数据：上传 → 识别(标题/arXiv) → 元数据 → 建索引（不生成笔记/翻译/综述提案，不调用模型）。"
    : "流程：上传 → 识别(标题/arXiv) → 元数据 → 建索引 → 精读/翻译。可失败重试。";
}
/** v1.52.0（UI 审查 F-03）：只检查当前导入选项真正需要的任务；不能拿全局 ok 误拦
 *  （例如仅 ask 缺 Key 时，默认 tldr 导入其实只要 notes_gen 可用）。 */
function _impRequiredTasks() {
  if (_impMetaOnly()) return [];
  const out = [];
  const note = ($imp("#imp-note") && $imp("#imp-note").value) || "none";
  if (note === "tldr" || note === "full") out.push("notes_gen");
  if ($imp("#imp-translate") && $imp("#imp-translate").checked) out.push("translate");
  if ($imp("#imp-propose") && $imp("#imp-propose").checked) out.push("survey_compile");
  return out;
}
function _impCapMissing() {
  if (!_impCap || !_impCap.ok) return _impCap && _impCap.missing ? _impCap.missing : [];
  return [];
}
async function refreshImportCapability() {
  const bar = $imp("#imp-llm-banner");
  if (!bar) return;
  const gen = ++_impCapGen;
  const req = _impRequiredTasks();
  if (!req.length) {
    _impCap = { ok: true, missing: [] };
    if (_impMetaOnly()) {
      bar.hidden = false;
      bar.style.background = "#eef6ff"; bar.style.borderColor = "#b9d5f5";
      bar.innerHTML = "仅元数据模式：不会调用模型；精读笔记/整篇翻译/综述提案不会执行。";
    } else {
      bar.hidden = true;
    }
    return;
  }
  try {
    const st = await api.llmStatus();
    if (gen !== _impCapGen) return;           // 过期响应不覆盖当前选项
    const byTask = new Map((st.tasks || []).map((t) => [t.task, t]));
    const bad = req.map((k) => byTask.get(k) || { task: k, ok: false, label: k }).filter((t) => !t.ok);
    _impCap = { ok: !bad.length, missing: bad };
    if (!bad.length) { bar.hidden = true; return; }
    bar.hidden = false;
    bar.style.background = "#fff8e6"; bar.style.borderColor = "#f3d48a";
    bar.innerHTML = `未配置可用模型：<b>${esc(bad.map((t) => t.label || t.task).join(" / "))}</b>暂不可用。`
      + ` <a href="#" id="imp-go-settings" style="text-decoration:underline">去设置配置 Key</a>，或勾选「仅导入元数据」。`;
    const go = bar.querySelector("#imp-go-settings");
    if (go) go.onclick = (ev) => {
      ev.preventDefault();
      const m = $imp("#import-mask"); if (m) { m.hidden = true; if (typeof closeModal === "function") closeModal(m); resetImportUi(); }
      const nav = document.querySelector('#nav [data-view="settings"]'); if (nav) nav.click();
    };
  } catch (e) {
    if (gen === _impCapGen) { _impCap = null; bar.hidden = true; }
  }
}
document.addEventListener("change", (e) => {
  const t = e.target;
  if (t && t.id === "imp-meta-only") { _impSetAiDisabled(t.checked); refreshImportCapability(); }
  if (t && ["imp-note", "imp-translate", "imp-propose"].includes(t.id)) refreshImportCapability();
});

function resetImportUi() {
  impState.phase = "idle"; impState.files = []; impState.staged = []; impState.failed = [];
  impState.busy = false; impState.jobId = ""; impState.loaded = 0; impState.total = 0;
  impState.abort = false; impState.reuse = false;
  _impCap = null; _impCapGen++;              // v1.52.0：跨会话不残留旧能力状态
  impStatus("");
  impSetOk(false, "开始导入");
  const f = $imp("#imp-files");
  if (f) f.value = "";
  const mo = $imp("#imp-meta-only"); if (mo) mo.checked = false;
  _impSetAiDisabled(false);
  const bar = $imp("#imp-llm-banner"); if (bar) bar.hidden = true;
}

/** 选完文件/填完 arXiv 号之后：**立刻**开始上传（不再等点击）。 */
async function importBeginUpload() {
  const files = [...($imp("#imp-files").files || [])];
  const arxiv = ($imp("#imp-arxiv").value || "").split(/[\s,]+/).map((v) => v.trim()).filter(Boolean);
  // r50/B1-03：「重新打开导入」复用服务端 staging 时（impState.reuse），用户只改 arXiv 号/门类
  // 不能把已上传的 staged 清掉 —— 否则复用入口一敲键盘就丢文件、被迫整批重传。
  // 用户**重新选了文件**则一切照旧（清空并重传）。
  const keepStaged = !files.length && impState.reuse && impState.staged.length > 0;
  impState.files = files;
  if (!keepStaged) {
    impState.staged = [];
    impState.failed = [];
  }
  impState.abort = false;
  if (!files.length) {
    if (arxiv.length || keepStaged) {
      impState.phase = "ready";
      impSetOk(true);
      const _keep = keepStaged && impState.staged.length
        ? `（另有 ${impState.staged.length} 个已上传文件一并提交）` : "";
      impStatus(`<span class="muted">将导入 ${arxiv.length} 个 arXiv 号${_keep}（无需上传文件）。</span>`);
    } else {
      impState.phase = "idle";
      impSetOk(false, "开始导入");
      impStatus("");
    }
    return;
  }
  if (impState.busy) return;                       // 二道锁：正在上传就不重复开跑
  impState.busy = true;
  impState.phase = "uploading";
  impSetOk(false);
  impState.total = files.reduce((n, f) => n + (f.size || 0), 0);
  impState.loaded = 0;
  const doneBytes = [];
  for (let i = 0; i < files.length; i++) {
    if (impState.abort) break;
    const f = files[i];
    const baseDone = doneBytes.reduce((a, b) => a + b, 0);
    impStatus(impBar(impState.total ? (baseDone / impState.total) * 100 : 0,
      `上传 ${i + 1}/${files.length} · ${f.name} · ${(baseDone / 1048576).toFixed(1)}/${(impState.total / 1048576).toFixed(1)} MB`));
    try {
      const r = await api.uploadPdf(f, (loaded) => {
        const cur = baseDone + Math.min(loaded, f.size || loaded);
        const pct = impState.total ? (cur / impState.total) * 100 : 0;
        const bar = document.querySelector("[data-imp-bar]");
        if (bar) bar.style.width = `${pct.toFixed(1)}%`;
        // v1.31.0 视觉复核建议：**数字要和进度条同步**（首版进度条 10% 而文字还是 0.0 MB，
        // 专员指出这会让用户怀疑"到底传没传"）。这里每次 progress 事件都刷新那一行数字。
        const cap = document.querySelector("[data-imp-cap]");
        if (cap) {
          cap.textContent = `上传 ${i + 1}/${files.length} · ${f.name} · `
            + `${(cur / 1048576).toFixed(1)}/${(impState.total / 1048576).toFixed(1)} MB`;
        }
      });
      impState.staged.push(r.name);
      doneBytes.push(f.size || 0);
    } catch (e) {
      impState.failed.push({ name: f.name, error: e.message || String(e) });
    }
  }
  impState.busy = false;
  if (impState.abort) {
    impState.phase = "idle";
    impSetOk(false, "开始导入");
    impStatus(`<span class="muted">已取消本次上传。</span>`);
    return;
  }
  // v1.32.0：**坏件不再阻塞整批**（用户口径：坏 PDF 就别入库、最后汇报里说一声就行）。
  // 有成功上传的文件就允许提交；失败项记下来，任务结束后一并列进报告。
  if (!impState.staged.length && impState.failed.length) {
    impState.phase = "failed";
    impSetOk(false);
    impStatus(`<span style="color:#c53030">全部 ${impState.failed.length} 个文件都无法导入：</span>`
      + `<span class="muted small">${esc(impState.failed.map((x) => x.name).slice(0, 3).join("、"))}</span>`
      + `<div class="small" style="margin-top:4px">${esc(String(impState.failed[0].error || "").slice(0, 120))}</div>`);
    return;
  }
  impState.phase = "ready";
  impSetOk(true);
  const mb = (impState.total / 1048576).toFixed(1);
  const _bad = impState.failed.length
    ? ` · <span style="color:#c53030">${impState.failed.length} 个无法导入（会写进结束报告）</span>` : "";
  impStatus(impBar(100, `已就绪：${impState.staged.length} 个文件（${mb} MB）`
    + `${arxiv.length ? ` + ${arxiv.length} 个 arXiv 号` : ""} —— 点「开始导入」入库`)
    + `<div class="small muted" style="margin-top:2px">${_bad}</div>`);
}

/** v1.27.0（S4）：**重复入库弹窗**——"该文献已在库中"，三选一。
 *  返回 "skip"（跳过这些）/ "overwrite"（仍然覆盖更新）/ null（取消）。 */
let _dupModal = null;        // v1.32.0：单例（两个处理器并存时曾同时弹出两个，点"跳过"只关掉一个）

function askDuplicate(items) {
  return new Promise((resolve) => {
    // 若已有弹窗（上一批/上一次点击留下的），先移除，保证页面上**只有一个**
    if (_dupModal && _dupModal.isConnected) { try { _dupModal.remove(); } catch (e) {} }
    const wrap = document.createElement("div");
    _dupModal = wrap;
    wrap.className = "modal-mask";
    const rows = items.slice(0, 8).map((d) => {
      const info = d.info || {};
      return `<div class="row small" style="display:flex;gap:8px;align-items:baseline">
        <code>${esc(d.arxiv || d.key)}</code>
        <span>${esc((info.title || "").slice(0, 70) || "(无标题)")}</span>
        <span class="muted">${esc(info.domain || "")}${info.added ? " · 导入于 " + esc(info.added) : ""}</span>
      </div>`;
    }).join("");
    wrap.innerHTML = `<div class="modal" role="dialog" aria-modal="true">
      <h3 style="margin:2px 0 8px">该文献已在库中</h3>
      <div class="muted small" style="margin-bottom:8px">
        共 <b>${items.length}</b> 条已存在。跳过不会改动库内任何内容；覆盖更新会重跑索引并重生成笔记。
      </div>
      ${rows}
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
        <button class="ghost" data-x="cancel">取消</button>
        <button class="ghost" data-x="overwrite">仍然覆盖更新</button>
        <button class="primary" data-x="skip">跳过这些</button>
      </div>
    </div>`;
    const done = (v) => { wrap.remove(); if (_dupModal === wrap) _dupModal = null; resolve(v); };
    wrap.addEventListener("click", (e) => {
      if (e.target === wrap) return done(null);
      const x = e.target.closest("[data-x]")?.dataset.x;
      if (x === "cancel") done(null);
      if (x === "skip") done("skip");
      if (x === "overwrite") done("overwrite");
    });
    document.body.appendChild(wrap);
  });
}

/** v1.26.0（S6）：**从 Zotero 导入**（CSL-JSON / BibTeX 文件）。
 *  只导元数据（文件导出拿不到 Zotero 的本地 PDF 路径），导入后条目带"待补 PDF"标记；
 *  去重三档在服务端做（DOI → arXiv → 标题），`预览去重` 走 dry_run 不落盘；`回滚本次` 只删本次导入且仍无 PDF 的条目。 */
async function zoteroImport(dryRun) {
  const fileEl = $imp("#imp-zot-file");
  const out = $imp("#imp-zot-out");
  const undo = $imp("#imp-zot-undo");
  const file = (fileEl && fileEl.files || [])[0];
  if (!file) { out.textContent = "先选一个 .json / .bib 文件（Zotero → 导出 → CSL JSON 或 BibTeX）"; return; }
  out.textContent = dryRun ? "预览中…" : "导入中…";
  try {
    const text = await file.text();
    const fmt = /^\s*\[/.test(text) ? "csljson" : (/@\w+\s*\{/.test(text) ? "bibtex" : "csljson");
    const domEl = $imp("#imp-domain");
    const domain = (domEl && domEl.value) || "auto";
    const r = await api.importZotero({ text, format: fmt, dry_run: !!dryRun, domain });
    if (r && r.ok === false) { out.textContent = r.error || "导入失败"; return; }
    if (dryRun) {
      out.innerHTML = `可导入 <b>${r.imported}</b> 条 · 去重跳过 <b>${r.skipped_n}</b> 条`
        + (r.skipped_n ? `（例：${esc((r.skipped[0] || {}).title || "")}）` : "");
      return;
    }
    out.innerHTML = `已导入 <b>${r.imported}</b> 条 · 跳过 <b>${r.skipped_n}</b> 条`
      + ((r.warnings || []).length ? ` · 索引警告 <b>${r.warnings.length}</b> 条` : "");
    if (undo) {
      undo.hidden = !(r.doc_ids || []).length;
      undo.onclick = async () => {
        undo.disabled = true;
        try {
          const rb = await api.importZoteroRollback({ doc_ids: r.doc_ids });
          out.innerHTML = `已回滚 <b>${(rb.removed || []).length}</b> 条`;
          undo.hidden = true; load(true);   // 绕过 4s 导航缓存：导入/回滚后列表必须立即反映
        } catch (e) { out.textContent = "回滚失败：" + e.message; }
        undo.disabled = false;
      };
    }
    load(true);     // 导入后必须绕过 4s navCache，否则页面会继续显示导入前的空列表
  } catch (e) { out.textContent = "失败：" + e.message; }
}

// v1.31.0（第 30 轮）：**选择即上传**。旧实现要等点「开始导入」才编码/上传，
// 用户看到的是"点了没反应"，于是连点 6 次 → 6 个重复任务（实测）。
document.addEventListener("change", (e) => {
  const t = e.target;
  if (!t) return;
  if (t.id === "imp-files" || t.id === "imp-arxiv") {
    const mask = $imp("#import-mask");
    if (mask && !mask.hidden) importBeginUpload();
  }
});
document.addEventListener("input", (e) => {
  const t = e.target;
  if (t && t.id === "imp-arxiv") {
    const mask = $imp("#import-mask");
    if (mask && !mask.hidden) importBeginUpload();
  }
});

// ---------------------------------------------------------------- 导入提交（r50/B1-03）
// >>> IMPORT_SUBMIT_BLOCK (r50/B1-03：点击即关窗 + 异步提交/失败恢复) >>>
/** 提交在途锁。**不能**只用 `impState.busy`：关窗时 `resetImportUi()` 会把它清成 false，
 *  同一元素的第二次 click 会绕进去。服务端 `import_key` 仍是最终幂等兜底。 */
let _impSubmitting = false;
/** 提交代次：每次点「开始导入」+1；迟到的后台回调据此判断自己是否已被新一次提交取代。 */
let _impSubmitGen = 0;
/** 最近一次提交的可恢复快照（失败后「重新打开导入」用它复用服务端 staging 里的已上传文件）。 */
let _impLastSubmit = null;

/** r50/B1-03：重复项是否走**阻塞式三选一**（旧 `askDuplicate`）。
 *  默认**关**：重复项自动跳过 + toast 告知，不再用一个新模态挡住用户。
 *  需要"覆盖更新"时可在控制台打开：`localStorage.setItem("zjnote.import.askDuplicate","1")`。 */
function impAskDuplicateEnabled() {
  try { return localStorage.getItem("zjnote.import.askDuplicate") === "1"; } catch (e) { return false; }
}

/** 提交快照：关窗会 `resetImportUi()` 清掉 DOM/状态，**必须**在关窗前同步抓下来。 */
function _impSnapshot() {
  // 不依赖 _impMetaOnly（node 生命周期 harness 只抽取本函数块）；语义与 _impMetaOnly 一致。
  const _metaEl = $imp("#imp-meta-only");
  const _meta = !!(_metaEl && _metaEl.checked);
  return {
    staged: [...(impState.staged || [])],
    arxiv: ($imp("#imp-arxiv").value || "").split(/[\s,]+/).map((v) => v.trim()).filter(Boolean),
    failedAtUpload: [...(impState.failed || [])],
    domain: $imp("#imp-domain").value,
    note: _meta ? "none" : $imp("#imp-note").value,
    translate: _meta ? false : $imp("#imp-translate").checked,
    propose: _meta ? false : !!($imp("#imp-propose") && $imp("#imp-propose").checked),
    metaOnly: _meta,
  };
}

document.addEventListener("click", async (e) => {
  const mask = $imp("#import-mask");
  if (!mask || mask.hidden) return;
  const x = e.target.closest("[data-x]")?.dataset.x;
  if (e.target === mask || x === "cancel") {
    impState.abort = true;                 // 上传途中关窗：停止后续上传
    mask.hidden = true;
    if (typeof closeModal === "function") closeModal(mask); // node 静态夹具无 import 时降级
    resetImportUi();
    return;
  }
  if (x !== "ok") return;
  // ① 在途锁：**连点只认一次**（`impState.busy` 会被关窗 reset 清掉，所以另用一把跨 reset 的锁）
  if (_impSubmitting) return;
  if (impState.busy) return;
  if (impState.phase !== "ready") {
    impStatus(`<span class="muted">还在上传（${impState.staged.length}/${impState.files.length}），请稍候…</span>`);
    return;
  }
  // ② 同步快照（关窗会清 DOM/状态，必须先把要提交的东西抓下来）
  const payload = _impSnapshot();
  if (!payload.staged.length && !payload.arxiv.length) {
    impStatus("请选择 PDF 或填 arXiv 号");
    return;
  }
  // v1.52.0：能力已知不可用且不是仅元数据 ⇒ 不关窗、不提交，直接把原因留在弹窗里。
  // 不依赖块外 helper（node 生命周期 harness 只抽取本块）；无能力快照时按放行处理。
  const _capNow = (typeof _impCap !== "undefined") ? _impCap : null;
  const _capBad = (_capNow && !_capNow.ok && _capNow.missing) ? _capNow.missing : [];
  if (!payload.metaOnly && _capNow && _capNow.ok === false && _capBad.length) {
    impStatus(`<span class="txt-bad">未配置可用模型（${esc(_capBad.slice(0, 3).map((t) => t.label || t.task).join(" / ") || "AI 任务")}）。`
      + `请先在设置页配置可用 API Key，或勾选「仅导入元数据」。</span>`);
    return;
  }
  // ③ **点击即关窗**：`mask.hidden` / `resetImportUi` / toast 全部同步执行，
  //    这一段里没有任何网络等待 —— 预检/提交一律在关窗之后。
  //    硬约束见 `tests/test_round50_import_ux.py`（静态断言 mask.hidden 先于任何 await）。
  _impSubmitting = true;
  const gen = ++_impSubmitGen;
  _impLastSubmit = payload;
  mask.hidden = true;
  if (typeof closeModal === "function") closeModal(mask);
  resetImportUi();
  toast("已提交，导入在后台进行（右上角任务条可查看/撤销）");
  // ④ 关窗之后才异步：预检（重复项自动跳过）→ 提交；失败不静默（toast + 列表内重开入口）
  try {
    await impSubmitInBackground(payload, gen);
  } finally {
    if (gen === _impSubmitGen) _impSubmitting = false;
  }
});

/** r50/B1-03：后台"预检 → 提交"（关窗之后才跑）。
 *  重复项**默认自动跳过**（toast「N 条已在库，已自动跳过」），不再弹阻塞 modal；
 *  只有非重复项被提交 —— 与旧实现的"跳过语义"一致。
 *  提交失败：toast 明确原因 + 文献池顶部出现「重新打开导入」入口（复用 staging，无需重传）。 */
async function impSubmitInBackground(payload, gen) {
  const stripHash = (n) => String(n).replace(/-[0-9a-f]{8}\.pdf$/i, ".pdf");
  const alive = () => gen === _impSubmitGen;
  // ① 重复预检（只读；失败不阻塞导入）
  let skipSet = new Set();
  try {
    const chk = await api.importCheck({
      arxiv: payload.arxiv, files: payload.staged.map(stripHash) });
    if (!alive()) return;
    const dups = (chk.items || []).filter((v) => v.duplicate);
    if (dups.length) {
      if (impAskDuplicateEnabled()) {
        // 可选（默认关）：本地设置打开的旧三选一弹窗
        const ans = await askDuplicate(dups);
        if (!alive()) return;
        if (ans === null) { toast("已取消本次导入（未提交任何条目）", false); return; }
        if (ans === "skip") dups.forEach((d) => skipSet.add(String(d.key)));
      } else {
        dups.forEach((d) => skipSet.add(String(d.key)));
        toast(`${dups.length} 条已在库，已自动跳过`);
      }
    }
  } catch (err) { /* 预检失败不阻塞导入 */ }
  if (!alive()) return;
  // ② 只提交**没被跳过**的条目（v1.32.0：文件名也要扣掉被跳过的那几篇）
  const stagedTodo = payload.staged.filter((n) => !skipSet.has(stripHash(n)));
  const arxivTodo = payload.arxiv.filter((v) => !skipSet.has(v));
  // 全部被跳过时**不许提交**（会发出空 payload → 400）
  if (!stagedTodo.length && !arxivTodo.length) {
    toast(`已跳过 ${skipSet.size} 篇（均已在库中，未提交新的导入）`);
    return;
  }
  // ③ 提交（服务端 `import_key` 幂等；前端在途锁 + 关窗保证连点不重复请求）
  try {
    const r = await api.importStart({
      staged: stagedTodo,
      arxiv: arxivTodo,
      domain: payload.domain,
      note: payload.note,
      translate: payload.translate,
      // v1.32.0：**默认不跑综述提案**（旧实现无条件跑，用户"不知不觉烧 API"）
      propose: payload.propose,
    });
    if (!alive()) return;
    impState.jobId = r.job_id;
    impState.phase = "running";
    const _n = r.count || stagedTodo.length + arxivTodo.length;
    const dedup = r.deduped ? "（同一批已在导入，已复用该任务，不会重复入库）" : "";
    toast(`已开始入库：${_n} 篇${dedup}`
      + (r.two_phase ? " · 两阶段：先可读，笔记/整篇翻译后台生成" : ""));
    _impLastSubmit = null;                         // 提交成功：恢复快照作废
    // ④ 任务条立即出现（排队/进行）；结束报告（成功/待补/失败 N 篇 + "增强任务已排队"）由 watchImportJob 落列表顶部
    try { if (window.__taskPollNow) window.__taskPollNow(); } catch (e) { /* ignore */ }
    watchImportJob(r.job_id, _n, payload.failedAtUpload || []);
    if (typeof load === "function") setTimeout(() => load(), 1500);
  } catch (err) {
    if (!alive()) return;
    impSubmitFailed(err, payload);
  }
}

/** r50/B1-03：提交失败必须**可见可恢复**。
 *  旧实现把失败写进对话框里的 `#imp-status`，可这时窗口已经关了 → 用户看到的就是"静默失败"。 */
function impSubmitFailed(err, payload) {
  const reason = String((err && (err.message || err)) || "未知错误").slice(0, 160);
  const hint = (err && err.hint) ? `（${String(err.hint).slice(0, 80)}）` : "";
  const head = (err && err.status) ? `HTTP ${err.status} · ` : "";
  toast(`导入提交失败：${reason}`, false);
  const box = document.createElement("div");
  box.id = "p-import-report";
  box.className = "muted small";
  box.style.cssText = "margin:6px 0 10px;padding:8px 10px;border:1px solid #f0b4b4;"
    + "border-radius:8px;background:#fff5f5";
  const n = (payload.staged || []).length + (payload.arxiv || []).length;
  box.innerHTML = `<b class="txt-bad">导入提交失败</b> · ${esc(head + reason + hint)}`
    + `<div style="margin-top:4px">这 ${n} 条还没进库：文件已上传到暂存区，重开对话框可直接重试`
    + `（无需重传）；若暂存已过期会提示重选。</div>`
    + `<a href="#" id="pur-import-reopen" style="text-decoration:underline">重新打开导入</a>`
    + `<a href="#" id="pur-report-x" style="margin-left:10px;text-decoration:underline">知道了</a>`;
  const old = document.getElementById("p-import-report");
  if (old) old.remove();
  const list = document.getElementById("p-list");
  if (list && list.parentNode) list.parentNode.insertBefore(box, list);
  const re = box.querySelector("#pur-import-reopen");
  if (re) re.onclick = (ev) => { ev.preventDefault(); box.remove(); reopenImportWithStaged(); };
  const x = box.querySelector("#pur-report-x");
  if (x) x.onclick = (ev) => { ev.preventDefault(); box.remove(); };
}

/** r50/B1-03：提交失败后的「重新打开导入」。
 *  服务端 staging 里已上传的文件**直接复用**（impState.staged = 上次快照，不再重传）；
 *  快照为空（页面刷新/暂存过期）则明确提示重选，不静默。 */
function reopenImportWithStaged() {
  const mask = $imp("#import-mask");
  if (!mask) return;
  const snap = _impLastSubmit;
  mask.hidden = false;
  (typeof openModal === "function" ? openModal : (() => null))(mask, { onEscape: () => { mask.hidden = true; closeModal(mask); resetImportUi(); } });
  resetImportUi();
  if (!snap) {
    impStatus('<span class="muted">上次的文件已不在暂存区，请重新选择 PDF。</span>');
    return;
  }
  const ax = $imp("#imp-arxiv"); if (ax) ax.value = (snap.arxiv || []).join(" ");
  const dm = $imp("#imp-domain"); if (dm && snap.domain) dm.value = snap.domain;
  const nt = $imp("#imp-note"); if (nt && snap.note) nt.value = snap.note;
  const tr = $imp("#imp-translate"); if (tr) tr.checked = !!snap.translate;
  const pr = $imp("#imp-propose"); if (pr) pr.checked = !!snap.propose;
  const mo = $imp("#imp-meta-only"); if (mo) {
    mo.checked = !!snap.metaOnly;
    if (typeof _impSetAiDisabled === "function") _impSetAiDisabled(!!snap.metaOnly);
  }
  if (typeof refreshImportCapability === "function") refreshImportCapability();
  const stagedN = (snap.staged || []).length;
  const axN = (snap.arxiv || []).length;
  const bad = (snap.failedAtUpload || []).length;
  if (!stagedN && !axN) {
    impStatus('<span class="muted">暂存文件已不可复用，请重新选择 PDF。</span>');
    return;
  }
  // 复用服务端 staging：别让 `#imp-arxiv` 的 input 事件把 staged 清掉（见 importBeginUpload）
  impState.reuse = true;
  impState.staged = [...(snap.staged || [])];
  impState.failed = [...(snap.failedAtUpload || [])];
  impState.phase = "ready";
  impSetOk(true);
  impStatus(impBar(100, `已恢复上次选择：${stagedN} 个文件 + ${axN} 个 arXiv 号 —— 直接点「开始导入」重试`
    + `（文件仍在暂存区，无需重传）`)
    + (bad ? `<div class="small muted" style="margin-top:2px">${bad} 个上传失败的文件已记入结束报告</div>` : ""));
}
// <<< IMPORT_SUBMIT_BLOCK <<<

// v1.54.0：小库引导条按钮（demo 3 篇时给出"下一步"；不改变任何列表/选择语义）。
try {
  const _gr = document.getElementById("p-guide-read");
  if (_gr) _gr.onclick = () => {
    const b = document.querySelector('#p-list .card [data-act="read"]');
    if (b) b.click();
  };
  const _gs = document.getElementById("p-guide-survey");
  if (_gs) _gs.onclick = () => { const n = document.querySelector('#nav [data-view="survey"]'); if (n) n.click(); };
  const _ga = document.getElementById("p-guide-ask");
  if (_ga) _ga.onclick = () => { const n = document.querySelector('#nav [data-view="ask"]'); if (n) n.click(); };
} catch (e) { /* 非浏览器环境 */ }
