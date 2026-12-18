// 通用工具：转义、轻量 markdown、提示条、时间格式
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const TOAST_ICON = { success: "✓", error: "✕", info: "i", loading: "…" };

/** 全局提示（R53 P2-01/02：兼容旧签名 + 类型/时长/动作/ARIA）。
 *
 * 兼容：`toast(msg)`、`toast(msg, false)`、`toast(msg, true, 1200)`。
 * 扩展：`toast(msg, {type:"error"|"success"|"info"|"loading", duration, action:{label,onClick}})`。
 * 规则：成功 4s / 提示 6s / **错误与 loading 持久**（错误需手动关闭）；单条替换，旧 timer 不关新消息。
 */
export function toast(msg, ok = true, duration) {
  const host = document.getElementById("toast");
  if (!host) {
    try { console.warn("[toast]", msg); } catch (e) { /* ignore */ }
    return () => {};
  }
  const opt = (ok && typeof ok === "object") ? ok : {};
  const type = opt.type || (ok === false ? "error" : "success");
  const dur = duration !== undefined ? duration
    : (opt.duration !== undefined ? opt.duration
      : (type === "success" ? 4000 : type === "info" ? 6000 : 0));
  if (toast._t) { clearTimeout(toast._t); toast._t = null; }
  host.dataset.type = type;
  host.setAttribute("role", type === "error" ? "alert" : "status");
  host.setAttribute("aria-live", type === "error" ? "assertive" : "polite");
  host.innerHTML = `<span class="toast-ico" aria-hidden="true">${TOAST_ICON[type] || "i"}</span>` +
    `<span class="toast-text"></span>` +
    (opt.action && opt.action.label ? `<button class="toast-action" type="button"></button>` : "") +
    `<button class="toast-x" type="button" aria-label="关闭提示">×</button>`;
  host.querySelector(".toast-text").textContent = String(msg ?? "");
  const x = host.querySelector(".toast-x");
  const hide = () => {
    host.classList.remove("on");
    if (toast._t) { clearTimeout(toast._t); toast._t = null; }
  };
  x.onclick = hide;
  const act = host.querySelector(".toast-action");
  if (act) {
    act.textContent = opt.action.label;
    act.onclick = () => { try { opt.action.onClick && opt.action.onClick(); } finally { hide(); } };
  }
  host.classList.add("on");
  if (dur > 0) toast._t = setTimeout(hide, dur);
  return (nextMsg, nextOpt = {}) => toast(nextMsg ?? "完成", { type: "success", ...nextOpt });
}

/** 复制文本到剪贴板（v1.23.0，R22-①）：**永不让调用方崩**。
 *
 * 为什么必须有：旧代码在阅读器里直接 `navigator.clipboard.writeText(...)`，
 * 而非安全上下文（http + 非 localhost）或策略禁用时 `navigator.clipboard` 是 undefined，
 * 调用会**同步抛 TypeError**；更糟的是那个位置还调用了一个没导入的 `toast`，
 * 于是"复制诊断信息"变成了把整个页面报错栏点亮（用户实测 `toast is not a function`）。
 *
 * 三级降级：① `navigator.clipboard`（异步，await）→ ② 隐藏 textarea + `execCommand("copy")`
 * → ③ 都失败就返回 false，由调用方把内容显示在页面上（不静默丢）。
 */
export async function copyText(text) {
  const s = String(text ?? "");
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(s);
      return true;
    }
  } catch (e) { /* 继续降级 */ }
  try {
    const ta = document.createElement("textarea");
    ta.value = s;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-1000px";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand && document.execCommand("copy");
    document.body.removeChild(ta);
    return !!ok;
  } catch (e) { return false; }
}

export const debounce = (fn, ms = 300) => {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
};

// 轻量 markdown：标题/列表/粗体/行内码/引用/代码块/表格（够用即可，先 esc 再替换防注入）
export function md(src) {
  const lines = esc(src || "").split("\n");
  const out = [];
  let inUl = false, inCode = false, inTable = false;
  const closeUl = () => { if (inUl) { out.push("</ul>"); inUl = false; } };
  const closeTable = () => { if (inTable) { out.push("</table>"); inTable = false; } };

  const inline = (t) => t
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/\[\[@([^\]]+)\]\]/g, '<a class="cite" data-k="$1">●</a>')
    .replace(/\[\[(\d+)\]\]/g, '<a class="refnum" data-n="$1">[$1]</a>')
    .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');

  // v1.10.0 根治：**连续文本行合并成一个 <p>**（markdown 语义）。
  // 旧实现"一行一个 <p>"，导致正文永远按源码换行宽度排版、不随容器回流——
  // 这就是"宽屏综述右侧一大块空着"的真正原因（DOM 探针实测：容器 1900px，最长文本行仅 735px）。
  const paras = [];
  const isCJK = (ch) => /[\u3000-\u9fff\uff00-\uffef]/.test(ch || "");
  const joinPara = (ls) => {
    let out2 = "";
    for (const t of ls) {
      if (!out2) { out2 = t; continue; }
      const a = out2.slice(-1), b = t.trim().slice(0, 1);
      if (isCJK(a) || isCJK(b)) out2 += t.trim();                 // 中文：直接拼，不留空格
      else if (/-$/.test(out2)) out2 = out2.slice(0, -1) + t.trim(); // 英文换行连字符
      else out2 += " " + t.trim();
    }
    return out2;
  };
  const flushPara = () => {
    if (paras.length) { out.push(`<p>${inline(joinPara(paras))}</p>`); paras.length = 0; }
  };

  for (const raw of lines) {
    const line = raw;
    if (/^```/.test(line)) {
      flushPara();
      if (!inCode) { out.push("<pre>"); inCode = true; } else { out.push("</pre>"); inCode = false; }
      continue;
    }
    if (inCode) { out.push(line); continue; }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      flushPara();
      const cells = line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      if (!inTable) { out.push('<table class="tbl">'); inTable = true; }
      if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
      const tag = out[out.length - 1] === '<table class="tbl">' ? "th" : "td";
      out.push("<tr>" + cells.map((c) => `<${tag}>${inline(c)}</${tag}>`).join("") + "</tr>");
      continue;
    }
    closeTable();
    let m;
    if ((m = line.match(/^(#{1,4})\s+(.*)$/))) {
      flushPara(); closeUl();
      out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`);
    } else if ((m = line.match(/^\s*[-*]\s+(.*)$/))) {
      flushPara();
      if (!inUl) { out.push("<ul>"); inUl = true; }
      out.push(`<li>${inline(m[1])}</li>`);
    } else if (/^&gt;\s?/.test(line)) {
      flushPara(); closeUl();
      out.push(`<blockquote>${inline(line.replace(/^&gt;\s?/, ""))}</blockquote>`);
    } else if (!line.trim()) {
      flushPara(); closeUl();
    } else {
      if (inUl) { out.push("</ul>"); inUl = false; }
      paras.push(line);
    }
  }
  flushPara(); closeUl(); closeTable();
  if (inCode) out.push("</pre>");
  return out.join("\n");
}

export const fmtBytes = (n) => {
  n = Number(n || 0);
  for (const u of ["B", "KB", "MB", "GB"]) {
    if (n < 1024 || u === "GB") return `${n.toFixed(u === "B" ? 0 : 1)} ${u}`;
    n /= 1024;
  }
};

export const fmtPct = (x) => `${(Number(x || 0) * 100).toFixed(1)}%`;

export function shortTitle(t, n = 70) {
  t = String(t || "");
  return t.length > n ? t.slice(0, n - 1) + "…" : t;
}


/**
 * 把浮层**钉在锚点旁边**（第四十五轮 E1）。
 *
 * 用户 2026-11-25："引用按钮下拉窗口出现意料外漂移"。
 * 根因：引用菜单的 CSS 是 `.menu{position:fixed}`，而 `openCiteMenu()` 只把 `hidden` 置 false、
 * **不计算任何坐标** ⇒ `top/left:auto` 用的是"打开那一刻的静态位置"，之后列表滚动、
 * 卡片重绘（懒加载图片）、窗口缩放时它都不再跟随，看起来就是"自己漂走了"。
 *
 * 做法：显式算坐标 + 跟随 + 视口夹取 + 下方放不下就上翻。
 * 返回 `close()`，调用方在关闭菜单时执行它（自摘监听，不留常驻）。
 */
/** R53 P2-08：给菜单补 ARIA 与键盘（↑↓/Home/End/Esc），返回 cleanup。 */
export function menuA11y(menu, anchor) {
  if (!menu) return () => {};
  menu.setAttribute("role", "menu");
  if (anchor && anchor.setAttribute) {
    anchor.setAttribute("aria-haspopup", "menu");
    anchor.setAttribute("aria-expanded", "true");
  }
  const items = () => [...menu.querySelectorAll("button,a[href],[role='menuitem']")]
    .filter((el) => el.offsetParent !== null && !el.disabled);
  const focusItem = (i) => { const it = items(); if (!it.length) return;
    it[(i + it.length) % it.length].focus(); };
  const onKey = (ev) => {
    if (menu.hidden) return;
    const it = items(); const cur = it.indexOf(document.activeElement);
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation();
      menu.hidden = true; try { anchor && anchor.focus(); } catch (e) { /* ignore */ } return; }
    if (ev.key === "ArrowDown") { ev.preventDefault(); focusItem(cur < 0 ? 0 : cur + 1); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); focusItem(cur < 0 ? it.length - 1 : cur - 1); }
    else if (ev.key === "Home") { ev.preventDefault(); focusItem(0); }
    else if (ev.key === "End") { ev.preventDefault(); focusItem(it.length - 1); }
  };
  document.addEventListener("keydown", onKey, true);
  return () => {
    document.removeEventListener("keydown", onKey, true);
    if (anchor && anchor.setAttribute) anchor.setAttribute("aria-expanded", "false");
  };
}

export function placePopover(anchor, menu, { gap = 6, pad = 8, followScroll = true } = {}) {
  if (!anchor || !menu) return () => {};
  const place = () => {
    const r = anchor.getBoundingClientRect();
    menu.style.position = "fixed";
    menu.style.visibility = "hidden";
    menu.style.left = "0px";
    menu.style.top = "0px";
    const m = menu.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth;
    const vh = window.innerHeight || document.documentElement.clientHeight;
    // 水平：优先与锚点左对齐，右边越界就右对齐，再不行就夹在视口内
    let left = r.left;
    if (left + m.width > vw - pad) left = Math.max(pad, r.right - m.width);
    left = Math.min(Math.max(pad, left), Math.max(pad, vw - m.width - pad));
    // 垂直：默认贴锚点下方，放不下就上翻，上翻也放不下就夹到视口内
    let top = r.bottom + gap;
    if (top + m.height > vh - pad) {
      const up = r.top - gap - m.height;
      top = up >= pad ? up : Math.max(pad, vh - m.height - pad);
    }
    // 锚点被滚出视口时（内层滚动容器），菜单也要留在视口内，不能跟着飞出屏幕
    top = Math.min(Math.max(pad, top), Math.max(pad, vh - m.height - pad));
    menu.style.left = `${Math.round(left)}px`;
    menu.style.top = `${Math.round(top)}px`;
    menu.style.visibility = "";
    return { left, top, w: m.width, h: m.height };
  };
  const _menuCleanup = menuA11y(menu, anchor);
  place();
  const onScroll = () => place();
  const onResize = () => place();
  if (followScroll) {
    // capture=true：卡片列表/正文这些**内层滚动容器**的滚动也要跟随
    window.addEventListener("scroll", onScroll, true);
  }
  window.addEventListener("resize", onResize);
  return () => {
    window.removeEventListener("scroll", onScroll, true);
    window.removeEventListener("resize", onResize);
    _menuCleanup();
  };
}

/** R53 B4：宽表加横向滚动容器（不改 table 自身 display，避免破坏表头/列宽）。 */
export function wrapTables(root = document) {
  try {
    root.querySelectorAll("table.tbl").forEach((t) => {
      if (t.closest(".tbl-scroll")) return;
      const w = document.createElement("div");
      w.className = "tbl-scroll";
      t.parentNode.insertBefore(w, t);
      w.appendChild(t);
    });
  } catch (e) { /* ignore */ }
}
