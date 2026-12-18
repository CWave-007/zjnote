// 阅读器 v2 · 数据模型与状态
// 职责：版面数据（栏结构/块/句）、命中测试、状态持久化。不做 DOM 渲染。
import { api } from "../api.js";

export const st = {
  docId: "", page: 1, pages: 0, target: "zh",
  mode: "compare",        // compare | overlay | flow
  layoutMode: "auto",     // auto | one | two
  col: 0,                 // 当前栏（双栏时 0/1）
  zoom: "fit",            // "fit" | number
  layout: null,           // {width,height,columns,blocks,lv}
  trans: new Map(),       // page -> {blocks:[{...}], stats}
  px: { w: 0, h: 0, scale: 0, band: null },
  pdfDoc: null, pdfjs: null,
  docList: [],
  flowPage: 1,            // 通读模式已加载到第几页
  autoTranslate: true,
  sentenceMode: "sentence",   // sentence=按句成对  para=只看整段译文
  // v1.38.0（P1 ②）：**换文档代数**。跨文档的异步回调（拉译文缓存、拉 PDF、预翻译下一页、
  // 图内文字）在 await 之后必须校验它 —— 否则论文 A 的响应会写进论文 B 的界面。
  // 与 index.js 的 `gen`（**渲染**代数，每次翻页都变）刻意分开：译文回填的既定行为是
  // "即使翻走也先存进 st.trans，下次进来直接用"（v1.16.1 R15-③），那种场景不该被丢弃。
  docGen: 0,
  status: "",
};

export const LANGS = { zh: "中文", en: "English", ja: "日本語", de: "Deutsch", fr: "Français", es: "Español", ru: "Русский" };

const KEY = (doc) => `zjnote.reader.${doc}`;

export function savePrefs() {
  if (!st.docId) return;
  try {
    localStorage.setItem(KEY(st.docId), JSON.stringify({
      page: st.page, mode: st.mode, layoutMode: st.layoutMode, col: st.col, zoom: st.zoom,
      target: st.target, sentenceMode: st.sentenceMode,
    }));
  } catch (e) { /* 隐私模式忽略 */ }
}

export function loadPrefs() {
  if (!st.docId) return null;
  try {
    const s = localStorage.getItem(KEY(st.docId));
    return s ? JSON.parse(s) : null;
  } catch (e) { return null; }
}

export async function ensurePdfjs() {
  if (st.pdfjs) return st.pdfjs;
  const mod = await import("/vendor/pdfjs/pdf.min.mjs");
  mod.GlobalWorkerOptions.workerSrc = "/vendor/pdfjs/pdf.worker.min.mjs";
  st.pdfjs = mod;
  return mod;
}

export async function openPdf(docId) {
  const mod = await ensurePdfjs();
  const task = mod.getDocument({ url: api.pdfUrl(docId), withCredentials: false });
  const doc = await Promise.race([
    task.promise,
    new Promise((_, rej) => setTimeout(() => rej(new Error("PDF.js 载入超时")), 15000)),
  ]);
  st.pdfDoc = doc;
  st.pages = doc.numPages;
  return doc;
}

export async function loadLayout(page) {
  const d = await api.layout(st.docId, page);
  st.layout = d;
  st.pages = Math.max(st.pages || 0, Number(d.pages) || st.pages || 1);
  return d;
}

/** 当前应显示的栏带（归一化 x0/x1）。auto 模式按本页判定结果走。 */
export function bands(layout = st.layout) {
  if (!layout) return [{ i: 0, x0: 0, x1: 1 }];
  if (st.layoutMode === "one") return [{ i: 0, x0: 0, x1: 1 }];
  const cols = layout.columns || {};
  // v1.9.0：默认**整页宽**（不裁栏）。两栏裁切会把跨栏的表格/图硬切掉一块（视觉验收判"内容丢失"），
  // 想看大字号时由用户显式切「双栏」，或直接用缩放。auto 不再自动裁栏。
  const wantTwo = st.layoutMode === "two";
  if (wantTwo && Array.isArray(cols.bands) && cols.bands.length > 1) return cols.bands;
  return [{ i: 0, x0: 0, x1: 1 }];
}

export function currentBand() {
  const b = bands();
  st.col = Math.max(0, Math.min(st.col, b.length - 1));
  return b[st.col];
}

export function clampCol() {
  const b = bands();
  if (st.col > b.length - 1) st.col = b.length - 1;
  if (st.col < 0) st.col = 0;
  return b.length;
}

/** 该块是否属于当前栏（-1 = 通栏，两栏都显示） */
export function blockInBand(b, band) {
  if (!band || (band.x0 === 0 && band.x1 === 1)) return true;
  if (b.col === -1 || b.col === undefined) return true;   // 通栏/跨栏块：两栏都显示
  if (b.col === band.i) return true;
  // 旧版还允许"矩形边界贴近栏边界"通过，结果右栏的块会漏进左栏的译文条
  // （实测 p12 的 'Rastrigin driver.' 就串到左栏，跳转量到 9.5 卡误差）
  const rx = (b.rect?.x0 ?? 0);
  const rxx = (b.rect?.x1 ?? 1);
  const inside = rx >= band.x0 - 0.02 && rxx <= band.x1 + 0.02;
  return inside;
}

/** 归一化坐标命中测试：返回 {block, sent} 或 null */
/** 点击命中（v1.13.0 重写）：**面积最小者优先**，并支持"多片块"。
 *
 *  旧实现按"第一个命中"返回，于是当某块的 rect 覆盖整页（跨栏续接合并 / 整栏容器）时，
 *  点它范围内的任何位置命中的都是它 —— 用户报的"点第⑧段跳到第⑤段"就是这个。
 *  现在：句子矩形优先（最细），其次块矩形；同类取**面积最小**的那一片。
 */
export function hitTest(layout, nx, ny) {
  if (!layout) return null;
  const blocks = visibleBlocks(layout);
  const px = 0.004, py = 0.003;
  const inside = (r) => r && nx >= r.x0 - px && nx <= r.x1 + px
    && ny >= r.y0 - py && ny <= r.y1 + py;
  const area = (r) => Math.max(0, r.x1 - r.x0) * Math.max(0, r.y1 - r.y0);
  let bestSent = null, bestSentArea = Infinity;
  for (const b of blocks) {
    for (const s of (b.sentences || [])) {
      for (const r of (s.rects || [])) {
        if (!inside(r)) continue;
        const a = area(r);
        if (a < bestSentArea) { bestSent = { block: b, sent: s }; bestSentArea = a; }
      }
    }
  }
  if (bestSent) return bestSent;
  let best = null, bestArea = Infinity;
  for (const b of blocks) {
    const pieces = (Array.isArray(b.rects) && b.rects.length) ? b.rects : [b.rect || {}];
    for (const r of pieces) {
      if (!inside(r)) continue;
      const a = area(r);
      if (a < bestArea) { best = { block: b, sent: null }; bestArea = a; }
    }
  }
  return best;
}

export function visibleBlocks(layout = st.layout) {
  if (!layout) return [];
  const band = st.layoutMode === "one" ? null : currentBand();
  // v1.53.0：图卡内部的短文本层（如 Attention 的 Input-Input Layer5）只加隐藏标记，
  // 不改 role（侧车签名依赖块版面）；阅读器在这里统一跳过，避免重复标题卡。
  return (layout.blocks || []).filter((b) => !b.junk && !b._hidden_inside_figure && blockInBand(b, band));
}

export function pageTranslation(page = st.page) {
  return st.trans.get(page) || null;
}

export function mergeBlocks(page, incoming) {
  const cur = st.trans.get(page) || { blocks: [], stats: {} };
  const byId = new Map(cur.blocks.map((b) => [b.block_id, b]));
  for (const b of incoming || []) {
    if (!b || !b.block_id) continue;
    byId.set(b.block_id, { ...(byId.get(b.block_id) || {}), ...b });
  }
  const layout = page === st.page ? st.layout : null;
  const order = layout ? layout.blocks.map((b) => b.block_id) : [...byId.keys()];
  const merged = order.filter((id) => byId.has(id)).map((id) => byId.get(id));
  for (const [id, b] of byId) if (!order.includes(id)) merged.push(b);
  cur.blocks = merged;
  st.trans.set(page, cur);
  return cur;
}

export function qualityOf(page = st.page) {
  const tr = pageTranslation(page);
  if (!tr || !tr.blocks.length) return null;
  const tagged = tr.blocks.filter((b) => b.sentences && b.sentences.length);
  const total = tagged.reduce((n, b) => n + b.sentences.length, 0);
  const done = tagged.reduce((n, b) => n + b.sentences.filter((s) => (s.target || "").trim()).length, 0);
  const failed = tr.blocks.filter((b) => b.error).length;
  const fallback = tr.blocks.filter((b) => b.source_kind === "block_fallback" || b.source_kind === "block").length;
  return { total, done, failed, fallback, ratio: total ? done / total : 0 };
}


/** 译文匹配：重抽后 block_id 会变，所以按 id → 文本前缀 → 序号 三级兜底。
 *  文本前缀用去空格小写的首 24 字符，能容忍换行/连字符差异。 */
const _norm = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]/g, "").slice(0, 24);

export function makeTransPicker(trBlocks) {
  const byId = new Map();
  const byPrefix = new Map();
  for (const b of (trBlocks || [])) {
    if (b.block_id) byId.set(b.block_id, b);
    const src = (b.sentences && b.sentences.length)
      ? b.sentences.map((x) => x.source).join(" ")
      : (b.source || "");
    const k = _norm(src);
    if (k && !byPrefix.has(k)) byPrefix.set(k, b);
  }
  return (blocks, i, b) => {
    const hit = byId.get(b.block_id);
    if (hit && (hit.target || (hit.sentences || []).some((x) => x.target))) return hit;
    const k = _norm(b.text);
    const pre = byPrefix.get(k);
    if (pre) return pre;
    const seq = (trBlocks || [])[i];
    if (seq && (seq.sentences || []).length) return seq;
    return hit || null;
  };
}
