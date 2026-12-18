// 阅读器 v2 · PDF 视图：DPR 渲染、栏裁切、文本层、缩放
// 关键点：pageBox 承载"整页"，栏裁切靠 marginLeft 负偏移 + 容器 overflow-x:hidden；
// 因此归一化坐标 → 屏幕坐标的换算始终是 pageBox 的 rect，命中测试不受裁切影响。
import { api } from "../api.js";
import { st, ensurePdfjs } from "./model.js";

const PAD = 14;

function paneAvail(clip) {
  const w = clip.clientWidth || clip.getBoundingClientRect().width || 600;
  return Math.max(160, w - PAD * 2);
}

/** 计算本页显示尺寸：返回 {cssW, cssH, scale, band} */
export function computeSize(pageWpt, pageHpt, clip, band) {
  const avail = paneAvail(clip);
  const colFrac = Math.max(0.2, Math.min(1, (band?.x1 ?? 1) - (band?.x0 ?? 0)));
  let cssW;
  if (st.zoom === "fit") {
    cssW = avail / colFrac;                    // 让"当前栏"正好占满可用宽度
  } else {
    const scale = Number(st.zoom) || 1;        // 固定倍率：以 PDF 点为单位
    cssW = pageWpt * scale;
  }
  cssW = Math.max(120, Math.min(cssW, 6000));
  const cssH = cssW * (pageHpt / (pageWpt || 1));
  return { cssW, cssH, scale: cssW / (pageWpt || 1), band };
}

/** 服务端 PNG 秒出（离线兜底路径，也用于"先出图再升级"） */
export async function paintServerPng(canvas, pageBox, size, docId, page, dpi = 130) {
  const img = new Image();
  img.decoding = "sync";
  // 版本号 = 版面版本（lv）：重抽后 lv 变化 → URL 变 → 不会拿旧页面图
  const ver = String((st.layout && st.layout.lv) || "");
  img.src = api.pagePng(docId, page, dpi, ver ? `lv${ver}` : "");
  const ok = await new Promise((res) => {
    img.onload = () => res(true);
    img.onerror = () => res(false);
    setTimeout(() => res(img.complete && img.naturalWidth > 0), 6000);
  });
  if (!ok) return false;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(size.cssW * dpr);
  canvas.height = Math.round(size.cssH * dpr);
  canvas.style.width = `${Math.round(size.cssW)}px`;
  canvas.style.height = `${Math.round(size.cssH)}px`;
  pageBox.style.width = canvas.style.width;
  pageBox.style.height = canvas.style.height;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return true;
}

/** PDF.js 高清渲染 + 文本层 */
export let lastPdfError = "";

export async function renderWithPdfjs(pdfDoc, page, canvas, pageBox, textLayer, size) {
  if (!pdfDoc) { lastPdfError = lastPdfError || "no-pdfdoc"; return false; }
  try {
    return await _renderWithPdfjs(pdfDoc, page, canvas, pageBox, textLayer, size);
  } catch (e) {
    lastPdfError = `${e && e.name}: ${e && e.message}`;
    return false;
  }
}

async function _renderWithPdfjs(pdfDoc, page, canvas, pageBox, textLayer, size) {
  const p = await pdfDoc.getPage(page);
  const base = p.getViewport({ scale: 1 });
  const scale = size.scale || (size.cssW / base.width);
  const vp = p.getViewport({ scale });
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(vp.width * dpr);
  canvas.height = Math.round(vp.height * dpr);
  canvas.style.width = `${Math.round(vp.width)}px`;
  canvas.style.height = `${Math.round(vp.height)}px`;
  pageBox.style.width = canvas.style.width;
  pageBox.style.height = canvas.style.height;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  await p.render({ canvasContext: ctx, viewport: vp }).promise;
  // 文本层统一由 buildTextLayerFromLayout 提供（与高亮同源、不依赖 worker）
  return true;
}

/** 用**版面数据**建文本层：每句一个可选中 span，位置来自我们自己的 rect。

为什么不依赖 PDF.js 的 textContent：
  1) PDF.js 的文本层与我们的 pdfplumber 坐标是两套来源，容易出现"选中框与高亮框错位"；
  2) PDF.js worker 在某些环境（无头/虚拟时钟）不可靠，一旦挂住就没有文本层。
我们自己的 rect 已经覆盖"句 → 多行矩形"，直接拿来当可选中区域，选区与高亮天然一致。
*/
export function buildTextLayerFromLayout(textLayer, layout, size, visibleBlocks) {
  if (!textLayer) return 0;
  textLayer.innerHTML = "";
  const W = size.cssW, H = size.cssH;
  const frag = document.createDocumentFragment();
  let n = 0;
  for (const b of visibleBlocks) {
    for (const s of (b.sentences || [])) {
      const rects = s.rects || [];
      if (!rects.length) continue;
      const x0 = Math.min(...rects.map((r) => r.x0));
      const y0 = Math.min(...rects.map((r) => r.y0));
      const x1 = Math.max(...rects.map((r) => r.x1));
      const y1 = Math.max(...rects.map((r) => r.y1));
      const span = document.createElement("span");
      span.textContent = s.text || b.text || "";
      span.setAttribute("data-block", b.block_id || "");
      span.setAttribute("data-sent", String(s.i));
      span.style.left = `${(x0 * W).toFixed(1)}px`;
      span.style.top = `${(y0 * H).toFixed(1)}px`;
      span.style.width = `${Math.max(8, (x1 - x0) * W).toFixed(1)}px`;
      span.style.height = `${Math.max(6, (y1 - y0) * H).toFixed(1)}px`;
      span.style.fontSize = `${Math.max(6, ((y1 - y0) * H) / Math.max(1, rects.length) * 0.82).toFixed(1)}px`;
      span.style.overflow = "hidden";
      span.style.whiteSpace = "nowrap";
      frag.appendChild(span);
      n++;
    }
  }
  textLayer.appendChild(frag);
  return n;
}

/** PDF.js 原生文本层（备用：PDF.js 可用时更精细） */
function buildTextLayer(p, viewport, container) {
  container.innerHTML = "";
  let pdfjs = st.pdfjs;
  p.getTextContent({ includeMarkedContent: false }).then((tc) => {
    if (!tc || !tc.items) return;
    const frag = document.createDocumentFragment();
    for (const item of tc.items) {
      const str = item.str;
      if (!str || !str.trim()) continue;
      let tx;
      if (pdfjs && pdfjs.Util && pdfjs.Util.transform) {
        tx = pdfjs.Util.transform(viewport.transform, item.transform);
      } else {
        const m = item.transform;
        tx = [m[0], m[1], m[2], m[3],
          m[4] * viewport.scale + viewport.offsetX,
          m[5] * viewport.scale + viewport.offsetY];
      }
      const fontH = Math.hypot(tx[2], tx[3]);
      const left = tx[4];
      const top = tx[5] - fontH;
      if (!isFinite(left) || !isFinite(top) || !isFinite(fontH) || fontH <= 0) continue;
      const span = document.createElement("span");
      span.textContent = str;
      span.style.left = `${left}px`;
      span.style.top = `${top}px`;
      span.style.fontSize = `${fontH}px`;
      frag.appendChild(span);
    }
    container.appendChild(frag);
  }).catch(() => { /* 文本层失败不影响阅读 */ });
}

export function clearTextLayer(container) { if (container) container.innerHTML = ""; }

/** 应用栏偏移（裁切） */
export function applyBand(pageBox, clip, size) {
  const band = size.band || { x0: 0, x1: 1 };
  const offset = -(band.x0 || 0) * size.cssW;
  pageBox.style.marginLeft = `${Math.round(offset)}px`;
  clip.classList.toggle("two-col", (band.x1 - band.x0) < 0.98);
}

/** 归一化坐标 → clip 内可视坐标（用于自动滚动） */
export function normToViewport(rect, pageBox, clip) {
  const pr = pageBox.getBoundingClientRect();
  const cr = clip.getBoundingClientRect();
  return {
    x: pr.left - cr.left + rect.x0 * pr.width,
    y: pr.top - cr.top + rect.y0 * pr.height,
    h: (rect.y1 - rect.y0) * pr.height,
  };
}

export function scrollToRect(clip, pageBox, rect, { center = true } = {}) {
  if (!rect || !pageBox || !clip) return;
  const v = normToViewport(rect, pageBox, clip);
  // 段落矩形常常比视口还高：此时"居中"会把段首推到视口上方（实测 srcY=-60），
  // 读者反而看不到这一段的开头 → 改成"顶部对齐 + 一点留白"。
  const tall = v.h > clip.clientHeight - 80;
  const pad = 56;
  const target = tall ? clip.scrollTop + v.y - pad
                      : clip.scrollTop + v.y - (center ? clip.clientHeight / 2 - v.h / 2 : 40);
  clip.scrollTo({ top: Math.max(0, target), behavior: "smooth" });
}

export async function ensurePdf(docId) {
  try {
    const mod = await ensurePdfjs();
    const doc = await Promise.race([
      mod.getDocument({ url: api.pdfUrl(docId), withCredentials: false }).promise,
      // 60s 超时：无头验收用 --virtual-time-budget（<20s）时不会误触发；真卡死时服务端 PNG 已在显示
      new Promise((_, rej) => setTimeout(() => rej(new Error("超时")), 60000)),
    ]);
    return doc;
  } catch (e) {
    lastPdfError = `ensure: ${e && e.name}: ${e && e.message}`;
    return null;
  }
}
