/** 抽屉（右侧详情面板）统一行为 —— v1.22.0（R21-⑤）。
 *
 * 用户原话："详情页'关闭'按钮居然在详情页中部而不是在详情页右上侧
 * （按照一般使用习惯应该是详情页右上侧有个'×框'）"。
 *
 * 本模块把"抽屉"应有的四件事一次做对，所有抽屉共用，避免各写一套又各不相同：
 *   ① 右上角固定 **× 关闭框**（滚动时吸顶，始终在右上角）
 *   ② **Esc** 关闭
 *   ③ 点抽屉**外部**关闭（点内容不关）
 *   ④ 关闭后**焦点回到打开它的元素**（键盘用户不迷路）
 *
 * 用法：
 *   import { attachDrawer, closeDrawer } from "./drawer.js";
 *   attachDrawer(box, { title: "论文详情" });   // 渲染完内容后调用；重复调用安全
 */

const CLS_HDR = "dz-header";
import { trapFocus, releaseTrap, hasOpenTrap } from "./focus.js";

function ensureHeader(el) {
  let hdr = el.querySelector(`.${CLS_HDR}`);
  if (hdr) return hdr;
  hdr = document.createElement("div");
  hdr.className = CLS_HDR;
  hdr.innerHTML = `<span class="dz-title"></span>
    <button class="dz-x" type="button" aria-label="关闭" title="关闭（Esc）">×</button>`;
  el.insertBefore(hdr, el.firstChild);
  return hdr;
}

/** 记录打开前的焦点元素，关闭时还原。 */
export function rememberOpener(el) {
  if (el && !el.__opener) el.__opener = document.activeElement;
}

export function closeDrawer(el) {
  if (!el || el.hidden) return;
  try { releaseTrap(el); } catch (e) { /* ignore */ }
  el.hidden = true;
  const op = el.__opener;
  el.__opener = null;
  if (op && typeof op.focus === "function" && document.contains(op)) {
    try { op.focus(); } catch (e) { /* 元素已消失：忽略 */ }
  }
  if (typeof el.__onClose === "function") {
    try { el.__onClose(); } catch (e) { /* 回调异常不影响关闭 */ }
  }
}

/** 关闭所有可见抽屉。 */
export function closeAllDrawers() {
  document.querySelectorAll(".drawer:not([hidden])").forEach(closeDrawer);
}

/**
 * 给抽屉挂上统一行为。
 * @param {Element} el 抽屉元素（带 class="drawer"）
 * @param {{title?: string, onClose?: Function}} opts
 */
export function attachDrawer(el, opts = {}) {
  if (!el) return null;
  el.hidden = false;
  if (!el.__opener) rememberOpener(el);
  const hdr = ensureHeader(el);
  const t = hdr.querySelector(".dz-title");
  if (t) t.textContent = opts.title || el.dataset.title || "详情";
  const x = hdr.querySelector(".dz-x");
  if (x) {
    x.onclick = (ev) => { ev.stopPropagation(); closeDrawer(el); };
  }
  if (opts.onClose) el.__onClose = opts.onClose;
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-modal", "true");
  try {
    trapFocus(el, { initial: el.querySelector(".dz-x"), onEscape: () => closeDrawer(el) });
  } catch (e) { /* ignore */ }
  return el;
}

// ---- 全局只注册一次：Esc 关闭 + 点外部关闭 ----
if (!window.__dzBound) {
  window.__dzBound = true;
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    if (hasOpenTrap()) return;                 // 陷阱会处理 Esc（modal/drawer 逐层关闭）
    if (document.querySelector(".drawer:not([hidden])")) closeAllDrawers();
  });
  // 用 mousedown：拖动选择文字时松开鼠标在外部不应该被当成"点了外面"
  document.addEventListener("mousedown", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    document.querySelectorAll(".drawer:not([hidden])").forEach((d) => {
      if (d.contains(t)) return;
      // 触发器自己负责开关（否则点"详情"会先关再开，闪一下）
      if (t.closest("[data-act='detail'],[data-rec-hist],#rec-hist,#p-detail-toggle")) return;
      closeDrawer(d);
    });
  });
}
