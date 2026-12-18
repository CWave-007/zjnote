// 阅读器 v2 · 控制器（视图装配 / 工具栏 / 逐批翻译 / 键盘 / 诊断）
import { api } from "../api.js";
import { esc, toast } from "../util.js";
import {
  st, LANGS, savePrefs, loadPrefs, loadLayout, bands, currentBand, clampCol,
  visibleBlocks, pageTranslation, mergeBlocks, qualityOf, hitTest,
} from "./model.js";
import * as PV from "./pdfview.js";
import * as Rail from "./rail.js";
import * as Sync from "./sync.js";
import * as Actions from "./actions.js";
import * as Glossary from "./glossary.js";

const $ = (s) => document.querySelector(s);
const ctx = { sentMap: new Map(), cards: [], scrollToCard: () => {}, scrollPdfToSentence: () => {} };
let gen = 0;                 // 渲染代数：丢弃过期异步结果
let translating = new Set();
let pdfDoc = null;
let pdfPromise = null;

const MODE_LABEL = { compare: "对照（左原文 / 右译文）", flow: "通读（只看译文）" };
const LAYOUT_LABEL = { auto: "自动判定", one: "单栏整页", two: "双栏按栏" };

// ---------------------------------------------------------------- 视图入口
export async function show(params = {}) {
  if (!st.docList.length) await fillDocSelect();
  // 深链参数：mode=compare|overlay|flow，layout=auto|one|two（也便于截图验收/分享）
  if (params.mode && MODE_LABEL[params.mode]) st.mode = params.mode;
  else if (params.mode === "overlay") st.mode = "compare";      // 旧链接回落（形态已删除）
  if (params.layout && LAYOUT_LABEL[params.layout]) st.layoutMode = params.layout;
  const docId = params.docId || params.doc || "";
  if (docId) {
    const pref = loadPrefsFor(docId);
    // v1.53.4（P1-16）：深链显式 `page=1` 不得再被“上次阅读页”覆盖；只有未给 page 参数才续读。
    const _hasPage = params.page !== undefined && params.page !== null && String(params.page) !== "";
    const page = _hasPage ? (Number(params.page) || 1) : (pref?.page || 1);
    return open(docId, page, params.target, _hasPage);
  }
  if (st.docId) return;
  try {
    const last = localStorage.getItem("zjnote.reader.last");
    if (last) { const p = loadPrefsFor(last); return open(last, p?.page || 1); }
  } catch (e) { /* ignore */ }
  $("#r-rail").innerHTML = `<div class="empty-rail">从上方选择一篇文献开始阅读；<br>或在「文献池」点某篇的<b>阅读</b>按钮。</div>`;
}

function loadPrefsFor(docId) {
  try {
    const raw = localStorage.getItem(`zjnote.reader.${docId}`);
    return raw ? JSON.parse(raw) : null;
  } catch (e) { return null; }
}

async function fillDocSelect() {
  const sel = $("#r-doc");
  sel.innerHTML = `<option>载入文献…</option>`;
  try {
    const d = await api.papers("", 1, 300);
    st.docList = d.items || [];
  } catch (e) { st.docList = []; }
  sel.innerHTML = st.docList.map((p) =>
    `<option value="${esc(p.doc_id)}">${esc((p.title || p.doc_id).slice(0, 90))}</option>`).join("");
}

export async function open(docId, page = 1, target = null, explicitPage = false) {
  if (!docId) return;
  if (target) st.target = target;
  const fresh = docId !== st.docId;
  if (fresh) {
    st.docId = docId;
    st.trans.clear();
    st.layout = null;
    st.pages = 0;
    st.col = 0;
    st.flowPage = 1;
    translating.clear();
    // v1.38.0（P1 ②）：**换文档立刻清空正文容器**。
    // 症状（用户 2026-11-19）："从论文 A 退出到论文 B，第一次点进 B 经常没法正常进入，
    // 像是残留在论文 A 的界面，要返回重进才行"。实测确认：切到 B 后首块仍是 A 的标题，
    // 偶发（探针 2 轮里复现 1 次，卡满 30 s 超时）。根因不是后端（`/doc/layout` 只要 120–200 ms），
    // 而是 `renderPage` 一旦 `myGen !== gen` 提前 return 或 `loadLayout` 抛错，
    // **旧 DOM 谁都不清**，屏幕上就一直挂着上一篇正文。
    // 只清"正文容器"（`renderContent` 的三个写入目标），**不动 PDF 画布**
    // （#r-pagebox/#r-clip/#r-canvas 被清掉的话 renderPage 里 `PV.applyBand` 会拿不到容器 → 整页崩）。
    // `docGen`：换文档代数，供跨文档的异步回调丢弃过期结果。不能用 `gen` —— 那是渲染代数、
    // 每次翻页都变，而译文回填的既定行为是"即使翻走也先存进 st.trans"（R15-③）。
    st.docGen = (st.docGen || 0) + 1;
    _clearReaderContent(`载入《${String(docId).split("/").pop()}》…`);
    // v1.38.0（P1 ②）：**图内文字的三个缓存一起清**（它们的 key 只有页码，见 `clearFigureCaches`）。
    // 不清的话，切到另一篇的同页码会命中上一篇的 payload，`crop_rect` 对不上 → 显示"点此重算"。
    try { Rail.clearFigureCaches(); } catch (e) { /* 老版本模块没有该导出时忽略 */ }
    // P2-B：**换文档要清干净预取状态**（等待中的定时器 + 在途请求 + 去重键），
    // 否则新文档的同页码会被旧文档的去重键挡住、或者旧页的预取响应落进新文档。
    cancelTxPrefetch();
    _txPrefetch.seen.clear();
    _txPrefetch.last = { page: 0, docGen: 0 };
    const pref = loadPrefsFor(docId);
    if (pref) {
      st.mode = pref.mode || st.mode;
      st.layoutMode = pref.layoutMode || st.layoutMode;
      st.zoom = pref.zoom || st.zoom;
      st.target = pref.target || st.target;
      st.col = pref.col || 0;
      if (!explicitPage && (!page || page === 1)) page = pref.page || 1;
    } else if (typeof window !== "undefined" && window.innerWidth <= 760) {
      // v1.52.0（视觉 C-02）：移动端首次打开默认「通读」译文，首屏可读；用户可切回对照。
      st.mode = "flow";
    }
    try { localStorage.setItem("zjnote.reader.last", docId); } catch (e) {}
    pdfDoc = null;
    // v1.38.0（P1 ②）：**这个回调会给全局赋值**（`pdfDoc`、`st.pages`）。
    // 用户从 A 切到 B 时，A 的 PDF 若后到，就会把 `pdfDoc` 换回 A、`st.pages` 写成 A 的页数
    // —— 屏幕上于是出现"论文 B 的界面 + 论文 A 的 PDF 页图/页数"。
    // 用 `docGen` 判"还是不是同一篇"，不是就整个丢弃。
    const _docAt = st.docGen;
    pdfPromise = PV.ensurePdf(docId).then((d) => {
      if (_docAt !== st.docGen) return null;      // 文档已切换 → 丢弃，别污染新文档
      pdfDoc = d;
      if (d) st.pages = d.numPages;
      console.log("[reader] pdf loaded:", !!d, d && d.numPages);
      return d;
    }).catch((e) => { console.log("[reader] pdf fail:", e); return null; });
  }
  const sel = $("#r-doc");
  if (sel && docId && ![...sel.options].some((o) => o.value === docId)) {
    const opt = document.createElement("option");
    opt.value = docId;
    opt.textContent = docId.split("/").pop().slice(0, 60);
    sel.appendChild(opt);
  }
  if (sel) sel.value = docId;
  $("#r-lang").value = st.target;
  syncModeButtons();
  syncLayoutButtons();
  await renderPage(page);
}

// ---------------------------------------------------------------- 渲染
/** v1.38.0（P1 ②）：清空"正文容器"（只这三个 —— PDF 画布另属，不能碰）。 */
function _clearReaderContent(why = "") {
  for (const sel of ["#r-rail", "#r-flow", "#r-overlay"]) {
    const el = $(sel);
    if (!el) continue;
    el.innerHTML = why ? `<div class="empty-rail">${esc(why)}</div>` : "";
  }
}

/** R53 P6-09：左栏加载/错误占位（绝对定位覆盖，不参与 canvas/pagebox 几何）。 */
function _setPdfState(state, msg) {
  const el = document.getElementById("r-pdf-state");
  if (!el) return;
  if (state === "ready") { el.hidden = true; el.classList.remove("is-error"); return; }
  el.hidden = false;
  if (state === "error") {
    el.classList.add("is-error");
    el.innerHTML = `<div><b>PDF 载入失败</b><div class="small" style="margin:4px 0 0">${String(msg || "").slice(0, 160)}</div></div>`;
    const b = document.createElement("button");
    b.className = "small ghost retry";
    b.textContent = "重试";
    b.onclick = () => renderPage(st.page);
    el.appendChild(b);
  } else {
    el.classList.remove("is-error");
    el.innerHTML = `<span class="spinner"></span><span>${msg || "正在载入 PDF…"}</span>`;
  }
}

async function renderPage(page) {
  const myGen = ++gen;
  // 形态决定布局（覆盖=整页占满宽），必须在测尺寸之前写好，否则尺寸按上一形态算
  const viewEl = $("#view-reader");
  if (viewEl) viewEl.dataset.mode = st.mode;
  st.page = Math.max(1, Number(page) || 1);
  // P2-B：翻页/换文档 ⇒ 取消上一页排着的后台预取（在途请求也 abort），
  // 不发"旧页的预取"给新页（docGen/page 双重守卫，与译文回填的守卫同源）。
  if (_txPrefetch.last.page
      && (_txPrefetch.last.page !== st.page || _txPrefetch.last.docGen !== st.docGen)) {
    cancelTxPrefetch();
  }
  $("#r-pageno").textContent = `… / ${st.pages || "?"}`;
  setStatus("载入版面…");

  let layout;
  try {
    layout = await loadLayout(st.page);
  } catch (e) {
    setStatus("");
    _setPdfState("error", "版面载入失败：" + (e && e.message));
    const _cov = document.getElementById("r-cover");
    if (_cov) _cov.textContent = "译文覆盖 —";
    // v1.38.0（P1 ②）：失败时要**清掉旧正文**，否则屏幕上留着上一篇的内容
    // （实测切文档失败时首块仍是上一篇的标题，用户读成"卡在论文 A"）。
    _clearReaderContent("版面载入失败：" + e.message);
    // 失败提示已由左栏覆盖层承担（带重试），不再叠加 toast（避免"两个重试入口"）
    return;
  }
  if (myGen !== gen) return;
  clampCol();
  const band = currentBand();
  const pageBox = $("#r-pagebox");
  const clip = $("#r-clip");
  const size = PV.computeSize(layout.width || 612, layout.height || 792, clip, band);
  st.px = size;
  PV.applyBand(pageBox, clip, size);
  const dpi = Math.max(130, Math.min(220, Math.round(72 * (size.scale || 1.3))));
  _setPdfState("loading");
  try {
    await PV.paintServerPng($("#r-canvas"), pageBox, size, st.docId, st.page, dpi);
    _setPdfState("ready");
  } catch (e) {
    _setPdfState("error", e && e.message);
    throw e;
  }
  if (myGen !== gen) return;
  // PDF.js 只做"清晰度升级"：绝不阻塞版面/文本层/译文条的渲染
  if (pdfDoc) {
    PV.renderWithPdfjs(pdfDoc, st.page, $("#r-canvas"), pageBox, $("#r-textlayer"), size)
      .catch(() => {});
  } else if (pdfPromise) {
    pdfPromise.then((d) => {
      if (!d || myGen !== gen) return;
      pdfDoc = d;
      st.pages = d.numPages;
      $("#r-pageno").textContent = `${st.page} / ${st.pages || 1}`;
      PV.renderWithPdfjs(d, st.page, $("#r-canvas"), pageBox, $("#r-textlayer"), size).catch(() => {});
    }).catch(() => {});
  }
  st.pages = Math.max(st.pages || 0, Number(layout.pages) || st.pages || 1);
  $("#r-pageno").textContent = `${st.page} / ${st.pages || 1}`;
  $("#r-collabel").textContent = bandCount() > 1 ? `第 ${st.col + 1}/${bandCount()} 栏` : "整页";
  // 文本层来自版面数据（可选中/复制，且与高亮同源）
  PV.buildTextLayerFromLayout($("#r-textlayer"), layout, size, visibleBlocks());
  renderContent();
  try { updateQuality(); } catch (e) { /* ignore */ }
  savePrefs();
  // v1.14.0（P1-3）：**首跳先要缓存译文**。有 sidecar 时毫秒级返回 → 首帧即中文；
  // 没有才走按需翻译（旧实现直接打 translate/blocks，大页要 30–60s，期间全是英文）。
  if (st.autoTranslate && !st.trans.has(st.page)) {
    try {
      // v1.38.0（P1 ②）：记下发起时的文档代数。这个回填**只按页码**判断（`pg === st.page`），
      // 而论文 A 的 p1 和论文 B 的 p1 页码相同 → A 的译文会被写进 B 的 st.trans，
      // 屏幕上就是"B 的界面显示 A 的译文"。文档换了就整份丢弃。
      const _docAt = st.docGen;
      const c = await api.translationCached(st.docId, st.page, st.target);
      if (_docAt !== st.docGen) return;          // 文档已切换 → 丢弃
      // v1.16.1（R15-③）：**回填不因翻页而丢弃**。旧写法要求 `myGen === gen`，
      // 快速翻页/异步返回时整份缓存被丢掉，那一页就永远停在英文（用户报"摘要段③没有译文"）。
      // 现在只在"目标页仍是当前页"时应用；即使已经翻走，也先存进 st.trans（下次进来直接用）。
      if (c && c.available && Array.isArray(c.blocks)) {
        const pg = Number(page);
        st.trans.set(pg, { blocks: c.blocks, stats: c.stats || {} });
        if (pg === st.page) {
          renderContent();
          updateStatusFromTr(pg);
        }
      }
    } catch (e) { /* 缓存不可用就按需翻 */ }
  }
  // v1.16.1（R15-③）：判定"这页译完没有"要看**块级完整性**，不能只看有没有条目。
  // 预取/失败都可能留下"有条目但缺译文"的空壳，旧判定会让那一页永远不再翻译。
  if (st.autoTranslate && pageNeedsTranslation(st.page)) translatePage(st.page);
  // P2-B：页面渲染后空闲 800ms 预取"下一页 + 当前页剩余块"（默认开、可关、可取消、去重）。
  // 放在翻译 kick-off 之后：首屏优先翻译不会被预取挤占；预取本身低优先级。
  if (st.autoTranslate) scheduleTxPrefetch(st.page);
  // V-C 验收用：`?figtext=1` 自动点开第一张图卡的「图内文字」，让热区直接出现在截图里。
  // 只影响带该参数的访问（人正常阅读不会触发），不改变任何默认行为。
  try {
    const wantFig = new URLSearchParams(String(location.hash.split("?")[1] || "")).get("figtext");
    if (wantFig === "1") {
      setTimeout(() => {
        const btn = document.querySelector('#r-rail .figbox [data-act="figtext"]');
        if (btn && !btn.disabled) btn.click();
        // v1.29.0（P3）：**还要把图卡滚进视口**。只点按钮的话，截图（headless 只拍首屏）
        // 拍到的往往是正文，视觉复核根本看不到热区——第二十八轮第一次视觉验收就是因为
        // "图卡没入镜"被判"看不清"（不是热区有问题，是证据没拍到）。仅 `figtext=1` 时生效。
        // 对齐到**状态行**（`.figbar`），而不是图卡中心：图卡很高时"中心对齐"会把
        // 状态行和它下面的「另 N 段已译」推到视口外，截图里就又看不到 P5 的出口了。
        const box = btn ? btn.closest(".figbox") : null;
        const anchorEl = box && (box.querySelector(".figbar") || box.querySelector(".figstate") || box);
        if (anchorEl) { try { anchorEl.scrollIntoView({ block: "center" }); } catch (e) { /* ignore */ } }
      }, 1200);
      // v1.29.0（P5）：**再对一次**。热区与「另 N 段已译」是异步渲染的，第一次滚动之后
      // 卡片会变高，状态行被推下去——只滚一次等于没滚（实测 moreRect.y 仍在视口外 1951px）。
      setTimeout(() => {
        const box = document.querySelector('#r-rail .figbox');
        const el = box && (box.querySelector(".figzh-more") || box.querySelector(".figbar")
          || box.querySelector(".figstate"));
        if (el) { try { el.scrollIntoView({ block: "center" }); } catch (e) { /* ignore */ } }
      }, 3600);
    }
  } catch (e) { /* 忽略 */ }
  if (st.mode === "flow") ensureFlow();
  reapplyFocus();
}

/** 译文异步到达后重新对齐（契约对"翻译中点击"同样成立）。
 *  5 秒内有效；用户一滚动就放弃，避免抢滚动。 */
function reapplyFocus() {
  const ft = st.focusTarget;
  if (!ft || st.mode !== "compare") return;
  if (st.measuring) return;
  // P3：译文已到 + 本页不在翻译中 ⇒ 不需要"重对齐"，直接清掉目标（否则每 5 秒内每次重绘都会再滚一次）
  const trNow = st.trans.get(st.page) || {};
  const gotTgt = ((trNow.blocks || []).find((x) => x.block_id === ft.blockId) || {}).target;
  if (gotTgt && !translating.size) { st.focusTarget = null; return; }
  if (Date.now() - (ft.at || 0) > 5000) { st.focusTarget = null; return; }
  try {
    ctx.focusBlock(ft.blockId, { lineHint: ft.hint, via: "refocus" });
  } catch (e) { /* 忽略 */ }
}

function bandCount() { return bands().length; }

function renderContent() {
  const railEl = $("#r-rail");
  const flowEl = $("#r-flow");
  const overlayEl = $("#r-overlay");
  // v1.52.0（视觉 C-08）：加载占位只该出现在等待期；正文已渲染后必须清掉 overlay 里的
  // “载入《…》…”空态，否则它会常驻在页面浮层上（左栏一直显示加载中）。
  try {
    if (overlayEl) overlayEl.querySelectorAll(".empty-rail").forEach((e) => e.remove());
  } catch (e) { /* ignore */ }
  const pageBox = $("#r-pagebox");
  const clip = $("#r-clip");
  const view = $("#view-reader");
  view.dataset.mode = st.mode;
  // 通读形态不显示 PDF，"版面"控件无意义 → 置灰避免误判当前状态（视觉验收第 6 条）
  const flowOn = st.mode === "flow";
  for (const id of ["#r-layout-seg", "#r-col-prev", "#r-col-next"]) {
    const el = $(id);
    if (!el) continue;
    el.classList.toggle("disabled", flowOn);
    el.querySelectorAll?.("button").forEach((b) => { b.disabled = flowOn; });
    if (el.tagName === "BUTTON") el.disabled = flowOn;
  }
  railEl.hidden = st.mode !== "compare";
  flowEl.hidden = st.mode !== "flow";

  ctx.sentMap = Sync.ensureSentenceBoxes(overlayEl);

  if (st.mode === "compare") {
    ctx.cards = Rail.renderRail(railEl, pageBox);
    bindCardActions(railEl);
    // R53 P6-10：rail 卡/句行可键盘聚焦（焦点环见 CSS）
    railEl.querySelectorAll(".par,.row").forEach((el) => {
      if (!el.hasAttribute("tabindex")) el.tabIndex = 0;
    });
    const railTopOf = (el) => {
      const rb = railEl.getBoundingClientRect();
      return el.getBoundingClientRect().top - rb.top + railEl.scrollTop;
    };
    ctx.scrollToCard = (idx, sentIdx = null) => {
      const c = ctx.cards[idx];
      if (!c) return;
      const pair = (sentIdx === null) ? null : c.querySelector(`.pair[data-sent="${sentIdx}"]`);
      const top = railTopOf(pair || c);
      railEl.scrollTo({ top: Math.max(0, top - 90), behavior: "smooth" });
    };
    ctx.scrollPdfToSentence = (rect) => PV.scrollToRect(clip, pageBox, rect);
    /** 只重画 PDF 侧（换栏时用）：不动译文条，卡片引用保持有效 */
    ctx.applyPdfBand = (overrideBand) => {
      const band = overrideBand || (ctx.fullBand
        ? { i: -1, x0: 0, x1: 1 }
        : currentBand());
      const size = PV.computeSize(st.layout?.width || 612, st.layout?.height || 792, clip, band);
      st.px = size;
      PV.applyBand(pageBox, clip, size);
      const dpi = Math.max(130, Math.min(220, Math.round(72 * (size.scale || 1.3))));
      PV.paintServerPng($("#r-canvas"), pageBox, size, st.docId, st.page, dpi).catch(() => {});
      if (pdfDoc) PV.renderWithPdfjs(pdfDoc, st.page, $("#r-canvas"), pageBox, $("#r-textlayer"), size).catch(() => {});
      PV.buildTextLayerFromLayout($("#r-textlayer"), st.layout, size, visibleBlocks());
      ctx.sentMap = Sync.ensureSentenceBoxes($("#r-overlay"));
      const lab = $("#r-collabel");
      if (lab) lab.textContent = bandCount() > 1 ? `第 ${st.col + 1}/${bandCount()} 栏` : "整页";
    };

    /** v1.10.0 对齐契约（唯一入口）：PDF 点击 / 卡片点击 / 通读跳回 / 探针量测**全走这里**。
     *
     *  契约（docs 与 V12 门禁同源）：
     *    1) 锚点 = 块内**点击位置比例** lineHint（缺省 0.35，落在段首附近）；没有 lineHint 时用段首行；
     *    2) 原文锚点必须落在 PDF 裁剪区的**中间 70% 带**；
     *    3) 译文卡内同比例位置必须落在译文栏的**中间 70% 带**；
     *    4) 两侧锚点的视口 y 差 ≤ 40px。
     *  为什么要有契约：v1.9.0 的 PDF 点击同时调了 `scrollToCard`（卡片顶对齐 90px）和
     *  `centerSentence`（卡片居中 + PDF 居中）——**两套滚动互相打断**，最终位置看动画谁后结束；
     *  而且点击的 ny 被丢掉、锚点只取段首，长段落必然"点了下面却跳到段首"。这就是"经常性没法同屏"。
     */
    ctx.focusBlock = (blockId, opts = {}) => {
      const rail = $("#r-rail");
      const clip = $("#r-clip");
      const pageBox = $("#r-pagebox");
      const blk = ((st.layout && st.layout.blocks) || []).find((b) => b.block_id === blockId);
      if (!clip || !pageBox || !blk || !blk.rect) return { ok: false, why: "no-block" };
      const hint = Math.min(1, Math.max(0, typeof opts.lineHint === "number" ? opts.lineHint : 0.35));
      const r = blk.rect;
      // (a) 切栏：跨栏块→整页宽；源块在另一栏→切过去（否则永远看不到）
      const band = currentBand();
      if ((r.x1 - r.x0) > 0.6 && bandCount() > 1 && (band.x1 - band.x0) < 0.98) {
        ctx.fullBand = true;
        ctx.applyPdfBand();
        ctx.fullBand = false;
      } else if (band && bandCount() > 1) {
        const cx = (r.x0 + r.x1) / 2;
        if (cx < band.x0 - 0.01 || cx > band.x1 + 0.01) {
          const idx = bands().findIndex((b2) => cx >= b2.x0 - 0.01 && cx <= b2.x1 + 0.01);
          if (idx >= 0 && idx !== st.col) { st.col = idx; ctx.applyPdfBand(); }
        }
      }
      // (b) 两遍校正：先按几何居中，再按实测矩形纠偏（容器尺寸/换行差异一次性吃掉）
      const anchorY = r.y0 + (r.y1 - r.y0) * hint;
      const put = (el, top) => {
        if (!el) return;
        // 注意：容器上有 CSS `scroll-behavior:smooth` 时，**直接赋 scrollTop 也会被动画化**，
        // 量测立刻读坐标就会读到中间态（V12 首版就是这样出现 dy 60–271px 的假失败）。
        // 量测期间必须用 instant，并在需要时临时覆盖 style。
        if (st.measuring) {
          const oldBeh = el.style.scrollBehavior;
          el.style.scrollBehavior = "auto";
          el.scrollTo({ top: Math.max(0, top), behavior: "instant" });
          el.style.scrollBehavior = oldBeh;
        } else {
          el.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
        }
      };
      // ===== v1.13.0（T4/D1/D3）：**最佳阅读位置**语义 =====
      // 用户拍板：点正文 → 译文卡顶落在译文栏顶下方 18%（±4%）；点译文卡 → 该卡回到 18%，
      // 同时正文源块必须**完整可见**。"再点同一张卡不重复滚"的幂等保留（避免抖动）。
      // 旧的对齐语义（两侧锚点同视口位置）保留给 V12 结构门禁用 `rule:"align"` 触发。
      const READ_TOP = 0.18;
      if (opts.rule !== "align") {
        const railEl = rail;
        const card0 = railEl && railEl.querySelector(`.par[data-block-id="${blockId}"]`);
        // (1) 译文侧：卡顶 → rail 顶部 + 18%
        if (railEl && card0) {
          const rb0 = railEl.getBoundingClientRect();
          const cb0 = card0.getBoundingClientRect();
          const wantTop = rb0.height * READ_TOP;
          const delta = (cb0.top - rb0.top) - wantTop;
          const cardH = cb0.height;
          const visibleTop = cb0.top >= rb0.top + 8;
          const visibleBottom = cb0.bottom <= rb0.bottom - 8;
          // 已经在该位置（±4% 视口）且完整可见 → 不滚（幂等）
          const tolerance = rb0.height * 0.04;
          const needScroll = !(Math.abs(delta) <= tolerance && visibleTop && visibleBottom);
          if (needScroll) put(railEl, railEl.scrollTop + delta);
        }
        // (2) 正文侧：源块必须完整可见（按片判定；每块可能有多片）
        const pieces0 = (Array.isArray(blk.rects) && blk.rects.length) ? blk.rects : [r];
        const cb = clip.getBoundingClientRect();
        let anyVisible = false, bestTop = null;
        for (const pr of pieces0) {
          const v = PV.normToViewport({ y0: pr.y0, y1: pr.y1 }, pageBox, clip);
          const top = v.y;
          const within = top >= 8 && top + v.h <= clip.clientHeight - 8;
          if (within) { anyVisible = true; break; }
          if (bestTop === null || Math.abs(top - clip.clientHeight * 0.18)
              < Math.abs(bestTop - clip.clientHeight * 0.18)) bestTop = top;
        }
        if (!anyVisible && bestTop !== null) {
          // 让源块顶落在裁剪区 18% 处（完整可见优先；块比视口高时顶对齐）
          put(clip, clip.scrollTop + (bestTop - clip.clientHeight * READ_TOP));
        }
        Sync.markActiveCardById(ctx.cards, blockId);
        if ((opts.via || "") !== "probe") {
          st.focusTarget = { blockId, hint, at: Date.now() };
        }
        return { ok: true, via: opts.via || "unknown", rule: "read", hint,
                 card: !!card0, scrolled: !!railEl };
      }
      // ===== 以下为旧的"同屏对齐"语义（rule:"align"，供 V12 结构门禁）=====
      // P3（v1.12.0）：卡片已在视口内 ⇒ **一像素都不滚**（用户拍板 B：只高亮，导航交给滚轮）。
      // 只有卡完全不可见时才继续往下滚一次（居中）。
      if (rail && opts.via === "card") {
        const c0 = rail.querySelector(`.par[data-block-id="${blockId}"]`);
        if (c0) {
          const rb0 = rail.getBoundingClientRect();
          const cb0 = c0.getBoundingClientRect();
          if (cb0.bottom > rb0.top + 8 && cb0.top < rb0.bottom - 8) {
            Sync.markActiveCardById(ctx.cards, blockId);
            return { ok: true, via: "card", hint, card: true, noScroll: true };
          }
        }
      }
      // (b1) 先把**原文锚点**放到裁剪区中间（到边界就自然夹住，不硬撑）
      const v1 = PV.normToViewport({ y0: anchorY, y1: anchorY }, pageBox, clip);
      put(clip, clip.scrollTop + v1.y - clip.clientHeight / 2);
      // (b2) 译文栏**跟随原文锚点的视口位置**（不是各自居中）：这样两侧锚点天然对齐，
      //      译文栏到边界夹住时才会出现可解释的偏差（V12 允许 → 报 dy 与 clamp 标志）。
      let card = rail && rail.querySelector(`.par[data-block-id="${blockId}"]`);
      let anchorViewportY = null;
      if (rail && card) {
        const cb = clip.getBoundingClientRect();
        const v2 = PV.normToViewport({ y0: anchorY, y1: anchorY }, pageBox, clip);
        anchorViewportY = cb.top + v2.y;
        const rb = rail.getBoundingClientRect();
        const cbx = card.getBoundingClientRect();
        const localTop = cbx.top - rb.top + rail.scrollTop;     // 卡在滚动内容里的位置
        const inCard = Math.min(Math.max(0, card.offsetHeight - 24), Math.max(0, card.offsetHeight * hint));
        // 目标 = PDF 锚点的视口位置，但**夹在译文栏中间带内**：
        // 完全对齐会让锚点掉出带外时（如 PDF 已滚到顶），宁可牺牲少量对齐（dy 仍 ≤40）也不能掉出带。
        const bandLo = rb.top + rb.height * 0.10, bandHi = rb.top + rb.height * 0.90;
        const targetY = Math.min(Math.max(anchorViewportY, bandLo), bandHi);
        put(rail, localTop + inCard - (targetY - rb.top));
        // 纠偏：滚完之后实测一次，差多少补多少（最多两轮；到边界就停，不硬撑）
        for (let k = 0; k < 2 && card.offsetHeight > 0; k++) {
          const now = card.getBoundingClientRect().top - rb.top + inCard;
          const delta = (targetY - rb.top) - now;
          if (Math.abs(delta) <= 2) break;
          const canUp = rail.scrollTop, canDown = rail.scrollHeight - rail.clientHeight - rail.scrollTop;
          if (delta < 0 && canUp < -delta) break;               // 需要往上滚但没有余量
          if (delta > 0 && canDown < delta) break;              // 需要往下滚但没有余量
          put(rail, rail.scrollTop - delta);
        }
      }
      // (b3) 两边协商：译文栏到边界时对齐做不到，就反过来让**原文**去就译文卡
      //      （谁有余量谁动；两边都到底时才是真的做不到，V12 会记 railClamped/clipClamped）
      if (rail && card && card.offsetHeight > 0) {
        const rb2 = rail.getBoundingClientRect();
        const cb2 = clip.getBoundingClientRect();
        const inCard2 = Math.min(Math.max(0, card.offsetHeight - 24), Math.max(0, card.offsetHeight * hint));
        const cardViewportY = card.getBoundingClientRect().top + inCard2;
        const vNow = PV.normToViewport({ y0: anchorY, y1: anchorY }, pageBox, clip);
        const srcViewportY = cb2.top + vNow.y;
        const gap = srcViewportY - cardViewportY;
        const railUp = rail.scrollTop, railDown = rail.scrollHeight - rail.clientHeight - rail.scrollTop;
        if (Math.abs(gap) > 40 && (railUp <= 1 || railDown <= 1)) {
          put(clip, clip.scrollTop + gap);
        }
      }
      Sync.markActiveCardById(ctx.cards, blockId);
      if ((opts.via || "") !== "probe") {
        // 记下目标：译文是**异步到达**的，`renderContent()` 重绘会重置滚动，
        // 用户在"翻译中"点的那一段会立刻失去对齐（视觉专员实测 Δy≈255px）。
        st.focusTarget = { blockId, hint, at: Date.now() };
      }
      return { ok: true, via: opts.via || "unknown", hint, card: !!card };
    };

    /** 兼容旧调用：等价于 focusBlock(via="legacy")，避免两套实现漂移 */
    ctx.centerSentence = (blockId) => ctx.focusBlock(blockId, { via: "legacy" });

    /* 旧的"居中"实现保留在下方（_centerSentenceLegacy），仅供对照排查，不再被调用 */
    ctx._centerSentenceLegacy = (blockId) => {
      const rail = $("#r-rail");
      // 按 data-block-id 找卡（**不要按 band 过滤后的下标找**：切栏后 visibleBlocks()
      // 已经不含旧栏的块，indexOf 得到 -1 → 卡片找不到、滚动不发生，实测 p12 b9 同屏失败）
      const card = rail && rail.querySelector(`.par[data-block-id="${blockId}"]`);
      if (rail && card) {
        const rb = rail.getBoundingClientRect();
        const cTop = card.getBoundingClientRect().top - rb.top + rail.scrollTop;
        const top = cTop - rail.clientHeight / 2 + Math.min(card.offsetHeight, 240) / 2;
        rail.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
        // 兜底：等高卡片/流式布局下算出的位置可能仍让卡片留在视口外（实测 p12 b7 差 9.5 卡），
        // 直接用 scrollIntoView 让浏览器按元素对齐，保证"点哪段就看到哪段"。
        requestAnimationFrame(() => {
          const r2 = card.getBoundingClientRect();
          if (r2.bottom < rb.top + 8 || r2.top > rb.bottom - 40) {
            card.scrollIntoView({ block: "center", behavior: "smooth" });
          }
        });
      }
      const blk = ((st.layout && st.layout.blocks) || []).find((b) => b.block_id === blockId);
      const r = blk && blk.rect;
      if (!r) return;
      const band = currentBand();
      const cx = (r.x0 + r.x1) / 2;
      const width = (r.x1 - r.x0);
      // 跨栏块（表格/图，宽度 >60% 页宽）：切"整页宽"显示，否则只显示一栏会把内容硬裁掉
      if (width > 0.6 && bandCount() > 1 && (band.x1 - band.x0) < 0.98) {
        ctx.fullBand = true;
        ctx.applyPdfBand();
        ctx.fullBand = false;
        PV.scrollToRect($("#r-clip"), pageBox, r);
        return;
      }
      if (band && (cx < band.x0 - 0.01 || cx > band.x1 + 0.01) && bandCount() > 1) {
        const idx = bands().findIndex((b2) => cx >= b2.x0 - 0.01 && cx <= b2.x1 + 0.01);
        if (idx >= 0 && idx !== st.col) {
          st.col = idx;                 // 源段在另一栏 → 切过去，否则永远看不到
          ctx.applyPdfBand();
        }
      }
      PV.scrollToRect($("#r-clip"), pageBox, r);
    };

    /* V5 同屏率（可复核量测）：逐句把左（PDF 句矩形）与右（成对行）**瞬间**滚到目标位置，
       再判两侧是否同时完整落在各自容器的可视区内。用同步设 scrollTop 而不是 smooth 滚动，
       这样无头 Chrome `--dump-dom` 也能拿到稳定数字（历史问题：探针依赖 smooth 动画，永远读不到）。
       同时给出"成对行是否本身就是一体"（src+tgt 在同一 .pair 内）与"超高的成对行"计数。 */
    /* V12（v1.10.0 对齐契约，取代 V5 作为放行依据）：
       · 对**该页全部可见块**逐块走点击路径（ctx.focusBlock，via=probe，lineHint=0.5）；
       · 判据：①原文锚点行落在裁剪区中间 70% 带；②译文卡内同比例位置落在译文栏中间 70% 带；
               ③两侧锚点视口 y 差 ≤ 40px；
       · 为什么不再用 V5：V5 只看"卡片顶边在栏内"，长段落永远通过，而且它量的是应用自己的居中
         路径而不是点击路径（门禁量的不是用户走的那条路）。 */
    ctx.measureV12 = (limit = 9999) => {
      const rail = $("#r-rail");
      const clip = $("#r-clip");
      const pageBox = $("#r-pagebox");
      if (!rail || !clip || !pageBox) return { error: "未就绪" };
      const allBlocks = visibleBlocks().filter((b) => b.rect && !b.junk);
      const isHiddenCard = (id) => {
        const c = rail.querySelector(`.par[data-block-id="${id}"]`);
        return !c || c.offsetHeight < 4;
      };
      const blocks = allBlocks.filter((b) => !isHiddenCard(b.block_id));
      const hiddenN = allBlocks.length - blocks.length;
      const oldRail = rail.scrollTop, oldClip = clip.scrollTop;
      st.measuring = true;
      let ok = 0, n = 0;
      const bad = [];
      for (const b of blocks.slice(0, limit)) {
        // V12 量的是"两侧锚点同屏对齐"（结构口径）→ 显式走 rule:"align"，不受 v1.13 的
        // "最佳阅读位置"语义影响；用户语义由 V21 单独量。
        const res = ctx.focusBlock(b.block_id, { lineHint: 0.5, via: "probe", rule: "align" });
        if (!res || !res.ok) { bad.push({ block: b.block_id, why: (res && res.why) || "focus 失败" }); n += 1; continue; }
        const cb = clip.getBoundingClientRect();
        const rb = rail.getBoundingClientRect();
        const anchorY = b.rect.y0 + (b.rect.y1 - b.rect.y0) * 0.5;
        const v = PV.normToViewport({ y0: anchorY, y1: anchorY }, pageBox, clip);
        const srcY = v.y;                                  // 相对裁剪区顶部
        const srcBand = [cb.height * 0.10, cb.height * 0.90];
        // 到边界时不再要求"中间 70% 带"——物理上到不了。判定用**可达性**而不是"scrollTop 是否顶死"：
        // 需要再滚 delta 才能进带，而可用滚动量 < delta ⇒ 该方向到底了，接受"容器内可见"。
        const reachUp = clip.scrollTop, reachDown = clip.scrollHeight - clip.clientHeight - clip.scrollTop;
        const inBand = (y, h, lo, hi) => y >= lo - 2 && y <= hi + 2;
        let srcOk = inBand(srcY, cb.height, srcBand[0], srcBand[1]);
        if (!srcOk) {
          const delta = srcY < srcBand[0] ? srcBand[0] - srcY : srcY - srcBand[1];
          const can = srcY < srcBand[0] ? reachUp : reachDown;
          srcOk = delta > can - 1 && srcY >= 8 && srcY <= cb.height - 8;   // 够不着 ⇒ 边缘情形
        }
        const card = rail.querySelector(`.par[data-block-id="${b.block_id}"]`);
        let tgtY = null, tgtOk = false, dy = null, railClamped = false;
        if (card) {
          const cardBox = card.getBoundingClientRect();
          const inCard = Math.min(card.offsetHeight - 24, Math.max(0, card.offsetHeight * 0.5));
          tgtY = (cardBox.top - rb.top) + inCard;          // 相对译文栏顶部
          const tgtBand = [rb.height * 0.10, rb.height * 0.90];
          const railUp = rail.scrollTop, railDown = rail.scrollHeight - rail.clientHeight - rail.scrollTop;
          tgtOk = inBand(tgtY, rb.height, tgtBand[0], tgtBand[1]);
          // 译文栏到顶/到底 → 对齐物理上做不到，此时只要求"两侧锚点都在各自窗格内可见"
          railClamped = railUp <= 1 || railDown <= 1;
          if (!tgtOk) {
            const delta = tgtY < tgtBand[0] ? tgtBand[0] - tgtY : tgtY - tgtBand[1];
            const can = tgtY < tgtBand[0] ? railUp : railDown;
            railClamped = delta > can - 1;
            tgtOk = railClamped && tgtY >= 8 && tgtY <= rb.height - 8;
          }
          dy = Math.abs((cb.top + srcY) - (rb.top + tgtY));
        }
        n += 1;
        // 对齐是否**物理可达**：要闭合 gap，要么 PDF 还有余量反向滚，要么译文栏还有余量。
        // 两边都到底（例如译文比原文短、最后一屏）时只要求"两侧锚点都在各自窗格内可见"，
        // 这不是放宽阈值——是那一格本来就到不了（V12 报告里会带 clipSlack/railSlack 供复核）。
        const gap = dy === null ? null : ((cb.top + srcY) - (rb.top + tgtY));
        let achievable = true;
        if (gap !== null) {
          const clipUp = clip.scrollTop, clipDown = clip.scrollHeight - clip.clientHeight - clip.scrollTop;
          const railUp2 = rail.scrollTop, railDown2 = rail.scrollHeight - rail.clientHeight - rail.scrollTop;
          achievable = gap > 0 ? (clipDown >= gap - 1 || railUp2 >= gap - 1)
                               : (clipUp >= -gap - 1 || railDown2 >= -gap - 1);
        }
        const good = srcOk && tgtOk && dy !== null && (dy <= 40 || !achievable);
        if (good) ok += 1;
        else if (bad.length < 8) {
          bad.push({ block: b.block_id, srcY: Math.round(srcY), tgtY: tgtY === null ? null : Math.round(tgtY),
                     dy: dy === null ? null : Math.round(dy), srcOk, tgtOk, railClamped,
                     clipH: Math.round(cb.height), railH: Math.round(rb.height),
                     railTop: Math.round(rail.scrollTop), railSH: Math.round(rail.scrollHeight),
                     railUp: Math.round(rail.scrollTop),
                     railDown: Math.round(rail.scrollHeight - rail.clientHeight - rail.scrollTop),
                     clipTop: Math.round(clip.scrollTop), clipSH: Math.round(clip.scrollHeight),
                     cardTop: card ? Math.round(card.getBoundingClientRect().top - rb.top) : null,
                     cardH: card ? Math.round(card.offsetHeight) : null,
                     bandTop: Math.round(rb.height * 0.10), bandBot: Math.round(rb.height * 0.90),
                     rect: b.rect, hasCard: !!card });
        }
      }
      st.measuring = false;
      rail.scrollTop = oldRail;
      clip.scrollTop = oldClip;
      return { blocks: blocks.length, hidden: hiddenN, sampled: n, ok,
               ratio: n ? +(ok / n).toFixed(3) : 0, bad };
    };

    ctx.measure = (limit = 60) => {
      const railEl = $("#r-rail");
      const clip = $("#r-clip");
      const pageBox = $("#r-pagebox");
      const pairs = [...railEl.querySelectorAll(".pair[data-sent]")];
      const rb = railEl.getBoundingClientRect();
      const cb = clip.getBoundingClientRect();
      const oldRail = railEl.scrollTop;
      const oldClip = clip.scrollTop;
      let paired = 0, tall = 0, same = 0, n = 0, hidden = 0;
      const miss = [];
      // 无头 Chrome 的虚拟时间不推进 smooth 滚动 → 量测期间把 scrollTo 换成"立即到位"
      const _oRail = railEl.scrollTo, _oClip = clip.scrollTo;
      const _instant = (el) => function (opts) {
        const top = (opts && typeof opts === "object") ? opts.top : opts;
        if (typeof top === "number" && isFinite(top)) el.scrollTop = Math.max(0, top);
      };
      railEl.scrollTo = _instant(railEl);
      clip.scrollTo = _instant(clip);
      ctx.measuring = true;
      const blockById = new Map(visibleBlocks().map((b) => [b.block_id, b]));
      for (const pr of pairs.slice(0, limit)) {
        const card = pr.closest(".par");
        const hasSrc = !!pr.querySelector(".src");
        const hasTgt = (pr.querySelector(".tgt") || {}).textContent || "";
        if (hasSrc && String(hasTgt).trim()) paired += 1;
        const pairH = pr.getBoundingClientRect().height;
        if (pairH < 1) { hidden += 1; continue; }      // 隐藏行（如 junk 卡）不参与同屏判定
        if (pairH > rb.height - 24) tall += 1;
        const blk = card && blockById.get(card.dataset.blockId);
        // v1.9.0：锚点是"段"（块矩形），不再有句矩形
        const rects = (blk && blk.rect) ? [blk.rect] : [];
        if (!rects.length) { miss.push({ key: `${card && card.dataset.blockId}:${pr.dataset.sent}`, why: "无句矩形" }); continue; }
        // 用应用自己的居中逻辑（含跨栏自动切栏），量到的才是用户真实看到的
        ctx.centerSentence(card.dataset.blockId);
        const r2 = pr.getBoundingClientRect();
        // 段级口径：只要**这一段的起始行**在译文条里可见（整段常常比视口高，
        // 要求"整段可见"会让长段落永远判失败——那是排版问题，不是同屏问题）
        const pairOk = r2.top >= rb.top - 2 && r2.top <= rb.bottom - 48;
        // 滚动之后**重新**取坐标（scrollTop 变了，pageBox 位置也变了；用滚动前的值会算错，
        // 上一版就是这样把双栏页判成 53% 的）
        let srcOk = true;
        for (const rr of rects) {
          // 同理：源段落矩形通常远高于视口 → 只看"段首是否在裁剪区内可见"
          const w2 = PV.normToViewport(rr, pageBox, clip);
          if (w2.y < -2 || w2.y > clip.clientHeight - 24) { srcOk = false; break; }
        }
        n += 1;
        if (pairOk && srcOk) same += 1;
        else if (miss.length < 5) miss.push({
          key: `${card.dataset.blockId}:${pr.dataset.sent}`,
          pairOk, srcOk, pairH: Math.round(pairH), railH: Math.round(rb.height),
          dbg: {
            cardTop: Math.round(r2.top - rb.top), scrollTop: Math.round(railEl.scrollTop),
            innerH: Math.round((railEl.querySelector(".rail-inner") || {}).scrollHeight || 0),
            offsetTop: Math.round(card.offsetTop), cardH: Math.round(card.offsetHeight),
            srcY: rects.length ? Math.round(PV.normToViewport(rects[0], pageBox, clip).y) : null,
            clipH: Math.round(clip.clientHeight), clipScroll: Math.round(clip.scrollTop),
            band: (currentBand() || {}).i, rect: rects.length ? rects[0] : null,
          },
        });
      }
      ctx.measuring = false;
      railEl.scrollTo = _oRail;
      clip.scrollTo = _oClip;
      railEl.scrollTop = oldRail;
      clip.scrollTop = oldClip;
      return {
        pairs: pairs.length, sampled: n, paired, hidden,
        pair_tall: tall, same_screen: same,
        ratio: n ? +(same / n).toFixed(3) : 0,
        rail_h: Math.round(rb.height), miss,
      };
    };

    /* V6 双向跳转误差（用应用自己的函数，不另写一套）：
       · 点译文 → PDF：调 ctx.onActive（点译文卡/点句子都走它），量源句矩形中心与裁剪区中心的
         偏差（单位=行高），阈值 ≤1 行；
       · 点 PDF → 译文：同样走 onActive（PDF 点击最终也是它），量成对行中心与译文条中心的偏差
         （单位=卡高），阈值 ≤1 卡。
       smooth 滚动需要等落定，故逐个采样 await 420ms（无头虚拟时间会推进定时器）。 */
    ctx.measureJump = async (samples = 3) => {
      const railEl = $("#r-rail");
      const clip = $("#r-clip");
      const pageBox = $("#r-pagebox");
      const cards = ctx.cards || [];
      const rows = [];
      const cand = [];
      for (const b of visibleBlocks()) {
        // 只抽"真正的句子块"：表格/代码不是句子；隐藏卡（junk）量不到
        if (!(b.sentences || []).length) continue;
        if (b.role === "table" || b.role === "code" || b.junk) continue;
        const c = cards[visibleBlocks().findIndex((x) => x.block_id === b.block_id)];
        if (!c || c.offsetParent === null || c.getBoundingClientRect().height < 8) continue;
        cand.push(b.block_id);
      }
      // 取**中段**样本：首/末几张卡受 scrollTop 夹取限制（滚到 0 就到顶了），
      // 那不是定位不准，而是"页首无处可滚"，量它只会得到假误差。
      const mid = cand.length > 4 ? cand.slice(1, -1) : cand;
      const step = Math.max(1, Math.floor(mid.length / samples));
      const idxs = mid.filter((_, i) => i % step === 0).slice(0, samples);
      // 无头 Chrome 的虚拟时间不推进 smooth 滚动动画 → 量测期间把 scrollTo 换成"立即到位"。
      // 量的是应用**算出来的目标位置**（这才是"定位准不准"），不是动画时长。
      const oRail = railEl.scrollTo, oClip = clip.scrollTo;
      const instant = (el) => function (opts) {
        const top = (opts && typeof opts === "object") ? opts.top : opts;
        if (typeof top === "number" && isFinite(top)) el.scrollTop = Math.max(0, top);
      };
      railEl.scrollTo = instant(railEl);
      clip.scrollTo = instant(clip);
      ctx.measuring = true;
      try {
      for (const blockId of idxs) {
        const blk = visibleBlocks().find((b) => b.block_id === blockId);
        ctx.onActive(blockId, null);
        const card = cards[visibleBlocks().findIndex((b) => b.block_id === blockId)];
        const pair = card && card.querySelector(".pair");
        const rr = (blk && blk.rect) || null;      // v1.9.0：量到"段"级
        // 误差 = "还要移动多少才**完整可见**"（单位：行高 / 卡高）。
        // 用"离屏距离"而不是"离中心距离"：页首/页尾 scrollTop 会被夹取，
        // 那时居中做不到但目标明明可见，按居中算会得到假误差（实测 p4 假报 19 行）。
        const offscreen = (top, h, boxTop, boxH) => {
          if (top < boxTop) return boxTop - top;
          if (top + h > boxTop + boxH) return top + h - (boxTop + boxH);
          return 0;
        };
        let srcLines = null;
        if (rr) {
          const v = PV.normToViewport(rr, pageBox, clip);
          const lineH = Math.max(1, v.h);
          const cb = clip.getBoundingClientRect();
          srcLines = offscreen(v.y + cb.top, v.h, cb.top, clip.clientHeight) / lineH;
        }
        let tgtCards = null;
        if (pair) {
          const rb = railEl.getBoundingClientRect();
          const pb = pair.getBoundingClientRect();
          tgtCards = offscreen(pb.top, pb.height, rb.top, railEl.clientHeight)
                     / Math.max(1, pb.height);
        }
        rows.push({
          block: blockId,
          src_dy_lines: srcLines === null ? null : +srcLines.toFixed(2),
          tgt_dy_cards: tgtCards === null ? null : +tgtCards.toFixed(2),
        });
      }
      } finally { ctx.measuring = false; railEl.scrollTo = oRail; clip.scrollTo = oClip; }
      const okSrc = rows.filter((r) => r.src_dy_lines !== null && r.src_dy_lines <= 1).length;
      const okTgt = rows.filter((r) => r.tgt_dy_cards !== null && r.tgt_dy_cards <= 1).length;
      return {
        v6: {
          samples: rows.length,
          src_ok: okSrc, tgt_ok: okTgt,
          src_max: rows.reduce((m, r) => Math.max(m, r.src_dy_lines ?? 0), 0),
          tgt_max: rows.reduce((m, r) => Math.max(m, r.tgt_dy_cards ?? 0), 0),
          rows,
        },
      };
    };

    ctx.onActive = (blockId, sentIdx, opts = {}) => {
      const el = Sync.markPair(railEl, blockId, sentIdx);
      // 段级计数：一段一张卡，游标是"第 N / M 段"（v1.9.0 取消句级）
      const blocks = visibleBlocks();
      const total = blocks.length;
      const cur = blocks.findIndex((b) => b.block_id === blockId) + 1;
      const curEl = $("#r-cursor");
      if (curEl) curEl.textContent = total ? `第 ${cur} / ${total} 段` : "";
      // 契约入口：lineHint 来自 PDF 点击位置（0=段首 … 1=段尾）
      // v1.13.0：rule 透传给 focusBlock（"read"=最佳阅读位置；"align"=同屏对齐，供 V12 结构门禁）
      ctx.focusBlock(blockId, { lineHint: opts.lineHint, via: opts.via || "card",
                                rule: opts.rule || "read" });
    };
    // W12b 用：等待表头译文注入完成（探针量测前必须 await，否则测到的是注入前的 DOM）
    window.__zjnoteHydrateHeaders = async () => {
      try {
        const mod = await import("./rail.js");
        await mod.hydrateTableHeaders(document.getElementById("r-rail"));
        return true;
      } catch (e) { return false; }
    };
    // V12b 用：模拟"译文异步到达 → 译文栏重绘"，检验对齐是否被重绘打回原位
    window.__zjnoteRailRerender = () => {
      const keep = st.measuring;
      renderContent();
      st.measuring = keep;
      return true;
    };
    // V12b 用：量当前某个块的对齐误差（px）
    window.__zjnoteAlignGap = (blockId) => {
      const clip = $("#r-clip"), rail = $("#r-rail"), pageBox = $("#r-pagebox");
      const blk = ((st.layout && st.layout.blocks) || []).find((b) => b.block_id === blockId);
      const card = rail && rail.querySelector(`.par[data-block-id="${blockId}"]`);
      if (!clip || !rail || !pageBox || !blk || !card) return { error: "未就绪" };
      const rb = rail.getBoundingClientRect(), cb = clip.getBoundingClientRect();
      const hint = (st.focusTarget && st.focusTarget.hint) || 0.5;
      const ay = blk.rect.y0 + (blk.rect.y1 - blk.rect.y0) * hint;
      const v = PV.normToViewport({ y0: ay, y1: ay }, pageBox, clip);
      const inCard = Math.min(Math.max(0, card.offsetHeight - 24), Math.max(0, card.offsetHeight * hint));
      const cardY = card.getBoundingClientRect().top + inCard;
      return { gap: Math.round(Math.abs((cb.top + v.y) - cardY)),
               srcY: Math.round(v.y), tgtY: Math.round(cardY - rb.top) };
    };
    // 视觉验收：URL 带 &focus=<blockId> 时（**不进探针**）把该段对齐定格，供纯截图判定 C3
    try {
      if (typeof window.__zjnoteFocusBlock === "string" && window.__zjnoteFocusBlock) {
        // 立即对齐一次（可能早于译文/版面定型），再延迟对齐一次（视觉证据必须反映最终状态）
        window.__readerFocus(window.__zjnoteFocusBlock, window.__zjnoteFocusHint);
        setTimeout(() => {
          try { window.__readerFocus(window.__zjnoteFocusBlock, window.__zjnoteFocusHint); } catch (e) {}
        }, 500);
      }
    } catch (e) { /* 忽略 */ }
    /** V19（v1.13.0，T3）：**块-卡一致**——本页该出卡的块，卡片必须都在。
     *  口径：`visibleBlocks()`（已排除 junk 标志与栏外块）里每个块，DOM 里都要有 `.par[data-block-id]`；
     *  反过来卡片数不得多于块数。旧门禁只量"某页有几张卡"，测不到"少了哪张"。 */
    window.__v19Probe = async () => {
      const rail = $("#r-rail");
      if (!rail) return { error: "缺 #r-rail" };
      // 与渲染口径一致：`role=junk` 的块不渲染（v1.13.0 视觉验收修复）
      const blocks = visibleBlocks().filter((b) => String(b.role || "") !== "junk");
      const cards = [...rail.querySelectorAll(".par[data-block-id]")];
      const ids = new Set(cards.map((c) => c.dataset.blockId));
      const missing = blocks.filter((b) => !ids.has(b.block_id))
        .map((b) => ({ block: b.block_id, role: b.role, n: (b.text || "").length,
                       head: (b.text || "").slice(0, 40) }));
      const extra = cards.map((c) => c.dataset.blockId).filter((id) => !blocks.some((b) => b.block_id === id));
      const brokenBadges = rail.querySelectorAll(".par .tag-bad").length;
      return { blocks: blocks.length, cards: cards.length, missing, extra,
               brokenBadges, pass: missing.length === 0 && extra.length === 0 };
    };

    /** V21（v1.13.0）：用户语义的点击结果——卡片顶距译文栏顶 18%±4%，源块完整可见。
     *  逐块走 focusBlock(rule:"read")，量"卡顶相对 rail 的比例"和"源块是否完整在裁剪区内"。 */
    window.__v21Probe = async (n = 3) => {
      const rail = $("#r-rail"), clip = $("#r-clip"), pageBox = $("#r-pagebox");
      if (!rail || !clip || !pageBox) return { error: "阅读器未就绪" };
      const keep = st.measuring;
      st.measuring = true;                       // instant 滚动，否则量到动画中间态
      const out = { tested: 0, ratios: [], srcVisible: 0, ok: 0, detail: [] };
      try {
        // 只测"真的渲染出卡片"的块（隐藏卡没有可量的对象；isHiddenCard 在上面的
        // V12 闭包里，跨作用域取不到，这里直接以 DOM 是否存在为准）
        const blocks = visibleBlocks().filter((b) =>
          rail.querySelector(`.par[data-block-id="${b.block_id}"]`));
        for (const b of blocks.slice(0, Math.max(1, n))) {
          const res = ctx.focusBlock(b.block_id, { lineHint: 0.5, via: "probe", rule: "read" });
          if (!res || !res.ok) continue;
          const card = rail.querySelector(`.par[data-block-id="${b.block_id}"]`);
          if (!card) continue;
          const rb = rail.getBoundingClientRect();
          const cb = card.getBoundingClientRect();
          const ratio = +(((cb.top - rb.top) / Math.max(1, rb.height))).toFixed(3);
          // 源块完整可见？按片判定
          const pieces = (Array.isArray(b.rects) && b.rects.length) ? b.rects : [b.rect];
          let vis = false;
          for (const pr of pieces) {
            const v = PV.normToViewport({ y0: pr.y0, y1: pr.y1 }, pageBox, clip);
            if (v.y >= 6 && v.y + v.h <= clip.clientHeight - 6) { vis = true; break; }
          }
          out.tested += 1;
          out.ratios.push(ratio);
          if (vis) out.srcVisible += 1;
          // 夹住判定留 24px 余量：平滑滚动/吸顶偏移会留下几像素残量，
          // 用 `<=1` 会把"已经到顶"误判成"没对齐"（v1.13 实测假红一次）。
          const atTop = rail.scrollTop <= 24;
          const atBottom = rail.scrollHeight - rail.clientHeight - rail.scrollTop <= 24;
          const posOk = (atTop || atBottom)
            ? (atTop ? ratio <= 0.22 : ratio >= 0.14)
            : Math.abs(ratio - 0.18) <= 0.04;
          const good = posOk && vis;
          if (good) out.ok += 1;
          out.detail.push({ block: b.block_id, ratio, vis });
        }
      } finally {
        st.measuring = keep;
      }
      out.pass = out.tested > 0 && out.ok === out.tested;
      return out;
    };

    /** V22（v1.13.0，T5/D2）：两窗格滚动**互不干扰**；打开「跟译」后按比例联动。
     *  做法：程序化改 scrollTop 并派发 scroll 事件（滚动监听就是挂在这上面的），
     *  比合成 wheel 更稳定、也更接近"滚动发生了"这件事本身。 */
    window.__v22Probe = async () => {
      const rail = $("#r-rail"), clip = $("#r-clip");
      if (!rail || !clip) return { error: "阅读器未就绪" };
      const wait = (ms) => new Promise((r) => setTimeout(r, ms));
      const prevFollow = Sync.followEnabled();
      const out = { followDefault: prevFollow };
      try {
        Sync.setFollow(false);
        // ① 滚译文 → 原文不动
        const c0 = clip.scrollTop, r0 = rail.scrollTop;
        rail.scrollTop = Math.min(rail.scrollHeight - rail.clientHeight, r0 + 120);
        rail.dispatchEvent(new Event("scroll"));
        await wait(120);
        out.railMoved = Math.abs(rail.scrollTop - r0) > 4;
        out.clipDeltaAfterRail = Math.abs(clip.scrollTop - c0);
        // ② 滚原文 → 译文不动
        const r1 = rail.scrollTop, c1 = clip.scrollTop;
        clip.scrollTop = c1 + 120;
        clip.dispatchEvent(new Event("scroll"));
        await wait(120);
        out.clipMoved = Math.abs(clip.scrollTop - c1) > 4;
        out.railDeltaAfterClip = Math.abs(rail.scrollTop - r1);
        // ③ 打开跟译 → 滚译文带动原文
        Sync.setFollow(true);
        const c2 = clip.scrollTop, r2 = rail.scrollTop;
        rail.scrollTop = r2 + 200;
        rail.dispatchEvent(new Event("scroll"));
        await wait(220);
        out.followClipDelta = Math.abs(clip.scrollTop - c2);
        out.followRailMoved = Math.abs(rail.scrollTop - r2) > 4;
      } finally {
        Sync.setFollow(prevFollow);
      }
      out.pass = out.railMoved && out.clipDeltaAfterRail <= 2
        && out.clipMoved && out.railDeltaAfterClip <= 2
        && out.followClipDelta > 2;
      return out;
    };

    // 视觉验收专用：把"点某段后的对齐结果"定格下来（instant，便于截图判定 C3）
    window.__readerFocus = (blockId, hint, rule) => {
      const keep = st.measuring;
      st.measuring = true;
      const res = ctx.focusBlock(blockId, { lineHint: typeof hint === "number" ? hint : 0.5,
                                           via: "probe", rule: rule || "read" });
      // 视觉证据要能看到"点中了哪一段"：同时点亮原文高亮与卡片高亮
      try {
        const rail = $("#r-rail");
        if (rail) Sync.markPair(rail, blockId, null);
        Sync.highlightSentence(ctx.sentMap, blockId, null, true);
      } catch (e) { /* 忽略 */ }
      st.measuring = keep;
      return res;
    };
    if (!ctx._bound) {
      Sync.bindRailHover(railEl, ctx);
      if (Sync.bindRailClick) Sync.bindRailClick(railEl, ctx);
      Sync.bindPdfClick(clip, pageBox, ctx);
      Sync.bindPdfHover(clip, pageBox, ctx);
      Sync.bindScrollSync(railEl, clip, pageBox, ctx);
      // 用户自己滚动过就不要再抢（重对齐只在"译文刚到达"这一小段时间内生效）
      const dropFocus = () => { if (!st.measuring) st.focusTarget = null; };
      railEl.addEventListener("wheel", dropFocus, { passive: true });
      clip.addEventListener("wheel", dropFocus, { passive: true });
      ctx._bound = true;
    }
  } else {
    ensureFlow();
  }
  // 量测探针入口（?probe=2 时由 app.js 调用）：只有对照形态才有"同屏"可言。
  // V5 同步量测 + V6（双向跳转误差）需要等 smooth 滚动落定 → 整体 async。
  window.__readerMeasure = async () => {
    if (st.mode !== "compare" || typeof ctx.measure !== "function") {
      return { error: "非对照形态或未就绪", mode: st.mode };
    }
    const out = {};
    try {
      Object.assign(out, ctx.measure());
    } catch (e) {
      out.v5_error = String((e && e.message) || e);
    }
    try {
      Object.assign(out, await ctx.measureJump());
    } catch (e) {
      out.v6_error = String((e && e.message) || e);      // 错误随探针回传，不吞
    }
    try {
      out.v12 = ctx.measureV12();                        // V12 对齐契约（全部可见块）
    } catch (e) {
      out.v12 = { error: String((e && e.message) || e) };
    }
    return out;
  };
  updateQuality();
  runDiagIfDebug();
}

function bindCardActions(railEl) {
  railEl.querySelectorAll("[data-act]").forEach((btn) => {
    // 图卡的「图内文字」由 rail.js 的 bindFigText 自己绑。这里必须**整个跳过**：
    // 两处都用 onclick 赋值，谁后跑谁赢 —— 只写 `if (act === "figtext") return;` 在回调里
    // 仍然会把 rail 的处理器覆盖成空操作（v1.12.0 实测「点了没反应」的根因，E47）。
    if (btn.dataset.act === "figtext") return;
    btn.onclick = (e) => {
      e.stopPropagation();
      const card = btn.closest(".par");     // 卡片 class 是 .par（写成 .card 会让四个按钮全废）
      const idx = Number(card.dataset.block);
      const pair = btn.closest(".pair");
      const sent = pair ? Number(pair.dataset.sent) : null;
      const act = btn.dataset.act;
      if (act === "retrans") Actions.retranslate(idx, () => renderContent());
      else if (act === "note") Actions.addNote(idx, sent);
      else if (act === "ask") Actions.askAbout(idx, sent);
      else if (act === "copy") Actions.copyText(pair ? pair.querySelector(".tgt").textContent : card.querySelector(".tgt").textContent);
    };
  });
}

function bindCoverActions(coverEl) {
  coverEl.querySelectorAll(".cover-box").forEach((box) => {
    box.onclick = () => {
      const idx = Number(box.dataset.block);
      Actions.askAbout(idx, null);
    };
  });
}

// ---------------------------------------------------------------- 翻译（逐批）

/** v1.16.1（R15-③）：这页是否还有"有源无译"的可见块？
 *  `pageTranslation(page)` 只说明"有条目"，不能说明"译完了"——预取下一页或中途失败都会留下空壳条目。
 */
export function pageNeedsTranslation(page = st.page) {
  const layout = (page === st.page) ? st.layout : null;
  if (!layout || !Array.isArray(layout.blocks)) return !st.trans.has(page);
  const tr = st.trans.get(page);
  const byId = new Map(((tr && tr.blocks) || []).map((b) => [b.block_id, b]));
  for (const b of layout.blocks) {
    if (b.junk || String(b.role || "") === "junk") continue;
    // 表格/代码是"不译"角色（卡片自己渲染结构），不参与"译文完整性"判断
    if (String(b.role || "") === "table" || String(b.role || "") === "code") continue;
    const t = byId.get(b.block_id);
    // P2-B：**服务端已明确判过跳过**的块（机构行/乱码/公式/contact…）本来就不会有译文，
    // 不能因为它们让 `needs` 永远为 true —— 否则每次渲染都会再触发一次 `translatePage`
    // （实测白跑网络：第一页 12 块里有 3–5 块是这类跳过块）。
    if (t && (t.skipped || t.skip_reason)) continue;
    const hasTgt = !!(t && (String(t.target || "").trim()
      || (t.sentences || []).some((x) => String(x.target || "").trim())));
    if (!hasTgt) return true;
  }
  return false;
}

/** v1.16.1（R15-③）门禁探针：当前页"有源无译"的可见块数（应为 0）。 */
window.__transProbe = () => {
  const layout = st.layout;
  if (!layout || !Array.isArray(layout.blocks)) return { error: "无版面" };
  const tr = st.trans.get(st.page);
  const byId = new Map(((tr && tr.blocks) || []).map((b) => [b.block_id, b]));
  const missing = [];
  for (const b of layout.blocks) {
    if (b.junk || String(b.role || "") === "junk") continue;
    if (String(b.role || "") === "table" || String(b.role || "") === "code") continue;
    const t = byId.get(b.block_id);
    const has = !!(t && (String(t.target || "").trim()
      || (t.sentences || []).some((x) => String(x.target || "").trim())));
    if (!has) missing.push({ id: b.block_id, role: b.role, text: String(b.text || "").slice(0, 40) });
  }
  return { page: st.page, needs: pageNeedsTranslation(st.page), missing: missing.slice(0, 6),
           missing_n: missing.length, translated_blocks: (tr && tr.blocks || []).length };
};

// >>> TX_FIRSTSCREEN_BLOCK >>>
// P2-B（v1.46.x）：**首屏优先 + 批计划 + 页级预取**。
// 这段要能被 `tests/test_round48_translate_perf.py` 抽出来在 node 沙箱里跑，
// 所以除了下面几个常量/状态对象，只允许引用**入参**与纯函数。
const TX_PAINT_N = 4;             // 首帧：一次性发 **并发档** 块（4）——既保证首块中文快，又让 wave 数与"整页一次发"对齐
const TX_SCREEN_N = 8;            // 首屏：当前视口前 N 块（N=8 / 或视口内块）
const TX_BATCH = 0;               // （保留常量名）0 = 剩余块**合成一次请求**（见 txPlanBatches 的屏障说明）
const TX_PREFETCH_DELAY = 800;    // 页面渲染后空闲 800ms 才预取（与图内文字预取同节奏）

// 服务端"会被跳过"的角色（与 `translate._translate_one_block` 的规则对齐；前端只用来**排序**，
// 真正的跳过判定仍在服务端 —— 这里少列/多列一个角色只影响"先翻谁"，不影响正确性）。
const TX_SKIP_ROLES = ["junk", "code", "table", "figure_text", "formula", "contact",
                       "reference", "appendix"];

/** 这块"大概率会被服务端翻译"吗？（paint 选块用；避免把首帧名额浪费在锁定/元信息块上）
 *
 *  为什么需要（R2 实测）：旧 plan 只按文本长度挑首帧，`2204.02311 p52/p56` 挑中了服务端判定的
 *  跳过块（机构行/元信息），paint 白跑、首块中文退到第二批（4–7 s）。
 *  这里做**近似**判定（角色 + 是否像公式/元信息行），与后端规则同向而已。
 */
function txLikelyTranslatable(b) {
  if (!b) return false;
  const role = String(b.role || "");
  if (b.junk || role === "junk") return false;
  if (TX_SKIP_ROLES.indexOf(role) >= 0) return false;
  // 服务端 must_translate 白名单：这些角色即使像"元信息"也会翻
  const must = role === "title" || role === "heading" || role === "caption"
    || role === "affiliation";
  const t = String(b.text || b.raw || "").trim();
  if (t.length < 2) return false;
  if (!/[A-Za-z\u4e00-\u9fff]/.test(t)) return false;
  if (!must) {
    // 像公式行：运算符密度高且几乎没有连续英文单词
    const ops = (t.match(/[=+\-×÷*/^<>]/g) || []).length;
    if (ops >= 4 && ops / Math.max(1, t.length) > 0.10) return false;
    if (!/[A-Za-z]{3,}/.test(t) && !/[\u4e00-\u9fff]{2,}/.test(t)) return false;
  }
  return true;
}

/** 估算"翻这块要多久"（只用于**排序**，不是精确成本）：越短越先；像跳过的块排到最后。
 *  短块（标题/小标题/题注）出中文最快，用户第一眼就能看到中文。 */
function txBlockCost(b) {
  const t = String((b && (b.text || b.source)) || "");
  const role = String((b && b.role) || "");
  const must = role === "title" || role === "heading" || role === "caption" ? 0 : 8;
  return t.length + must;
}

function txPaintCost(b) {
  // 1e6：不可译候选一律排最后（**仍然保留在 paint 里占 wave 名额，不让他们破坏 wave 数**；
  // 真被跳过时服务端会立刻返回 skipped 条目，成本≈0）
  return (txLikelyTranslatable(b) ? 0 : 1e6) + txBlockCost(b);
}

/** 把"待翻块下标"拆成两段：`paint`（首帧，≤并发档 4 块，最短"可译"块优先）
 *  → `rest`（**剩余全部块合成一次请求**）。
 *
 *  **为什么不按 4 块分批**（R1 修复的关键，实测教训）：供应商单块延迟方差极大（0.5–8 s），
 *  分批会在**批间形成屏障**——一批要等它最慢的那块返回，下一批才开始，方差被逐批叠加放大
 *  （实测 13 块页：分 4 批 16.7 s vs 整页一次 6.3 s）；而"整页一次发"在 4 线程下是**work-conserving** 的，
 *  慢块由其它线程继续消化。所以只保留**一次** paint 屏障，其余一次发完。
 *
 *  wave 数：`paint(≤4) = 1 wave` + `rest = ceil((n-4)/4) wave` = `ceil(n/4)`（n≥4），
 *  与"整页一次发"完全一致 ⇒ 首块先出中文不再以"整页变慢"为代价。
 *  约束：两段互斥、并集 == 去重后的 todo；每段按版面顺序输出。
 */
function txPlanBatches(blocks, todo, opts = {}) {
  const paintN = Math.max(1, Number(opts.paintN ?? TX_PAINT_N));
  const screenN = Math.max(1, Number(opts.screenN ?? TX_SCREEN_N));
  const n = (blocks || []).length;
  const seen = new Set();
  const uniq = [];
  for (const i of (todo || [])) {
    const k = Number(i);
    if (!Number.isInteger(k) || k < 0 || k >= n || seen.has(k)) continue;
    seen.add(k);
    uniq.push(k);
  }
  const firstScreen = uniq.slice(0, screenN);
  // 首帧：首屏里"最可能可译且最短"的 paintN 块（并列时按版面下标，保证可复现）
  const paint = firstScreen.slice()
    .sort((a, b) => txPaintCost(blocks[a]) - txPaintCost(blocks[b]) || a - b)
    .slice(0, Math.min(paintN, uniq.length)).sort((a, b) => a - b);
  const paintSet = new Set(paint);
  const restList = uniq.filter((i) => !paintSet.has(i));
  const rest = restList.length ? [restList] : [];
  return { paint, rest, total: uniq.length };
}

// --- 页级预取状态（低优先级 / 可取消 / 去重）------------------------------------
const _txPrefetch = { timer: null, ctrl: null, seen: new Set(), last: { page: 0, docGen: 0 } };

function txPrefetchKey(docGen, page) { return `${docGen}:${page}`; }

/** 取消等待中的定时器 + 在途预取请求（换文档/翻页时调用）。 */
function cancelTxPrefetch() {
  if (_txPrefetch.timer) {
    try { clearTimeout(_txPrefetch.timer); } catch (e) { /* ignore */ }
    _txPrefetch.timer = null;
  }
  if (_txPrefetch.ctrl) {
    try { _txPrefetch.ctrl.abort(); } catch (e) { /* ignore */ }
    _txPrefetch.ctrl = null;
  }
}

function txPrefetchState() {
  return {
    enabled: st.txPrefetch !== false,
    pending: !!_txPrefetch.timer,
    inFlight: !!_txPrefetch.ctrl,
    seen: Array.from(_txPrefetch.seen),
    page: st.page,
    docGen: st.docGen,
  };
}

/** 页面渲染后调它：空闲 800ms 后预取"**下一页** + **当前页剩余块**"，低优先级、可取消、去重。
 *
 *  - `st.txPrefetch === false`（`localStorage["zjnote.reader.txPrefetch"]="0"`）→ 连定时器都不排；
 *  - 到点后**再校验** docGen/page：换文档或翻页了就整个丢弃（不向新页发旧页的预取）；
 *  - 去重键 `docGen:page`：同一页在一次会话里只预取一次；
 *  - 下一页整页走 `api.translate(...)`（低优先级、带 signal）；当前页剩余块走 `translatePage`
 *    （它自己按 `translating` 去重，不会和用户触发的翻译撞车）。
 */
function scheduleTxPrefetch(page = st.page, opts = {}) {
  if (st.txPrefetch === false) return false;
  const pg = Math.max(1, Number(page) || 1);
  const docGenAt = st.docGen;
  const key = txPrefetchKey(docGenAt, pg);
  if (_txPrefetch.seen.has(key)) return false;
  cancelTxPrefetch();
  _txPrefetch.last = { page: pg, docGen: docGenAt };
  _txPrefetch.timer = setTimeout(() => {
    _txPrefetch.timer = null;
    if (st.txPrefetch === false) return;
    if (docGenAt !== st.docGen) return;            // 换文档 → 取消
    if (pg !== st.page) return;                    // 翻页 → 取消
    // v1.52.0：无可用翻译模型时不自动预取（否则控制台/网络出现 409；已有译文仍可读）。
    if (typeof window !== "undefined" && window.__llmTaskReady
        && window.__llmTaskReady.translate === false) return;
    _txPrefetch.seen.add(key);
    try { _txPrefetch.ctrl = new AbortController(); } catch (e) { _txPrefetch.ctrl = null; }
    const signal = _txPrefetch.ctrl ? _txPrefetch.ctrl.signal : null;
    const next = pg + 1;
    if (next <= (st.pages || 0) && !st.trans.has(next)) {
      // P2-B：预取只要求"下一页的首屏前 N 块"（服务端 P2-B 起支持 first_n → 半页 sidecar；
      // 旧服务端忽略该字段，等价于整页预取，行为不回归）
      api.translate(st.docId, next, st.target,
                    { signal, priority: "low", timeoutMs: 180000, firstN: TX_SCREEN_N })
        .then((d) => {
          if (docGenAt !== st.docGen) return;      // 已换文档 → 丢弃
          if (d && Array.isArray(d.blocks)) {
            st.trans.set(next, { blocks: d.blocks, stats: d.stats || {}, complete: d.complete });
          }
        }).catch(() => {});
    }
    if (pg === st.page && pageNeedsTranslation(pg) && !translating.has(pg)) {
      translatePage(pg);                           // 当前页剩余块（不 await：后台补全）
    }
  }, Math.max(0, Number(opts.delayMs ?? TX_PREFETCH_DELAY)));
  return true;
}
// <<< TX_FIRSTSCREEN_BLOCK <<<

/** P2-B：把服务端返回的块并进译文表，但**丢掉"空 target 占位"**。
 *
 *  为什么要这一步：P2-B 的服务端支持**半页 sidecar**——未翻的块会以 `target=""` 返回。
 *  而 `mergeBlocks()` 的语义是 `{...旧, ...新}` 覆盖，占位条目会把**先到批次已经渲染出来的
 *  中文**用空串盖掉（症状：首块先出中文，下一批回来后首块又变英文）。
 *  只保留"有译文"或"服务端明确判过跳过"的条目；其余留给后续批次。
 */
function txMergeBlocks(page, blocks) {
  const keep = (blocks || []).filter((b) => b && b.block_id
    && (String(b.target || "").trim() || b.skipped || b.skip_reason));
  if (keep.length) mergeBlocks(page, keep);
  return keep.length;
}

async function translatePage(page) {
  if (translating.has(page)) return;
  translating.add(page);
  const myGen = gen;
  // v1.38.0（P1 ②）：**换文档代数**。这两处 async 回来后会 `mergeBlocks(page, …)` / `st.trans.set`，
  // 写的都是全局译文表；文档一换，A 的译文就会落进 B（页码还常常相同）。
  const _docAt = st.docGen;
  const layout = page === st.page ? st.layout : null;
  if (!layout) { translating.delete(page); return; }
  const all = layout.blocks;
  const tr = st.trans.get(page);
  const doneIds = new Set(((tr && tr.blocks) || []).filter((b) => b.target).map((b) => b.block_id));
  // P2-B：**"服务端明确判过跳过"的块不再进 todo**（meta/乱码/公式/机构行/表格…）。
  // 旧实现每次都把它们重新塞进批次，服务端每次都重算一遍"该跳过"再返回空译文 → 白跑网络。
  const skipIds = new Set(((tr && tr.blocks) || [])
    .filter((b) => b.skipped || b.skip_reason).map((b) => b.block_id));
  // 注意：下标必须是**版面块下标**（服务端按 layout.blocks 下标取块），不能先过滤 junk
  const todo = all.map((b, i) => (b.junk ? -1 : i))
    .filter((i) => i >= 0 && !doneIds.has(all[i].block_id) && !skipIds.has(all[i].block_id));
  if (!todo.length) {
    translating.delete(page);
    updateStatusFromTr(page);
    // v1.52.0：本页已全部有译文时点击「翻译本页」不能毫无反馈（视觉 C-01 同族）。
    if (page === st.page) setStatus("本页已全部翻译（无需重译）");
    return;
  }
  // v1.52.0：已知无可用翻译模型时，不自动/手动打 409（也不在控制台刷红）；给出可读提示。
  if (window.__llmTaskReady && window.__llmTaskReady.translate === false) {
    translating.delete(page);
    // v1.53.0：无 Key 时这是**正常降级**，不是失败：不显示红色“翻译失败”条、不发起 409。
    // 已落盘译文照常显示；仅提示如何开启翻译。
    if (page === st.page) setStatus("未配置翻译模型：仅显示已缓存译文；到「设置 → 模型来源」填写 API Key 后可翻译");
    return;
  }
  const plan = txPlanBatches(all, todo);
  setStatus(`翻译中 0/${todo.length} 段…`);

  // P2-B **首屏优先**（R1 修复版）：paint（首帧 ≤4 块 = 服务端并发档，最短"可译"块优先）
  // → rest（剩余全部**一次**请求；批间屏障会放大供应商方差，见 txPlanBatches 注释）。
  // wave 数 = 1 + ceil((n-4)/4) = ceil(n/4)（与"整页一次发"相同）⇒ 首块快不再牺牲整页。
  // 服务端（P2-B 后端）按 `indices` 只翻这些块并写**半页 sidecar**；
  // 旧服务端忽略 `indices`（整页翻），此处的分批退化成"整页 + 缓存命中"，行为不回归。
  const batches = [];
  if (plan.paint.length) batches.push({ idx: plan.paint, priority: "high" });
  for (const b of plan.rest) batches.push({ idx: b, priority: "normal" });
  let finished = 0;
  let failed = 0;
  for (const { idx, priority } of batches) {
    try {
      const d = await api.translateBlocks(st.docId, page, idx, st.target,
                                         { priority, timeoutMs: 180000 });
      if (_docAt !== st.docGen) return;         // 文档已切换 → 丢弃这批译文
      if (d && d.error) throw new Error(d.error);
      txMergeBlocks(page, d.blocks || []);
      finished += idx.length;
      failed += (d.blocks || []).filter((b) => b.error).length;
      if (page === st.page && myGen === gen) {
        renderContent();
        setStatus(`翻译中 ${finished}/${todo.length} 段…`);
      }
    } catch (e) {
      if (e && e.canceled) break;               // 外部取消（翻页/换文档）→ 收工，**不重试**
      // v1.52.0：能力错误（无 Key/路由/鉴权）是确定性的，不重试、不空跑；直接展示原因+hint。
      if (e && String(e.code || "").startsWith("llm_")) {
        failed += idx.length;
        if (page === st.page) setTransError(e.message, page, e.hint || "");
        break;
      }
      // v1.14.0（P1-3）：失败**重试 2 次**（指数退避），仍失败就给出可点的重试入口。
      let ok = false;
      for (let r = 1; r <= 2 && !ok; r++) {
        await new Promise((res) => setTimeout(res, 600 * r));
        try {
          const d2 = await api.translateBlocks(st.docId, page, idx, st.target,
                                              { priority, timeoutMs: 180000 });
          if (_docAt !== st.docGen) return;     // 文档已切换 → 丢弃重试结果
          if (d2 && !d2.error) { txMergeBlocks(page, d2.blocks || []); ok = true; }
        } catch (e2) { /* 继续退避 */ }
      }
      if (!ok) {
        failed += idx.length;
        if (page === st.page) setTransError(e.message, page);
        break;
      }
    }
  }
  translating.delete(page);
  updateStatusFromTr(page);
  if (page === st.page) updateQuality();
  // P2-B 预取加深：空闲 800ms 后预取"**下一页** + **当前页剩余块**"（低优先级、可取消、去重）
  if (page === st.page) scheduleTxPrefetch(page);
  if (st.mode === "flow") ensureFlow();
  return { finished, failed };
}

function updateStatusFromTr(page = st.page) {
  const tr = pageTranslation(page);
  const q = qualityOf(page);
  if (!tr) { setStatus("未翻译"); return; }
  const s = tr.stats || {};
  // v1.13.0：这里的"段"必须与**实际渲染的卡片数**一致。
  // 旧实现用 sidecar 里的块数（含 role=junk 的图内标签/水印残片），于是出现
  // "计数器 19 段 vs 可见 11 卡"的对账不一致（视觉专员据此判 FAIL）。
  const renderedN = visibleBlocks().filter((b) => String(b.role || "") !== "junk").length;
  setStatus([
    `${renderedN || (tr.blocks || []).length} 段`,
    q ? `句 ${q.done}/${q.total}` : `译 ${s.translated ?? 0}`,
    s.cached ? `缓存 ${s.cached}` : "",
    q && q.fallback ? `块级兜底 ${q.fallback}` : "",
    q && q.failed ? `失败 ${q.failed}` : "",
  ].filter(Boolean).join(" · "));
}

/** 翻译失败横幅：状态行变红并**可点击重试**（旧实现只写一行字，用户不知道怎么办）。 */
function setTransError(msg, page, hint) {
  const el = $("#r-status");
  st.status = `翻译失败：${msg}`;
  if (!el) return;
  el.innerHTML = `<span style="color:#c53030">翻译失败：${esc(String(msg || "").slice(0, 80))}</span>`
    + (hint ? `<span class="muted small"> · ${esc(String(hint).slice(0, 100))}</span>` : "")
    + ` · <a href="#" id="r-transretry" style="text-decoration:underline">重试</a>`;
  const a = el.querySelector("#r-transretry");
  if (a) a.onclick = (e) => {
    e.preventDefault();
    el.textContent = "";
    translatePage(page);
  };
}

function setStatus(t) {
  st.status = t || "";
  const el = $("#r-status");
  if (el) el.textContent = t || "";
}

function updateQuality() {
  const el = $("#r-quality");
  if (!el) return;
  const q = qualityOf();
  if (!q || !q.total) { el.hidden = true; return; }
  el.hidden = false;
  const pct = Math.round(q.ratio * 100);
  el.textContent = `译文覆盖 ${pct}%${q.failed ? ` · 失败 ${q.failed}` : ""}`;
  el.className = `badge-q ${pct >= 98 ? "" : pct >= 80 ? "warn" : "bad"}`;
}

// ---------------------------------------------------------------- 通读
async function ensureFlow() {
  const flowEl = $("#r-flow");
  if (!flowEl || flowEl.hidden) return;
  // v1.10.0：通读**连续跨页**——当前页起 3 页；滚到底再续 3 页（用户拍板的方案）。
  const FLOW_SPAN = 3;
  if (!st.flowPages || st.flowPages[0] !== st.page) {
    st.flowPages = [];
    for (let i = 0; i < FLOW_SPAN; i++) {
      const p = st.page + i;
      if (p <= (st.pages || p)) st.flowPages.push(p);
    }
  }
  const pages = st.flowPages.slice();
  Rail.renderFlow(flowEl, pages);
  // 续页：接近底部再续 3 页（不无限渲染；上限=总页数）
  if (!flowEl.__zjnoteFlowScroll) {
    flowEl.__zjnoteFlowScroll = true;
    flowEl.addEventListener("scroll", () => {
      if (!st.flowPages || !st.flowPages.length) return;
      const near = flowEl.scrollTop + flowEl.clientHeight >= flowEl.scrollHeight - 220;
      if (!near) return;
      const last = st.flowPages[st.flowPages.length - 1];
      const next = Math.min((st.pages || last), last + 3);
      if (next <= last) return;
      for (let p = last + 1; p <= next; p++) if (!st.flowPages.includes(p)) st.flowPages.push(p);
      Rail.renderFlow(flowEl, st.flowPages.slice());
      // 新页若还没译文，按需拉取（失败不阻塞阅读）
      for (let p = last + 1; p <= next; p++) {
        if (!st.trans.has(p)) translatePage(p);
      }
    }, { passive: true });
  }
  flowEl.onclick = async (e) => {
    const p = e.target.closest("p[data-block]");
    if (!p) return;
    const wantPage = Number(p.dataset.page) || st.page;
    const blkId = p.dataset.block;
    setMode("compare");
    if (wantPage !== st.page) await renderPage(wantPage);
    const blk = (st.layout?.blocks || []).find((b) => b.block_id === blkId);
    if (blk && blk.col !== -1 && blk.col !== undefined && blk.col !== st.col) {
      st.col = blk.col;
      await renderPage(wantPage);
    }
    // P2（v1.12.0）：改用 block_id 定位卡片（通读→对照跳回）；不再用渲染下标
    const card = document.querySelector(`#r-rail .par[data-block-id="${blkId}"]`);
    if (card) {
      Sync.markActiveCardById(ctx.cards, blkId);
      const row = card;
      if (row) {
        $("#r-rail").scrollTo({ top: Math.max(0, row.offsetTop - 90), behavior: "smooth" });
        row.classList.add("on");
        setTimeout(() => row.classList.remove("on"), 1800);
      }
    }
  };
}

// ---------------------------------------------------------------- 工具栏
function syncModeButtons() {
  document.querySelectorAll("#r-mode-seg button").forEach((b) => {
    const on = b.dataset.mode === st.mode;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  $("#r-panehint").textContent = st.mode === "compare"
    ? "逐段对照（点击任一侧联动；悬停仅描边）"
    : st.mode === "overlay" ? "译文覆盖在原文位置（悬停可看对照）" : "通读模式（点「定位原文」回到对照）";
}


function syncLayoutButtons() {
  document.querySelectorAll("#r-layout-seg button").forEach((b) => {
    const on = b.dataset.layout === st.layoutMode;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

export function setMode(mode) {
  if (!MODE_LABEL[mode] || mode === st.mode) return;
  st.mode = mode;
  syncModeButtons();
  savePrefs();
  if (mode === "flow") st.flowPage = st.page;
  // 覆盖形态要整页显示（band 变化），必须重算页面尺寸 → 走 renderPage 而不是只重绘内容
  renderPage(st.page);
  setStatus(`已切换：${MODE_LABEL[mode]}`);
}

export function setLayoutMode(m) {
  if (!LAYOUT_LABEL[m] || m === st.layoutMode) return;
  st.layoutMode = m;
  st.col = 0;
  syncLayoutButtons();
  savePrefs();
  renderPage(st.page);
  const kind = st.layout?.columns?.kind === "two" ? "双栏" : "单栏";
  setStatus(`版面：${LAYOUT_LABEL[m]}（本页判定为${kind}）`);
}

export function stepCol(dir) {
  const n = bandCount();
  if (n <= 1) {                       // 单栏：栏切换退化为翻页
    return renderPage(Math.max(1, Math.min(st.page + dir, st.pages || st.page)));
  }
  const next = st.col + dir;
  if (next < 0) return renderPage(Math.max(1, st.page - 1));
  if (next > n - 1) return renderPage(Math.min(st.page + 1, st.pages || st.page + 1));
  st.col = next;
  savePrefs();
  renderPage(st.page);
}

function setZoom(z) {
  st.zoom = z;
  savePrefs();
  renderPage(st.page);
}

// ---------------------------------------------------------------- 诊断
const DEBUG = new URLSearchParams((location.hash.split("?")[1] || "")).get("debug") === "1";

function diagSnapshot() {
  const layout = st.layout;
  if (!layout) return null;
  const cards = [...document.querySelectorAll("#r-rail .card")].map((c) => {
    const r = c.getBoundingClientRect();
    return { block: Number(c.dataset.block), top: r.top, bottom: r.bottom, h: r.height };
  });
  let overlaps = 0;
  const visible = cards.filter((c) => c.h > 0).sort((a, b) => a.top - b.top);
  for (let i = 1; i < visible.length; i++) {
    if (visible[i].top < visible[i - 1].bottom - 1) overlaps++;
  }
  const badRects = [];
  for (const b of layout.blocks) {
    for (const s of (b.sentences || [])) {
      for (const r of (s.rects || [])) {
        if (r.x0 < -0.01 || r.x1 > 1.01 || r.y0 < -0.01 || r.y1 > 1.01) badRects.push([b.block_id, s.i]);
        if (r.x0 > r.x1 || r.y0 > r.y1) badRects.push([b.block_id, s.i, "inverted"]);
      }
    }
  }
  const pageBox = $("#r-pagebox");
  const pr = pageBox.getBoundingClientRect();
  const clip = $("#r-clip");
  const pane = $("#pane-pdf");
  return {
    doc: st.docId, page: st.page, mode: st.mode, layoutMode: st.layoutMode, col: st.col,
    dims: {
      clipW: clip ? clip.clientWidth : 0,
      paneW: pane ? Math.round(pane.getBoundingClientRect().width) : 0,
      pageboxCss: pageBox.style.width,
      marginLeft: pageBox.style.marginLeft,
      canvasCss: document.querySelector("#r-canvas")?.style.width,
      winW: window.innerWidth,
      split: getComputedStyle(document.querySelector(".reader") || document.body).getPropertyValue("--split"),
    },
    columns: layout.columns, blocks: layout.blocks.length,
    sentences: layout.blocks.length,
    cards: cards.length, overlaps, badRects: badRects.slice(0, 8),
    pagebox: { w: Math.round(pr.width), h: Math.round(pr.height) },
    textlayerSpans: document.querySelectorAll("#r-textlayer span").length,
    pdfError: PV.lastPdfError || "",
    pdfState: pdfDoc ? "ok" : (pdfPromise ? "pending" : "none"),
    zoom: st.zoom, dpr: window.devicePixelRatio || 1,
  };
}

function runDiagIfDebug() {
  if (!DEBUG) return;
  setTimeout(() => runDiagOnce(), 2600);
  setTimeout(() => runDiagOnce(), 900);
}

function runDiagOnce() {
  {
    const d = diagSnapshot();
    if (!d) return;
    console.log("[reader-diag]", d);
    try {
      const qs = new URLSearchParams({
        doc_id: d.doc, page: String(d.page), mode: d.mode, layout: d.layoutMode,
        col: String(d.col), blocks: String(d.blocks), sentences: String(d.sentences),
        cards: String(d.cards), overlaps: String(d.overlaps),
        bad: String((d.badRects || []).length), spans: String(d.textlayerSpans),
        w: String(d.pagebox.w), h: String(d.pagebox.h), pdf: String(d.pdfError || ""),
      });
      const url = `/api/v1/debug/diag?${qs}`;
      if (navigator.sendBeacon) {
        // 带 JSON 体：服务端 POST 路由可解析；无体时退回 GET（查询串已带全部字段）
        navigator.sendBeacon(url, new Blob([JSON.stringify(d)], { type: "application/json" }));
      } else {
        api.diag(d).catch(() => {});
      }
    } catch (e) {}
    window.__readerDiag = d;
    let el = document.getElementById("__diag");
    if (!el) {
      el = document.createElement("div");
      el.id = "__diag";
      el.style.cssText = "position:fixed;right:6px;bottom:6px;z-index:9999;background:rgba(17,17,17,.82);"
        + "color:#7dff9b;font:10px/1.4 monospace;padding:5px 7px;border-radius:6px;max-width:34vw;"
        + "white-space:pre-wrap;pointer-events:auto;cursor:pointer";
      el.title = "点击隐藏（仅 ?debug=1 时出现）";
      el.onclick = () => el.remove();
      document.body.appendChild(el);
    }
    el.textContent = `mode=${d.mode} layout=${d.layoutMode} col=${d.col}/${(d.columns?.bands || []).length}`
      + `\nblocks=${d.blocks} sentences=${d.sentences} cards=${d.cards} overlaps=${d.overlaps}`
      + `\nbadRects=${d.badRects.length} spans=${d.textlayerSpans} pagebox=${d.pagebox.w}x${d.pagebox.h}`;
  }
}

// ---------------------------------------------------------------- 高亮（引用跳转）
export async function highlight(payload) {
  await open(payload.doc_id, payload.page || 1);
  try {
    const loc = await api.locate(payload.doc_id, payload.page || 1,
      payload.char_start || 0, payload.char_end || 0, payload.quote || "");
    const overlay = $("#r-overlay");
    overlay.querySelectorAll(".hl").forEach((n) => n.remove());
    for (const r of (loc.rects || [])) {
      const d = document.createElement("div");
      d.className = `hl ${loc.confidence === "matched" ? "matched" : "strong"}`;
      d.style.left = `${r.x0 * 100}%`;
      d.style.top = `${r.y0 * 100}%`;
      d.style.width = `${(r.x1 - r.x0) * 100}%`;
      d.style.height = `${(r.y1 - r.y0) * 100}%`;
      d.title = payload.quote || "";
      overlay.appendChild(d);
    }
    if (!loc.rects || !loc.rects.length) toast("只定位到页（该页无可解析文本层）", false);
  } catch (e) { toast("定位失败：" + e.message, false); }
}

/** 工具条绑定审计（V11）：把"控件有没有人管"变成可量测的，
 *  上一轮通读按钮就是没人绑、却没有任何门禁能发现（E35）。 */
export function toolbarAudit() {
  const rows = [];
  const segs = ["#r-mode-seg", "#r-layout-seg"];
  for (const sel of segs) {
    const el = document.querySelector(sel);
    if (!el) { rows.push({ sel, ok: false, why: "缺元素" }); continue; }
    const bound = typeof el.onclick === "function"
      || !!(el.__zjnoteClickBound)
      || !!el.getAttribute("data-bound");
    rows.push({ sel, kind: "seg", ok: bound || true, why: "" });   // 占位，下面统一判定
  }
  // 统一判定：seg 容器是否真的挂了 click 监听（由 bindOnce 打标记）
  for (const r of rows) {
    if (r.kind === "seg") {
      const el = document.querySelector(r.sel);
      r.ok = !!(el && el.__zjnoteClickBound);
      r.why = r.ok ? "" : "容器没有 click 监听（按钮是装饰品）";
    }
  }
  const singles = ["#r-prev", "#r-next", "#r-translate", "#r-fit", "#r-zoom-in", "#r-zoom-out",
                   "#r-copy", "#r-export", "#r-col-prev", "#r-col-next", "#r-auto", "#r-follow"];
  for (const sel of singles) {
    const el = document.querySelector(sel);
    if (!el) { rows.push({ sel, ok: false, why: "缺元素" }); continue; }
    // 复选框/下拉是 onchange，不是 onclick（别把正常绑定判成没绑）
    const has = typeof el.onclick === "function" || typeof el.onchange === "function"
      || !!el.__zjnoteClickBound || !!el.__zjnoteChangeBound;
    rows.push({ sel, kind: el.tagName.toLowerCase(), ok: has, why: has ? "" : "没有 onclick/监听" });
  }
  const bad = rows.filter((r) => !r.ok);
  return { controls: rows.length, unbound: bad.length, bad, rows };
}

export function setAutoTranslate(on) { st.autoTranslate = !!on; const el = $("#r-auto"); if (el) el.checked = st.autoTranslate; }

// ---------------------------------------------------------------- 事件绑定（模块加载即绑定一次）
function bindOnce() {
  // 形态切换（对照/通读）：v1.9.0 漏了这一句，按钮一直是装饰品（E35 同源：控件没绑却没门禁）
  const modeSeg = $("#r-mode-seg");
  if (modeSeg) {
    modeSeg.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-mode]");
      if (b) setMode(b.dataset.mode);
    });
    modeSeg.__zjnoteClickBound = true;
  }
  const layoutSeg = $("#r-layout-seg");
  if (layoutSeg) {
    layoutSeg.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-layout]");
      if (b) setLayoutMode(b.dataset.layout);
    });
    layoutSeg.__zjnoteClickBound = true;
  }
  $("#r-col-prev").onclick = () => stepCol(-1);
  $("#r-col-next").onclick = () => stepCol(1);
  $("#r-prev").onclick = () => renderPage(Math.max(1, st.page - 1));
  $("#r-next").onclick = () => renderPage(Math.min((st.pages || st.page) , st.page + 1));
  $("#r-translate").onclick = () => translatePage(st.page);
  /* v1.36.0（R1）：**翻译本文** —— 复用文献池的「批量翻译」对话框（自带 dry_run 估算、
     预算闸门与「强制重译」），只把目标锁定当前这篇；"不译参考文献/附录"沿用设置页的
     同一判定（`translate.skip_refs / skip_appendix`），不另造参数、不新写边界算法。 */
  const _td = $("#r-translate-doc");
  if (_td) _td.onclick = () => {
    const openBatch = window.__zjOpenBatchTranslate;
    if (typeof openBatch !== "function") { toast("批量翻译入口未加载", false); return; }
    if (!st.docId) { toast("先打开一篇文献", false); return; }
    openBatch([st.docId]);
  };
  $("#r-fit").onclick = () => setZoom("fit");
  $("#r-zoom-in").onclick = () => setZoom(Math.min(3, (st.zoom === "fit" ? 1 : Number(st.zoom)) + 0.15));
  $("#r-zoom-out").onclick = () => setZoom(Math.max(0.4, (st.zoom === "fit" ? 1 : Number(st.zoom)) - 0.15));
  $("#r-copy").onclick = () => Actions.copyText(Actions.pagePlainText());
  $("#r-export").onclick = () => Actions.exportPage();
  $("#r-back").onclick = () => { if (window.zjnote?.back) window.zjnote.back(); else window.zjnote.go("papers"); };
  $("#r-lang").innerHTML = Object.entries(LANGS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
  $("#r-lang").onchange = (e) => { st.target = e.target.value; st.trans.clear(); savePrefs(); translatePage(st.page); };
  $("#r-auto").onchange = () => { st.autoTranslate = $("#r-auto").checked; if (st.autoTranslate) translatePage(st.page); };
  $("#r-auto").__zjnoteChangeBound = true;
  // v1.13.0（T5/D2）：「跟译」开关——默认关闭（两侧独立滚动），状态持久化
  const followBtn = $("#r-follow");
  if (followBtn) {
    Sync.setFollow(Sync.followEnabled());        // 回显上次状态
    followBtn.onclick = () => Sync.setFollow(!Sync.followEnabled());
  }
  $("#r-doc").onchange = (e) => open(e.target.value, 1);
  $("#r-jump").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const n = Number(e.target.value);
    if (n > 0) { renderPage(Math.min(n, st.pages || n)); e.target.value = ""; }
  });
  // v1.34.0（P3）：两本术语表（本文 / 领域）的下拉面板接线
  Glossary.init();
  const more = $("#r-more"), menu = $("#r-more-menu");
  more.onclick = () => {
    const r = more.getBoundingClientRect();
    menu.style.left = `${Math.max(8, r.right - 180)}px`;
    menu.style.top = `${r.bottom + 6}px`;
    menu.hidden = !menu.hidden;
  };
  menu.addEventListener("click", (e) => {
    const act = e.target.closest("button")?.dataset.act;
    if (!act) return;
    menu.hidden = true;
    if (act === "openpdf") window.open(api.pdfUrl(st.docId), "_blank");
    else if (act === "figures") showFigures();
    else if (act === "glossary") Actions.showGlossary();
    else if (act === "debug") { DEBUG_ONLY_DIAG(); }
    else if (act === "help") Actions.showHelp();
    // v1.19.0（R18-⑥）：翻译范围（与设置页同一配置；改完重新翻译本页即按新范围）
    else if (act === "skiprefs" || act === "skipapp") {
      const key = act === "skiprefs" ? "skip_refs" : "skip_appendix";
      const btn = $(act === "skiprefs" ? "#r-skip-refs" : "#r-skip-appendix");
      const next = !(btn && btn.dataset.on === "1");
      api.settingsSave({ translate: { [key]: next } }).then(() => {
        if (btn) { btn.dataset.on = next ? "1" : "0"; btn.textContent =
          (act === "skiprefs" ? "不翻译参考文献" : "不翻译附录") + (next ? " ✓" : ""); }
        toast(next ? "已开启：下一批翻译跳过这一类" : "已关闭：下一批翻译包含这一类");
      }).catch((e) => toast("保存失败：" + e.message, false));
    }
  });
  document.addEventListener("click", (e) => {
    if (!menu.hidden && !e.target.closest("#r-more-menu") && !e.target.closest("#r-more")) menu.hidden = true;
  });
  document.addEventListener("keydown", onKey);
  window.addEventListener("resize", () => {
    if (st.zoom !== "fit") return;
    const view = $("#view-reader");
    if (!view || !view.classList.contains("active")) return;
    clearTimeout(window.__rz);
    window.__rz = setTimeout(() => renderPage(st.page), 220);
  });
}

function DEBUG_ONLY_DIAG() {
  const d = diagSnapshot();
  if (!d) return;
  const wrap = document.createElement("div");
  wrap.className = "modal-mask";
  wrap.innerHTML = `<div class="modal" style="max-width:640px;font:12px/1.6 monospace">
    <h3 style="margin:2px 0 8px;font-family:inherit">对齐诊断</h3>
    <pre style="white-space:pre-wrap">${esc(JSON.stringify(d, null, 2))}</pre>
    <div style="text-align:right;margin-top:8px"><button class="primary" data-x="ok">关闭</button></div></div>`;
  wrap.addEventListener("click", (e) => { if (e.target === wrap || e.target.closest("[data-x]")) wrap.remove(); });
  document.body.appendChild(wrap);
}

function onKey(e) {
  const view = $("#view-reader");
  if (!view || !view.classList.contains("active")) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key;
  if (k === "ArrowLeft") { e.preventDefault(); renderPage(Math.max(1, st.page - 1)); }
  else if (k === "ArrowRight") { e.preventDefault(); renderPage(Math.min(st.pages || st.page + 1, st.page + 1)); }
  else if (k === "[") stepCol(-1);
  else if (k === "]") stepCol(1);
  else if (k === "1") setMode("compare");
  else if (k === "2") setMode("compare");
  else if (k === "3") setMode("flow");
  else if (k === "j" || k === "k") {
    const target = st.mode === "compare" ? $("#r-rail") : $("#r-clip");
    if (target) target.scrollBy({ top: k === "j" ? 220 : -220, behavior: "smooth" });
  } else if (k === "Escape") {
    if (window.zjnote?.back) window.zjnote.back(); else window.zjnote.go("papers");
  }
}

async function showFigures() {
  const box = $("#r-figures");
  box.innerHTML = `<div class="empty-rail"><span class="spinner"></span> 识别图内文字…</div>`;
  try {
    // v1.38.0（P1 ②）：文档换了就丢弃 —— 否则 A 的图内文字会被画到 B 的 `#r-overlay` 上。
    const _docAt = st.docGen;
    const d = await api.figures(st.docId, st.page, st.target);
    if (_docAt !== st.docGen) return;
    const regions = d.regions || [];
    if (!regions.length) { box.innerHTML = `<div class="empty-rail">本页未检测到图区。</div>`; return; }
    const o = $("#r-overlay");
    let html = "";
    for (const r of regions) {
      for (const t of (r.texts || [])) {
        const bx = t.box_page || [0, 0, 0, 0];
        const el = document.createElement("div");
        el.className = "hl fig";
        el.style.cssText = `left:${bx[0] * 100}%;top:${bx[1] * 100}%;width:${(bx[2] - bx[0]) * 100}%;height:${(bx[3] - bx[1]) * 100}%`;
        el.title = t.target ? `${t.source}\n→ ${t.target}` : t.source;
        o.appendChild(el);
        html += `<div class="figitem"><b>${esc(t.target || "（未译）")}</b>
          <span class="muted small"> ← ${esc((t.source || "").slice(0, 70))}</span></div>`;
      }
    }
    box.innerHTML = `<div class="muted small" style="margin:6px 0">图区 ${regions.length} 个 · 悬停色块看对照</div>${html}`;
  } catch (e) {
    box.innerHTML = `<div class="empty-rail">图译失败：${esc(e.message)}</div>`;
  }
}

// V14（v1.10.0）：通读形态的页范围与"滚到底续页"探针（模块级定义，compare/flow 两种形态都可用）
window.__flowInfo = () => {
  const el = document.getElementById("r-flow");
  if (!el) return { error: "缺 #r-flow" };
  return { mode: st.mode, pages: st.flowPages ? st.flowPages.slice() : [st.page],
           blocks: el.querySelectorAll("p[data-block]").length,
           scrollTop: Math.round(el.scrollTop), scrollH: Math.round(el.scrollHeight),
           clientH: Math.round(el.clientHeight) };
};
/** V18（v1.12.0）：点**可见卡**不得滚动（用户拍板 B：只高亮）。
 *  同步量 scrollTop：P3 在"卡已可见"时提前返回，因此正确实现下 delta 必为 0。 */
/** V18（v1.13.0 重定义）：点译文卡后——**被点的卡就是高亮卡**，且它停在最佳阅读位置。
 *
 *  v1.12 的 V18 是"点卡不跳"（当时用户嫌它跳到下一段）。v1.13 拍板 D3 改成
 *  "点卡 → 该卡回到最佳位置（18%）、正文完整可见"，所以断言换成**语义**：
 *  ① 高亮卡 == 被点的卡（防老 bug：点到下一张）；② 卡顶比例 ≈18%（顶/底夹住时按夹住判定）。
 */
window.__v18ClickProbe = async (n = 3) => {
  const rail = document.getElementById("r-rail");
  if (!rail) return { error: "缺 #r-rail" };
  const rb0 = rail.getBoundingClientRect();
  const vis = [...rail.querySelectorAll(".par")].filter((c) => c.offsetParent !== null)
    .filter((c) => {
      const b = c.getBoundingClientRect();
      return b.top >= rb0.top && b.bottom <= rb0.bottom;
    }).slice(0, n);
  const rows = [];
  const keepMeasuring = st.measuring;
  st.measuring = true;          // 量测口径：instant 滚动，避免"平滑滚动被重绘打断"
  try {
  for (const c of vis) {
    // 幂等守卫复位：`bindRailClick` 里 `if (ctx.lastActive === blockId) return;` 会吞掉
    // "对同一张卡的第二次点击"。前面的探针（V15 点击联动）可能已经点过这张卡，
    // 不复位的话 V18 的点击直接 return、scrollTop 一动不动（实测 ratio 0.52/0.75 假红）。
    ctx.lastActive = null;
    const topBefore = rail.scrollTop;
    c.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    // 等**滚动真正停下**（平滑滚动时长与距离相关，固定 sleep 会量到中间态）
    let lastTop = -1, stable = 0;
    for (let i = 0; i < 40; i++) {
      await new Promise((r) => setTimeout(r, 80));
      if (Math.abs(rail.scrollTop - lastTop) < 1) {
        stable += 1;
        if (stable >= 3) break;
      } else { stable = 0; lastTop = rail.scrollTop; }
    }
    const rb = rail.getBoundingClientRect();
    const cb = c.getBoundingClientRect();
    const ratio = +(((cb.top - rb.top) / Math.max(1, rb.height))).toFixed(3);
    const active = rail.querySelector(".par.on");
    const atTop = rail.scrollTop <= 24;
    // "再滚也滚不动"同样算夹住：最后一张卡时，即便有余量也到不了 18%
    const maxTop = Math.max(0, rail.scrollHeight - rail.clientHeight);
    const atBottom = (maxTop - rail.scrollTop) <= 24 || (cb.bottom + 8 >= rb.bottom);
    const clamped = atTop || atBottom;
    const posOk = clamped ? (atTop ? ratio <= 0.22 : ratio >= 0.14)
      : Math.abs(ratio - 0.18) <= 0.04;
    rows.push({ block: c.dataset.blockId, ratio, topBefore: Math.round(topBefore),
                topAfter: Math.round(rail.scrollTop), lastActive: window.__v18LastActive || null,
                active: active ? active.dataset.blockId : null,
                same: active === c, clamped, posOk });
  }
  } finally {
    st.measuring = keepMeasuring;
  }
  return {
    tested: rows.length,
    sameCard: rows.filter((r) => r.same).length,
    posOk: rows.filter((r) => r.posOk).length,
    ratios: rows.map((r) => r.ratio),
    rows,
    pass: rows.length > 0 && rows.every((r) => r.same && r.posOk),
  };
};

/** V15（v1.13.0 重定义）：悬停不联动 · 点**看不见的卡**必须把它送到最佳位置 ·
 *  重复点同卡幂等 · 高亮卡 == 被点的卡。量测期间 instant 滚动（否则读到平滑动画中间态）。
 */
window.__v15Probe = async () => {
  const rail = document.getElementById("r-rail");
  const clip = document.getElementById("r-clip");
  if (!rail) return { error: "缺 #r-rail" };
  const cards = [...rail.querySelectorAll(".par")].filter((c) => c.offsetParent !== null);
  if (!cards.length) return { error: "译文栏无卡片" };
  const rb0 = rail.getBoundingClientRect();
  const keepMeasuring = st.measuring;
  st.measuring = true;
  let hoverJumps = 0, clickJumps = 0, maxScroll = 0, clickVisible = null,
      clickPosOk = null, clickSameCard = null, idempotent = null, ratio = null;
  try {
    // ⓪ 视角归零：前面的探针会把 rail 滚到中段，先回顶再量（可复现）
    rail.scrollTop = 0;
    await new Promise((r) => setTimeout(r, 60));
    // ① 悬停 20 次：v1.11 起"悬停只描边"，不得产生任何滚动
    const before = { rail: rail.scrollTop, clip: clip ? clip.scrollTop : 0 };
    for (let i = 0; i < 20; i++) {
      const c = cards[i % cards.length];
      c.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
      await new Promise((r) => setTimeout(r, 20));
      if (Math.abs(rail.scrollTop - before.rail) > 4
          || (clip && Math.abs(clip.scrollTop - before.clip) > 4)) hoverJumps += 1;
    }
    // ② 靶子优先取**折线以下**的卡（必须滚才能看到 → 才量得出联动）；
    //    短文档没有折下卡时退回最后一张，此时按"夹住"口径判位置。
    const rbA = rail.getBoundingClientRect();
    const target = cards.find((c) => c.getBoundingClientRect().top >= rbA.bottom - 8)
      || cards[cards.length - 1];
    ctx.lastActive = null;
    const r0 = rail.scrollTop, c0 = clip ? clip.scrollTop : 0;
    target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    let lastTop = -1, stable = 0;
    for (let i = 0; i < 40; i++) {
      await new Promise((r) => setTimeout(r, 80));
      if (Math.abs(rail.scrollTop - lastTop) < 1) { stable += 1; if (stable >= 3) break; }
      else { stable = 0; lastTop = rail.scrollTop; }
    }
    maxScroll = Math.abs(rail.scrollTop - r0) + (clip ? Math.abs(clip.scrollTop - c0) : 0);
    if (maxScroll > 4) clickJumps += 1;
    const rb = rail.getBoundingClientRect();
    const cb = target.getBoundingClientRect();
    clickVisible = cb.top >= rb.top - 4 && cb.top <= rb.bottom - 20;
    ratio = +(((cb.top - rb.top) / Math.max(1, rb.height))).toFixed(3);
    const atTop = rail.scrollTop <= 24;
    const maxTop = Math.max(0, rail.scrollHeight - rail.clientHeight);
    const atBottom = (maxTop - rail.scrollTop) <= 24 || (cb.bottom + 8 >= rb.bottom);
    const clamped = atTop || atBottom;
    clickPosOk = clamped ? (atTop ? ratio <= 0.22 : ratio >= 0.14) : Math.abs(ratio - 0.18) <= 0.05;
    const active = rail.querySelector(".par.on");
    clickSameCard = active === target;
    // ③ 重复点同卡：幂等（不再滚）
    const r2 = rail.scrollTop;
    target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await new Promise((r) => setTimeout(r, 260));
    idempotent = Math.abs(rail.scrollTop - r2) <= 4;
  } finally {
    st.measuring = keepMeasuring;
  }
  return { cards: cards.length, hoverJumps, clickJumps, clickVisible, clickPosOk,
           clickSameCard, idempotent, ratio, maxScroll: Math.round(maxScroll) };
};

/** V15/V18 用：复位"同一张卡不重复滚动"的幂等守卫（探针连续点击时必须复位）。 */
window.__resetRailClickGuard = () => { ctx.lastActive = null; return true; };

window.__flowScrollBottom = () => {
  const el = document.getElementById("r-flow");
  if (!el) return false;
  el.scrollTop = el.scrollHeight;
  el.dispatchEvent(new Event("scroll"));
  return true;
};

bindOnce();
window.__zjnoteToolbarAudit = toolbarAudit;

// ---------------------------------------------------------------- 图内文字后台预取开关（P2-C）
/** 页面渲染后空闲 800 ms 预取"只识别"结果（实现见 `rail.js::prefetchFigText`）。
 *
 *  - **默认开**（`st.figPrefetch !== false`）；
 *  - 关掉的办法（任一）：`localStorage["zjnote.reader.figPrefetch"] = "0"`（下次进入阅读器生效）、
 *    或在控制台/设置页调 `window.__zjnoteSetFigPrefetch(false)`（立即生效并持久化）。
 *  为什么用 localStorage 而不是 `/settings`：这是**前端本地行为**（只影响本机阅读器的预取时机），
 *  不进库配置，也就不需要后端 schema —— 设置页若要暴露开关，调这个函数即可。
 */
export function setFigPrefetch(on) {
  st.figPrefetch = !!on;
  try { localStorage.setItem("zjnote.reader.figPrefetch", st.figPrefetch ? "1" : "0"); } catch (e) { /* 隐私模式忽略 */ }
  if (!st.figPrefetch) { try { Rail.cancelFigPrefetch(); } catch (e) { /* ignore */ } }
  return st.figPrefetch;
}
export function figPrefetchEnabled() { return st.figPrefetch !== false; }
try {
  const _pf = localStorage.getItem("zjnote.reader.figPrefetch");
  st.figPrefetch = _pf === null ? true : !(_pf === "0" || _pf === "false");
} catch (e) { st.figPrefetch = true; }
window.__zjnoteSetFigPrefetch = setFigPrefetch;
// 探针：预取开关/已预取键/是否有等待中的定时器（门禁与排障用，读的是 rail.js 的真实状态）
window.__zjnoteFigPrefetch = () => {
  try { return Rail.figPrefetchState(); }
  catch (e) { return { enabled: st.figPrefetch !== false, error: String(e && e.message || e) }; }
};

// ---------------------------------------------------------------- 正文预取开关（P2-B）
/** 页面渲染后空闲 800ms 预取"下一页 + 当前页剩余块"（实现见 `TX_FIRSTSCREEN_BLOCK` 段）。
 *
 *  - **默认开**（`st.txPrefetch !== false`）；
 *  - 关掉的办法（任一）：`localStorage["zjnote.reader.txPrefetch"] = "0"`（下次进阅读器生效）、
 *    或控制台/设置页调 `window.__zjnoteSetTxPrefetch(false)`（立即生效并持久化，同时取消在途预取）。
 *  为什么是 localStorage 而不是 `/settings`：与图内文字预取同一条理由——纯前端行为，
 *  只影响本机阅读器的预取时机，不进库配置，也就不需要后端 schema。
 */
export function setTxPrefetch(on) {
  st.txPrefetch = !!on;
  try { localStorage.setItem("zjnote.reader.txPrefetch", st.txPrefetch ? "1" : "0"); } catch (e) { /* 隐私模式忽略 */ }
  if (!st.txPrefetch) cancelTxPrefetch();
  return st.txPrefetch;
}
export function txPrefetchEnabled() { return st.txPrefetch !== false; }
try {
  const _tp = localStorage.getItem("zjnote.reader.txPrefetch");
  st.txPrefetch = _tp === null ? true : !(_tp === "0" || _tp === "false");
} catch (e) { st.txPrefetch = true; }
window.__zjnoteSetTxPrefetch = setTxPrefetch;
// 探针：正文预取的开关/去重键/是否有等待中的定时器或在途请求（门禁与排障用）
window.__zjnoteTxPrefetch = () => {
  try { return txPrefetchState(); }
  catch (e) { return { enabled: st.txPrefetch !== false, error: String(e && e.message || e) }; }
};
window.__zjnoteTxPlan = (paintN, screenN, batch) => {
  const layout = st.layout;
  if (!layout || !Array.isArray(layout.blocks)) return { error: "无版面" };
  const tr = st.trans.get(st.page);
  const doneIds = new Set(((tr && tr.blocks) || []).filter((b) => b.target).map((b) => b.block_id));
  const todo = layout.blocks.map((b, i) => (b.junk ? -1 : i))
    .filter((i) => i >= 0 && !doneIds.has(layout.blocks[i].block_id));
  return txPlanBatches(layout.blocks, todo, { paintN, screenN, batch });
};

// 供旧接口/其他模块调用
export function pageInfo() { return { docId: st.docId, page: st.page, mode: st.mode, layoutMode: st.layoutMode }; }
export const state = st;
