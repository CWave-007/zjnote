// R53 P2-07：统一模态最小封装（焦点圈定 + Esc + 关闭还焦）；不接管渲染/定位
import { trapFocus } from "./focus.js";

const OPEN = new Map();

export function openModal(mask, { onEscape = null, initial = null } = {}) {
  if (!mask) return null;
  mask.hidden = false;
  const box = mask.querySelector(".modal") || mask;
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-modal", "true");
  if (onEscape === null) onEscape = () => closeModal(mask);
  const h = trapFocus(box, { onEscape, initial });
  OPEN.set(mask, h);
  return h;
}

export function closeModal(mask) {
  if (!mask) return;
  const h = OPEN.get(mask);
  if (h) h.release();
  OPEN.delete(mask);
  mask.hidden = true;
}

export function isModalOpen(mask) {
  return !!(mask && OPEN.has(mask));
}
