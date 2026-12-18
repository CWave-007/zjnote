// R53 P2-04：最小焦点陷阱工具（不新造 UI 框架；modal/drawer 共用）
const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
const STACK = [];

/** 在 el 内圈定 Tab 焦点；返回 { release }。Esc 交给调用方（onEscape），不默认关闭。 */
export function trapFocus(el, { onEscape = null, initial = null } = {}) {
  if (!el) return { release() {} };
  if (el.__r53Trap) return el.__r53Trap;
  const prev = document.activeElement;
  const node = { el, prev, onEscape };
  STACK.push(node);
  if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "-1");
  const first = initial || el.querySelector(FOCUSABLE) || el;
  try { first.focus({ preventScroll: true }); } catch (e) { /* 忽略 */ }
  const onKey = (ev) => {
    if (STACK[STACK.length - 1] !== node) return;
    if (ev.key === "Escape") {
      ev.preventDefault(); ev.stopPropagation();
      if (typeof node.onEscape === "function") node.onEscape();
      return;
    }
    if (ev.key !== "Tab") return;
    const items = [...el.querySelectorAll(FOCUSABLE)].filter((x) => x.offsetParent !== null);
    if (!items.length) { ev.preventDefault(); return; }
    const i = items.indexOf(document.activeElement);
    if (ev.shiftKey && i <= 0) { ev.preventDefault(); items[items.length - 1].focus(); }
    else if (!ev.shiftKey && i === items.length - 1) { ev.preventDefault(); items[0].focus(); }
  };
  document.addEventListener("keydown", onKey, true);
  const release = () => {
    document.removeEventListener("keydown", onKey, true);
    const idx = STACK.indexOf(node);
    if (idx >= 0) STACK.splice(idx, 1);
    try { delete el.__r53Trap; } catch (e) { el.__r53Trap = null; }
    if (prev && document.contains(prev) && typeof prev.focus === "function") {
      try { prev.focus({ preventScroll: true }); } catch (e) { /* 忽略 */ }
    }
  };
  const handle = { release, el };
  try { el.__r53Trap = handle; } catch (e) { /* 忽略 */ }
  return handle;
}

export function releaseTrap(el) {
  const h = el && el.__r53Trap;
  if (h) h.release();
}

export function topTrap() {
  return STACK[STACK.length - 1] || null;
}

export function hasOpenTrap() {
  return STACK.length > 0;
}
