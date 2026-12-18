// 阅读器 v2 · 联动：PDF ↔ 译文条 双向高亮与滚动同步
// v1.9.0：取消句级对齐后，联动单位是**段**（一块 = 一张卡 = PDF 上的一个矩形）。
// 函数名保留（ensureSentenceBoxes / highlightSentence …）以免调用点大改，但语义已改为块级；
// sentIdx 参数一律忽略。
import { st, visibleBlocks, hitTest } from "./model.js";

export function ensureSentenceBoxes(overlay) {
  const layout = st.layout;
  if (!layout || !overlay) return new Map();
  const map = new Map();          // key = blockId -> [div]
  overlay.querySelectorAll(".sent-hl").forEach((n) => n.remove());
  for (const b of visibleBlocks(layout)) {
    const r = b.rect;
    if (!r) continue;
    const d = document.createElement("div");
    d.className = "sent-hl";
    d.dataset.block = b.block_id;
    d.style.left = `${r.x0 * 100}%`;
    d.style.top = `${r.y0 * 100}%`;
    d.style.width = `${Math.max(0.4, (r.x1 - r.x0) * 100)}%`;
    d.style.height = `${Math.max(0.4, (r.y1 - r.y0) * 100)}%`;
    overlay.appendChild(d);
    map.set(b.block_id, [d]);
  }
  return map;
}

/** 高亮某段（sentIdx 忽略，保留参数位兼容旧调用） */
export function highlightSentence(map, blockId, _sentIdx, on = true) {
  for (const [key, divs] of map) {
    const hit = key === blockId;
    for (const d of divs) d.classList.toggle("on", on && hit);
  }
}

export function clearSentenceHL(map) {
  for (const divs of map.values()) for (const d of divs) d.classList.remove("on");
}

/** P2（v1.12.0）：按 **block_id** 高亮卡片——唯一口径。
 *  旧实现按下标（`Number(c.dataset.block) === idx`），跳栏/合并后下标指向别的卡，
 *  就会出现"点第⑧段却高亮第⑤段"。 */
export function markActiveCardById(cards, blockId) {
  for (const c of cards || []) c.classList.toggle("on", c.dataset.blockId === blockId);
}

/** 点 PDF → 找段 → 高亮并滚动右栏 */
export function bindPdfClick(clip, pageBox, ctx) {
  clip.addEventListener("click", (e) => {
    if (st.mode === "flow") return;
    const sel = window.getSelection();
    if (sel && String(sel).trim().length > 0) return;      // 正在选词则不劫持
    const pr = pageBox.getBoundingClientRect();
    const nx = (e.clientX - pr.left) / pr.width;
    const ny = (e.clientY - pr.top) / pr.height;
    const hit = hitTest(st.layout, nx, ny);
    if (!hit) return;
    highlightSentence(ctx.sentMap, hit.block.block_id, null, true);
    // v1.10.0：点击位置比例作为锚点（0=段首 … 1=段尾），并**只调一次**对齐入口。
    // 旧实现同时调 scrollToCard(顶对齐90px) 与 onActive→centerSentence(居中)，两套滚动互相打断。
    const b = hit.block;
    let hint = 0.35;
    if (b && b.rect && b.rect.y1 > b.rect.y0) {
      const py = (ny - b.rect.y0) / (b.rect.y1 - b.rect.y0);
      if (isFinite(py)) hint = Math.min(1, Math.max(0, py));
    }
    ctx.lastActive = b.block_id;
    // v1.13.0（D1/D3）：点正文 → 译文卡到"最佳阅读位置"（18%），不再走同屏对齐
    if (ctx.onActive) ctx.onActive(b.block_id, null, { lineHint: hint, via: "pdf", rule: "read" });
  });
}

/** 悬停 PDF → 轻微提示（不抢滚动） */
export function bindPdfHover(clip, pageBox, ctx) {
  let lastKey = "";
  // v1.11.0：悬停**只做轻量描边**，不再高亮另一侧、不再滚动（用户的"页面凌乱跳动"就是持续联动造成的）
  clip.addEventListener("mousemove", (e) => {
    if (st.mode === "flow") return;
    const pr = pageBox.getBoundingClientRect();
    const nx = (e.clientX - pr.left) / pr.width;
    const ny = (e.clientY - pr.top) / pr.height;
    const hit = hitTest(st.layout, nx, ny);
    const key = hit ? hit.block.block_id : "";
    if (key === lastKey) return;
    lastKey = key;
    clearSentenceHL(ctx.sentMap);
    if (hit) highlightSentence(ctx.sentMap, hit.block.block_id, null, true);
  });
  clip.addEventListener("mouseleave", () => {
    clearSentenceHL(ctx.sentMap);
  });
}

/** 在译文条里定位某段对应的卡片 */
export function findPair(railEl, blockId, _sentIdx) {
  return railEl.querySelector(`.par[data-block-id="${blockId}"]`);
}

/** 高亮译文卡（带动画），并标记"当前卡" */
export function markPair(railEl, blockId, sentIdx) {
  railEl.querySelectorAll(".pair.hl-src").forEach((n) => n.classList.remove("hl-src"));
  railEl.querySelectorAll(".row-cur").forEach((n) => n.classList.remove("row-cur"));
  const el = findPair(railEl, blockId, sentIdx);
  if (!el) return null;
  const pair = el.querySelector(".pair");
  if (pair) pair.classList.add("hl-src");
  el.classList.add("row-cur");
  return el;
}

/** 右栏卡片悬停 → **只加轻量描边**（v1.11.0：不再高亮 PDF、不再滚动）。
 *  联动改由**点击**触发（绑定在 sync.bindRailClick），同一张卡重复点击幂等。 */
export function bindRailHover(railEl, ctx) {
  railEl.addEventListener("mouseover", (e) => {
    const card = e.target.closest(".par");
    if (!card) return;
    card.classList.add("hover-outline");
  });
  railEl.addEventListener("mouseout", (e) => {
    const card = e.target.closest(".par");
    if (card) card.classList.remove("hover-outline");
  });
}

/** 右栏卡片点击 → 建立联动（高亮 PDF 对应段 + 滚到该段）；同一段重复点击不重复滚动 */
export function bindRailClick(railEl, ctx) {
  railEl.addEventListener("click", (e) => {
    if (st.mode === "flow") return;
    if (e.target.closest("[data-act]")) return;        // 卡片内按钮不触发联动
    const card = e.target.closest(".par");
    if (!card) return;
    const blockId = card.dataset.blockId;
    if (!blockId) return;
    if (ctx.lastActive === blockId) return;            // 幂等：同一段不重复滚动
    ctx.lastActive = blockId;
    clearSentenceHL(ctx.sentMap);
    highlightSentence(ctx.sentMap, blockId, null, true);
    markActiveCardById(ctx.cards, blockId);
    // v1.13.0（D3）：点译文卡 → 该卡回到 18% 最佳位置，正文源块滚到完整可见
    if (ctx.onActive) ctx.onActive(blockId, null, { via: "card", rule: "read" });
  });
}

/** 滚动同步：右栏滚动 → 左栏定位到对应块（比例映射，避免抖动） */
const FOLLOW_KEY = "zjnote.reader.follow";

/** 「跟译」开关：滚译文栏时带动原文（D2 拍板：**默认各自独立**，开关记忆）。
 *  为什么要开关：用户原话"鼠标在正文和译文区块滑动滚轮要独立处理互不干扰"；
 *  长文对照时才需要联动，所以做成可持久化的显式选择。 */
export function followEnabled() {
  try { return localStorage.getItem(FOLLOW_KEY) === "1"; } catch (e) { return false; }
}

export function setFollow(on) {
  try { localStorage.setItem(FOLLOW_KEY, on ? "1" : "0"); } catch (e) { /* 忽略 */ }
  document.querySelectorAll("[data-follow]").forEach((el) => {
    el.classList.toggle("on", !!on);
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

export function bindScrollSync(railEl, clip, pageBox, ctx) {
  let lock = 0;
  // v1.13.0（T5/D2）：默认**互不干扰**（各自滚动）；只有打开「跟译」才按比例联动。
  railEl.addEventListener("scroll", () => {
    if (ctx && ctx.measuring) return;        // 量测期间不许互相拉扯
    if (!followEnabled()) return;
    if (Date.now() < lock) return;
    const inner = railEl.querySelector(".rail-inner");
    if (!inner) return;
    const ratio = railEl.scrollTop / Math.max(1, inner.scrollHeight - railEl.clientHeight);
    const target = ratio * Math.max(0, clip.scrollHeight - clip.clientHeight);
    lock = Date.now() + 180;
    clip.scrollTop = target;
  });
  clip.addEventListener("scroll", () => {
    if (ctx && ctx.measuring) return;
    if (!followEnabled()) return;
    if (Date.now() < lock) return;
    const inner = railEl.querySelector(".rail-inner");
    if (!inner) return;
    const ratio = clip.scrollTop / Math.max(1, clip.scrollHeight - clip.clientHeight);
    lock = Date.now() + 180;
    railEl.scrollTop = ratio * Math.max(0, inner.scrollHeight - railEl.clientHeight);
  });
}
