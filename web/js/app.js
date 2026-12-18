// 应用外壳：视图切换、顶栏统计、建议条、全局事件
import { api } from "./api.js";
import { esc, toast, wrapTables, copyText } from "./util.js";

/** token 数格式化：1,234 / 12.3k / 1.24M（v1.24.0：顶栏只显示 token，不再显示金额）。 */
const fmtTok = (n) => {
  const v = Number(n || 0);
  if (v >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
  if (v >= 1e4) return `${(v / 1e3).toFixed(1)}k`;
  return v.toLocaleString("en-US");
};
import * as papers from "./papers.js";
import * as reader from "./reader.js";
import * as ask from "./ask.js";
import * as survey from "./survey.js";
import * as notes from "./notes.js";
import * as recommend from "./recommend.js";
import * as settings from "./settings.js";

const VIEWS = { papers, reader, ask, survey, notes, recommend, settings };
let current = "papers";

// 空横幅不占位（视觉终审：页头下两条整宽空条 = 未渲染的空盒子）
function collapseBars() {
  for (const id of ["advice-bar", "bootbar"]) {
    const el = document.getElementById(id);
    if (!el) continue;
    const empty = !String(el.textContent || "").trim();
    el.hidden = empty;
    el.style.display = empty ? "none" : "";
  }
}

// 隐藏错误账本：给无头审计门（zjnote qa ui）读取，正常用户看不到
function logErr(kind, msg, where) {
  let box = document.getElementById("__errlog");
  if (!box) {
    box = document.createElement("div");
    box.id = "__errlog";
    box.hidden = true;
    document.body.appendChild(box);
  }
  const line = `${kind}|${where || ""}|${String(msg || "").slice(0, 300)}`;
  box.textContent = (box.textContent ? box.textContent + "\n" : "") + line;
}

// 任何未捕获错误都显示出来（比"页面一片空白"好排查一万倍）
//
// v1.23.0（R22-①）：**错误栏不再"一挂到底"**。
// 旧实现只写不关：一次瞬态错误（如图内文字诊断分支的 `toast is not a function`）之后，
// 红条会跟着用户切到文献池/综述页一直挂着，看起来像"系统坏了"（用户原话）。
// 现在：① 15 s 自动收起；② 可手动关闭；③ **同一条错误在本次会话里只提示一次**（去重）；
// ④ 收起后顶栏留一个可点的小红点（#errlog-dot），点开能回看最近 20 条原始错误——
//    **不牺牲可观测性**，只是不再用红条糊住整个界面。
const ERR_SEEN_KEY = "zjnote.errseen";
const ERR_AUTOHIDE_MS = 15000;

function _seenErrors() {
  try { return new Set(JSON.parse(sessionStorage.getItem(ERR_SEEN_KEY) || "[]")); }
  catch (e) { return new Set(); }
}
function _markSeen(sig) {
  try {
    const seen = _seenErrors();
    seen.add(sig);
    sessionStorage.setItem(ERR_SEEN_KEY, JSON.stringify([...seen].slice(-40)));
  } catch (e) { /* 隐私模式：忽略 */ }
}

/** 顶栏错误小红点：存在未读错误时显示，点开把 #bootbar 的完整日志翻出来。 */
function markErrorDot(count) {
  const slot = document.getElementById("topstat");
  if (!slot) return;
  let dot = document.getElementById("errlog-dot");
  if (!dot) {
    dot = document.createElement("button");
    dot.id = "errlog-dot";
    dot.className = "errlog-dot";
    dot.title = "本次会话出现过前端错误（点开看详情）";
    dot.textContent = "●";
    slot.appendChild(dot);
    dot.onclick = () => toggleErrorLog();
  }
  dot.dataset.count = String(count || 1);
  dot.hidden = false;
}

function toggleErrorLog() {
  const box = document.getElementById("__errlog");
  const bar = document.getElementById("bootbar");
  if (!box || !bar) return;
  const lines = (box.textContent || "").trim();
  bar.hidden = false;
  bar.innerHTML = `<b>本次会话的前端错误（最近 ${Math.min(20, lines ? lines.split("\n").length : 0)} 条）</b>
    <button class="x" id="errbar-close">收起</button>
    <pre class="errlog-pre">${esc(lines.slice(-4000) || "（没有记录）")}</pre>`;
  const c = document.getElementById("errbar-close");
  if (c) c.onclick = () => { bar.hidden = true; };
}

/** 统一报错入口：去重 → 记日志 → 红点 → 15 s 自动收起的横幅。 */
function reportFrontendError(kind, message, where) {
  const msg = String(message || "unknown");
  const sig = `${kind}|${msg.slice(0, 120)}|${where || ""}`;
  logErr(kind, msg, where);
  const bar = document.getElementById("bootbar");
  const title = kind === "rejection" ? "异步任务失败" : "页面脚本出错";
  const seen = _seenErrors();
  const dup = seen.has(sig);
  _markSeen(sig);
  markErrorDot(1);
  if (!bar) return;
  if (dup && !bar.hidden && bar.dataset.sig !== sig) return;   // 已经有一条别的横幅，别抢
  bar.dataset.sig = sig;
  bar.hidden = false;
  bar.innerHTML = `<b class="txt-bad">${title}：</b>
    <code>${esc(msg).slice(0, 200)}</code>
    <span class="muted small">${esc(String(where || ""))}</span>
    ${dup ? '<span class="muted small">（本次会话已提示过，只记录不再打扰）</span>' : ""}
    <button class="x" id="errbar-close">关闭</button>`;
  const c = document.getElementById("errbar-close");
  if (c) c.onclick = () => { bar.hidden = true; };
  clearTimeout(reportFrontendError._t);
  reportFrontendError._t = setTimeout(() => { bar.hidden = true; }, ERR_AUTOHIDE_MS);
}

window.addEventListener("error", (e) => {
  const where = `${String(e.filename || "").split("/").pop()}:${e.lineno || ""}`;
  reportFrontendError("error", e.message || e.error, where);
});
window.addEventListener("unhandledrejection", (e) => {
  reportFrontendError("rejection", (e.reason && (e.reason.message || e.reason)) || "unknown", "");
});

// ---- 深链：#reader?doc=xxx&page=3 这类地址可直接打开某个视图（也方便排查/分享）
let _suppressHash = false;

function parseHash() {
  const raw = (location.hash || "").replace(/^#\/?/, "");
  if (!raw) return null;
  const [view, qs] = raw.split("?");
  if (!VIEWS[view]) return null;
  return { view, params: new URLSearchParams(qs || "") };
}

function writeHash(view, params) {
  const sp = new URLSearchParams();
  const src = params || {};
  if (src.docId || src.doc) sp.set("doc", src.docId || src.doc);
  if (src.page) sp.set("page", String(src.page));
  const q = sp.toString();
  const next = `#${view}${q ? "?" + q : ""}`;
  if (location.hash !== next) {
    _suppressHash = true;
    location.hash = next;
    setTimeout(() => { _suppressHash = false; }, 0);
  }
}

document.addEventListener("keydown", (e) => {
  if (e.altKey && e.key === "ArrowLeft") { e.preventDefault(); back(); }
});

window.addEventListener("hashchange", () => {
  if (_suppressHash) return;
  const h = parseHash();
  if (h) {
    // v1.17.0（R16-②）：**页面内**跳到 `#ask?thread=…` 也要能打开会话。
    // 旧实现只在模块加载时读一次深链（DEEPLINK_THREAD），二跳之后就失效（点历史/回退都打不开）。
    const p = Object.fromEntries(h.params);
    if (h.view === "ask" && p.thread) window.__zjnoteThread = String(p.thread);
    go(h.view, p);
  }
});

// ---- 历史栈（v1.2.0）：任何视图跳转都可原路返回，且保留各自视图状态
const STACK_KEY = "zjnote.navstack";

function loadStack() {
  try { return JSON.parse(sessionStorage.getItem(STACK_KEY) || "[]"); } catch (e) { return []; }
}

function saveStack(st) {
  try { sessionStorage.setItem(STACK_KEY, JSON.stringify(st.slice(-30))); } catch (e) {}
}

export function back() {
  const st = loadStack();
  if (st.length < 2) { go("papers"); return; }
  st.pop();
  const prev = st[st.length - 1];
  saveStack(st);
  applyView(prev.view, prev.params || {});
}

function applyView(view, params) {
  writeHash(view, params);
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
  current = view;
  try { localStorage.setItem("zjnote.view", view); } catch (e) {}
  renderCrumb(view, params);
  collapseBars();
  try { VIEWS[view].show && VIEWS[view].show(params || {}); } catch (err) { logErr("view", err && err.message, view); }
  // 回归守卫：任何时刻只能有一个视图可见（曾因无条件 display:flex 导致"页面串台"）
  setTimeout(() => {
    const visible = [...document.querySelectorAll(".view")]
      .filter((el) => el.offsetParent !== null || getComputedStyle(el).display !== "none")
      .map((el) => el.id);
    if (visible.length > 1) logErr("views", `多个视图同时可见: ${visible.join(",")}`, view);
  }, 300);
  layoutProbe(view);
  measureProbe(view);
}

/** ?probe=1 时把关键几何写入隐藏节点，供无头审计读取（解决"截图与 DOM 不一致"） */
/** ?probe=2：量测类探针（V5 同屏率 / V7 空白列），结果写进 #__probe。
 *  必须**等到数据就绪**再量：阅读器 show() 是异步的，旧实现 setTimeout(0) 时右栏还是空的，
 *  于是探针永远读不到数字（历史缺陷「probe=2 不输出」的根因）。 */
const PROBE_FLAG = (() => {
  // 必须**在启动时**读一次：applyView 里 writeHash() 会把 hash 重写成只含 doc/page，
  // probe 参数当场消失（历史缺陷「probe=2 不输出」的第二个根因）。
  try {
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    const v = q.get("probe");
    if (v) return v;
  } catch (e) { /* 忽略 */ }
  return new URLSearchParams(String(location.search || "").slice(1)).get("probe") || "";
})();

// v1.25.0：把探针开关暴露出来，门禁/排障可直接验证"这次加载到底有没有开探针"
// （之前只能从"#__probe 有没有内容"倒推，判断不了是没开还是开了没写）。
try { window.__probeFlag = PROBE_FLAG; } catch (e) { /* 忽略 */ }

// v1.16.1（R15-2）：启动时捕获 `thread=`（writeHash 之后 hash 里只剩 view，运行期读不到）
window.__zjnoteThread = (() => {
  try {
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    return q.get("thread") || "";
  } catch (e) { return ""; }
})();

window.__zjnoteFocusBlock = (() => {
  try {
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    return q.get("focus") || "";
  } catch (e) { return ""; }
})();
window.__zjnoteFocusHint = (() => {
  try {
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    return Number(q.get("hint")) || 0.5;
  } catch (e) { return 0.5; }
})();

const FOCUS_BLOCK = (() => {
  // 同 PROBE_FLAG：writeHash() 会把 hash 重写成只含 doc/page → 必须启动时读一次
  try {
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    const b = q.get("focus");
    if (b) return { block: b, hint: Number(q.get("hint")) || 0.5 };
  } catch (e) { /* 忽略 */ }
  return null;
})();

let _probeOwner = "";
function measureProbe(view) {
  if (PROBE_FLAG !== "2") return;
  // v1.12.0：**一次页面加载只允许一个视图拥有探针输出**。
  // 根因记录：V10 的真点「提问」会触发 applyView("ask")，那条路径会再调一次 measureProbe，
  // 而 ask 侧 ready() 立即为真（120ms）→ 叠加写入 #__probe，把阅读器那一份**覆盖掉**，
  // 表现为"阅读器探针无输出/视图写成 ask"（本轮调试踩了 40 分钟）。
  // v1.25.0：**深链视图（reader/survey）允许抢回探针所有权**。
  // 根因：启动时若先 applyView("papers")（落地页是文献池 / 健康检查失败回退），
  // `_probeOwner` 就被 "papers" 占住；随后深链打开阅读器时这里直接 return，
  // `#__probe` 永远不出现 → `render.reader()` 报"探针无输出"，ui 门 13 条级联假红。
  // 约定：papers 之类"通用视图"不锁所有权，reader/survey 这种被量测的视图可以接管。
  if (_probeOwner && _probeOwner !== view) {
    if (view !== "reader" && view !== "survey") return;
  }
  _probeOwner = view;
  const t0 = Date.now();
  // v1.25.0：**探针必须有输出**。旧实现里 tick() 只要在任一 await 上卡住，
  // `#__probe` 就永远不出现，量测侧只能报"探针无输出"，分不清"没开/卡住/写错"。
  // 这里加 20s 看门狗：到点无论进行到哪一步，都把 `stage` 写出去（含超时标记）。
  let _wrote = false;
  let _stage = "init";
  const _wd = setTimeout(() => {
    if (_wrote) return;
    try {
      write({ view, timeout: true, stage: _stage, waited_ms: Date.now() - t0 });
    } catch (e) { /* 忽略 */ }
  }, 20000);
  const write = (out) => {
    _wrote = true;
    try { clearTimeout(_wd); } catch (e) { /* 忽略 */ }
    let box = document.getElementById("__probe");
    if (!box) {
      box = document.createElement("div");
      box.id = "__probe";
      box.hidden = true;
      document.body.appendChild(box);
    }
    box.textContent = JSON.stringify(out);
    document.title = "probe:" + JSON.stringify(out).slice(0, 400);
  };
  const ready = () => {
    if (view === "reader") {
      return typeof window.__readerMeasure === "function"
        && document.querySelectorAll("#r-rail .pair[data-sent]").length > 0;
    }
    if (view === "survey") {
      // 综述页：正文与左侧切片栏都要渲染完再量，否则 rects 是"半渲染"布局（W3 曾整片误判）
      const body = document.getElementById("s-body");
      const slices = document.getElementById("s-slices");
      return !!body && body.children.length > 2 && !!slices && slices.children.length > 0;
    }
    return true;
  };
  const tick = async () => {
    _stage = "wait-ready";
    if (!ready() && Date.now() - t0 < 12000) { setTimeout(tick, 250); return; }
    _stage = "health";
    // v1.16.0（R14-P0）：每个视图都带"构建指纹"三件套，供 V27 门禁判"用户手里是不是新前端"。
    let health = null;
    try { health = await fetch("/api/v1/health", { cache: "no-store" }).then((r) => r.json()); }
    catch (e) { health = { error: String((e && e.message) || e) }; }
    const badge = document.getElementById("build-badge");
    const bodyTxt = (document.body && document.body.innerText) || "";
    const out = { view, waited_ms: Date.now() - t0,
      build: { page: (typeof window !== "undefined" && window.__zjnoteBuild) || "",
               server: (health && health.build) || "",
               version: (health && health.version) || "",
               badge: badge ? badge.textContent.trim() : "",
               undefined_hits: (bodyTxt.match(/\bundefined\b/g) || []).length,
               health_error: health && health.error ? String(health.error) : "" },
      vw: { clientWidth: document.documentElement.clientWidth,
            innerWidth: window.innerWidth, dpr: window.devicePixelRatio || 1,
            screen: `${screen.width}x${screen.height}` } };
    if (view === "ask") {
      // W9c（v1.11.0）：对话流——user/assistant 成对、每条回答有「追问」按钮与引用计数
      try {
        const msgs = [...document.querySelectorAll("#a-out .ask-msg")];
        out.ask = {
          msgs: msgs.length,
          user: msgs.filter((m) => m.classList.contains("user")).length,
          assistant: msgs.filter((m) => m.classList.contains("assistant")).length,
          followups: document.querySelectorAll("#a-out [data-followup]").length,
          withCites: msgs.filter((m) => m.querySelector(".cite")).length,
          conf: document.querySelectorAll("#a-out .ask-msg .meta .conf").length,
        };
      } catch (e) { out.ask = { error: String((e && e.message) || e) }; }
      // V26（v1.15.0，R13-3）：问答页必须能看见"谁答的"、能就地切换（写回全局 ask 路由），
      // 且任务条不得把当前视图的任务算成"后台任务"。
      try {
        out.route = (typeof window.__askRouteProbe === "function")
          ? await window.__askRouteProbe() : { error: "缺 __askRouteProbe" };
      } catch (e) { out.route = { error: String((e && e.message) || e) }; }
      try {
        out.tasks = (typeof window.__taskState === "function")
          ? await window.__askTaskProbe() : { error: "缺 __taskState" };
      } catch (e) { out.tasks = { error: String((e && e.message) || e) }; }
    }
    // R15（v1.16.1）：图卡指纹 + 热区提示 + 译文完整性（都走页面内实测）
    if (view === "reader") {
      _stage = "reader-probes";
      try {
        out.fig = (typeof window.__figProbe === "function") ? await window.__figProbe() : { error: "缺 __figProbe" };
      } catch (e) { out.fig = { error: String((e && e.message) || e) }; }
      try {
        out.trans = (typeof window.__transProbe === "function") ? window.__transProbe() : { error: "缺 __transProbe" };
      } catch (e) { out.trans = { error: String((e && e.message) || e) }; }
      try {
        out.v31 = (typeof window.__hoverProbe === "function") ? window.__hoverProbe() : { error: "缺 __hoverProbe" };
      } catch (e) { out.v31 = { error: String((e && e.message) || e) }; }
      // V42（v1.19.0，R18-①）：热区分层与覆盖（大框不许盖住小框）
      try {
        out.v42 = (typeof window.__figLayersProbe === "function")
          ? await window.__figLayersProbe(14000) : { error: "缺 __figLayersProbe" };
      } catch (e) { out.v42 = { error: String((e && e.message) || e) }; }
    }
    // W15（v1.12.0）：文献池「已译」筛选必须**真的生效**（此前 select 有值却从不传进 API）
    if (view === "papers") {
      // V40（v1.18.0，R17-③）：学科分类徽章 / 手动分类面板（必须在筛选动作之前量）
      try {
        out.tax = (typeof window.__taxProbe === "function")
          ? window.__taxProbe() : { error: "缺 __taxProbe" };
      } catch (e) { out.tax = { error: String((e && e.message) || e) }; }
      try {
        out.w15 = (typeof window.__papersFilter === "function")
          ? await window.__papersFilter("1") : { error: "缺 __papersFilter" };
      } catch (e) { out.w15 = { error: String((e && e.message) || e) }; }
      // W64（v1.29.0，P6/P7）：排序真的生效 + 「一周内上新」徽标与服务端 `is_new` 一致。
      // 先把译文筛选放回"全部"，否则量到的是子集，顺序断言会失真。
      try {
        if (typeof window.__papersFilter === "function") await window.__papersFilter("");
        out.w64 = (typeof window.__papersSort === "function")
          ? await window.__papersSort("year:asc") : { error: "缺 __papersSort" };
      } catch (e) { out.w64 = { error: String((e && e.message) || e) }; }
    }
    // V41（v1.18.0，R17-③）：综述页的「我的分类 / 学科切片 / 旧切片」分组
    if (view === "survey") {
      try {
        out.kinds = (typeof window.__surveyKindProbe === "function")
          ? window.__surveyKindProbe() : { error: "缺 __surveyKindProbe" };
      } catch (e) { out.kinds = { error: String((e && e.message) || e) }; }
    }
    // W16（v1.12.0）：每日推荐历史——可回看、回看是全信息、可删除
    if (view === "recommend") {
      try {
        out.w16 = (typeof window.__recHistProbe === "function")
          ? await window.__recHistProbe() : { error: "缺 __recHistProbe" };
      } catch (e) { out.w16 = { error: String((e && e.message) || e) }; }
    }
    // W9d/W9e（v1.12.0）：问答历史可删 + 回看全信息
    if (view === "ask") {
      try {
        out.w9 = (typeof window.__askProbe === "function")
          ? await window.__askProbe() : { error: "缺 __askProbe" };
      } catch (e) { out.w9 = { error: String((e && e.message) || e) }; }
      // R15（v1.16.1）：历史回看留痕（每条 assistant 消息都要能看出用的哪个模型/思考档）
      try {
        if ((window.__zjnoteThread || "") && typeof window.__historyProbe === "function") {
          out.history = await window.__historyProbe();
        }
      } catch (e) { out.history = { error: String((e && e.message) || e) }; }
    }
    if (view === "reader") {
      // 量测由 reader 模块自己做（需要 ctx / PV 的坐标换算），探针只负责取结果
      const m = window.__readerMeasure ? await window.__readerMeasure() : null;
      if (m && m.v5 === undefined && (m.pairs !== undefined || m.error)) out.v5 = m;
      else out.v5 = m;
      if (m && m.v6) out.v6 = m.v6;
    }
    if (view === "reader") {
      // T6 验收：卡片四按钮必须"绑上了处理器 + 能解析出卡片"，提问还要能跳到问答页并预填。
      // 历史缺陷：bindCardActions 用 closest(".card")（真实 class 是 .par）→ card=null →
      // 四个按钮全部静默失效，肉眼只能发现"提问没反应"。真点"重译"会触发一次翻译（慢+花钱），
      // 所以这里做结构断言 + 只真点"提问"（安全、可观察）。
      // W3 DOM 侧：卡片里的元素不得横向溢出（视觉子代理上一轮判过 R4：表格压成一行）
      const rail = document.getElementById("r-rail");
      const cards = rail ? [...rail.querySelectorAll(".par")] : [];
      let overflow = 0;
      const offenders = [];
      for (const c of cards) {
        const worst = [c, ...c.querySelectorAll("pre, .tgt, .src")].find(
          (el) => el.scrollWidth > el.clientWidth + 2);
        if (worst) {
          overflow += 1;
          if (offenders.length < 3) {
            offenders.push({ block: c.dataset.blockId, tag: worst.tagName.toLowerCase(),
                             sw: worst.scrollWidth, cw: worst.clientWidth });
          }
        }
      }
      out.v11 = { cards: cards.length, overflow_x: overflow, offenders };
      // V21（新，v1.13.0）：点正文/点卡后，卡片顶距译文栏顶 18%±4% 且源块完整可见
      try {
        out.v21 = (typeof window.__v21Probe === "function")
          ? await window.__v21Probe(3) : { error: "缺 __v21Probe" };
      } catch (e) { out.v21 = { error: String((e && e.message) || e) }; }
      // V19（新，v1.13.0）：块-卡一致（该出卡的块不能少）
      try {
        out.v19 = (typeof window.__v19Probe === "function")
          ? await window.__v19Probe() : { error: "缺 __v19Probe" };
      } catch (e) { out.v19 = { error: String((e && e.message) || e) }; }
      // V22（新，v1.13.0）：滚轮互不干扰 + 「跟译」开关联动
      try {
        out.v22 = (typeof window.__v22Probe === "function")
          ? await window.__v22Probe() : { error: "缺 __v22Probe" };
      } catch (e) { out.v22 = { error: String((e && e.message) || e) }; }
      // V17（新，v1.12.0）：位置刻度唯一（同一页不得出现两个相同的百分比）
      try {
        const marks = [...document.querySelectorAll("#r-rail .posmark")].map((el) => el.textContent.trim());
        const uniq = new Set(marks).size === marks.length;
        out.v17 = { marks: marks.length, unique: uniq,
                    dupSamples: uniq ? [] : marks.filter((m, i) => marks.indexOf(m) !== i).slice(0, 3) };
      } catch (e) { out.v17 = { error: String((e && e.message) || e) }; }
      // V18（新，v1.12.0）：点可见卡不得滚动（调用 reader 的专用 hook，避免探针内直接派发 click 的竞态）
      try {
        if (typeof window.__v18ClickProbe === "function") {
          out.v18 = await window.__v18ClickProbe(3);      // 已改为 async（要等平滑滚动落定）
        }
        else out.v18 = { error: "缺 __v18ClickProbe" };
      } catch (e) { out.v18 = { error: String((e && e.message) || e) }; }
      // V16（新，v1.11.0）：引用上标化 + 标题卡不留空（跨论文视觉复核 M1/M2 的机械代理）
      try {
        let bareRefs = 0, supRefs = 0, emptyTitleCards = 0;
        for (const el of document.querySelectorAll("#r-rail .tgt")) {
          // 去掉已渲染的上标后再看还剩多少裸 [n]
          const clone = el.cloneNode(true);
          clone.querySelectorAll("sup.refn").forEach((x) => x.remove());
          supRefs += el.querySelectorAll("sup.refn").length;
          bareRefs += (String(clone.textContent || "").match(/\[\d{1,3}\]/g) || []).length;
        }
        for (const c of document.querySelectorAll("#r-rail .par.heading, #r-rail .par.title, #r-rail .par.caption")) {
          const txt = String(((c.querySelector(".tgt") || {}).textContent) || "").trim();
          if (!txt || txt === "（未译）") emptyTitleCards += 1;
        }
        // 取景用：含引用上标的卡 / 标题卡的 DOM 矩形（视觉证据必须按元素矩形裁，不能猜坐标）
        const rectOf2 = (el) => {
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
        };
        const refCard = document.querySelector("#r-rail .tgt sup.refn")?.closest(".par");
        const titleCard = [...document.querySelectorAll("#r-rail .par.heading, #r-rail .par.title")]
          .find((c) => c.offsetHeight > 0);
        out.v16rects = { ref: rectOf2(refCard), title: rectOf2(titleCard),
                         refId: refCard ? refCard.dataset.blockId : null,
                         titleId: titleCard ? titleCard.dataset.blockId : null };
        out.v16 = { bareRefs, supRefs, emptyTitleCards,
                    cards: document.querySelectorAll("#r-rail .par").length };
      } catch (e) { out.v16 = { error: String((e && e.message) || e) }; }
      // V15（v1.11 起，v1.13 重定义）：悬停不联动；点一张"看不全的卡"必须把它送到
      // 最佳阅读位置（18%±5%，夹住按夹住判）、高亮卡 == 被点的卡、重复点击幂等。
      // 量测逻辑下放到 reader（那里能切 st.measuring 用 instant 滚动）。
      try {
        out.v15 = typeof window.__v15Probe === "function"
          ? await window.__v15Probe() : { error: "缺 __v15Probe" };
      } catch (e) { out.v15 = { error: String((e && e.message) || e) }; }
      // W13（新，v1.10.0）：标题/题注层级——必须与正文有可量的差异
      try {
        const sz = (sel) => {
          const el = document.querySelector(sel);
          return el ? parseFloat(getComputedStyle(el).fontSize) || 0 : 0;
        };
        const bodySize = sz("#r-rail .par .tgt") || sz("#r-rail .par .para");
        const headSize = sz("#r-rail .par.heading .tgt") || sz("#r-rail .par.heading .para");
        const capEl = document.querySelector("#r-rail .par.caption .tgt");
        const capStyle = capEl ? getComputedStyle(capEl) : null;
        const capBg = (() => {
          const c = document.querySelector("#r-rail .par.caption");
          return c ? getComputedStyle(c).backgroundColor : "";
        })();
        const rectOf = (el) => {
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { x: Math.round(r.left), y: Math.round(r.top),
                   w: Math.round(r.width), h: Math.round(r.height) };
        };
        const hCards = [...document.querySelectorAll("#r-rail .par.heading, #r-rail .par.title")];
        const cCards = [...document.querySelectorAll("#r-rail .par.caption")];
        const runinCards = [...document.querySelectorAll("#r-rail .runin")]
          .map((el) => (el.closest(".par") || {}).dataset?.blockId || null);
        const firstRunin = document.querySelector("#r-rail .runin");
        out.w13rects = { runinRect: rectOf(firstRunin ? (firstRunin.closest(".par") || firstRunin) : null),
                         runinCards,
                         heading: rectOf(hCards[0]), headingCount: hCards.length,
                         headingId: hCards[0] ? hCards[0].dataset.blockId : null,
                         caption: rectOf(cCards[0]), captionCount: cCards.length,
                         captionId: cCards[0] ? cCards[0].dataset.blockId : null };
        const runins = [...document.querySelectorAll("#r-rail .runin")];
        out.w13 = { runins: runins.length,
                    runinSize: runins.length ? parseFloat(getComputedStyle(
                      runins[0].querySelector(".rt") || runins[0]).fontSize) || 0 : 0,
                    headings: document.querySelectorAll("#r-rail .par.heading").length,
                    captions: document.querySelectorAll("#r-rail .par.caption").length,
                    bodySize, headSize,
                    capItalic: capStyle ? capStyle.fontStyle === "italic" : null,
                    capSize: capStyle ? parseFloat(capStyle.fontSize) : 0, capBg };
      } catch (e) { out.w13 = { error: String((e && e.message) || e) }; }
      // V24（v1.14.0）：**首跳即中文**——不点任何按钮，卡片里必须已有中文译文。
      try {
        const cards = [...document.querySelectorAll("#r-rail .par")].filter((c) => c.offsetParent !== null);
        const withZh = cards.filter((c) => /[\u4e00-\u9fff]/.test(String(c.textContent || "")));
        out.v24 = { cards: cards.length, zhCards: withZh.length,
                    status: String((document.querySelector("#r-status") || {}).textContent || "").slice(0, 60) };
      } catch (e) { out.v24 = { error: String((e && e.message) || e) }; }
      // W12（新，v1.10.0）：图表单元结构——表格卡必须是真 <table> 且行数 ≥2；无框表退化时至少 2 行
      try {
        if (typeof window.__zjnoteHydrateHeaders === "function") {
          await window.__zjnoteHydrateHeaders();
          await new Promise((r) => setTimeout(r, 250));
          await window.__zjnoteHydrateHeaders();
          await new Promise((r) => setTimeout(r, 150));
        }
      } catch (e) { /* 忽略 */ }
      try {
        const cards = [...document.querySelectorAll("#r-rail .par.table")];
        let withTable = 0, badRows = 0, badCols = 0, simpleOnly = 0;
        const bad = [];
        for (const c of cards) {
          const el = c.querySelector("table.tbl-card");
          const wrap = c.querySelector(".tbl-wrap");
          if (!el) {
            const pre = c.querySelector("pre.raw-table");
            if (pre && String(pre.textContent || "").split("\n").filter((x) => x.trim()).length >= 2) {
              simpleOnly += 1;
            } else {
              bad.push({ block: c.dataset.blockId, why: "既无表格也无多行原文" });
            }
            continue;
          }
          withTable += 1;
          const trs = [...el.querySelectorAll("tbody tr")].length;
          const cols = Number(wrap && wrap.dataset.cols) || 0;
          const ths = [...el.querySelectorAll("thead th")].length;
          if (trs < 2) badRows += 1;
          if (cols >= 2 && ths !== cols) badCols += 1;
          if (trs < 2 || (cols >= 2 && ths !== cols)) {
            bad.push({ block: c.dataset.blockId, trs, ths, cols });
          }
        }
        // 单元格横向溢出（T3）：长单元格必须换行，不许撑出卡边界被裁
        let cellOverflow = 0;
        const clip = [];
        for (const td of document.querySelectorAll("#r-rail table.tbl-card th, #r-rail table.tbl-card td")) {
          if (td.scrollWidth > td.clientWidth + 2) {
            cellOverflow += 1;
            if (clip.length < 3) clip.push({ t: String(td.textContent || "").slice(0, 24),
                                             sw: td.scrollWidth, cw: td.clientWidth });
          }
        }
        // 行高是否随内容撑开（T3 纵向）：单元格 scrollHeight 大于行高 = 压行
        let rowSquash = 0;
        const squash = [];
        for (const tr of document.querySelectorAll("#r-rail table.tbl-card tbody tr")) {
          const h = tr.offsetHeight;
          let need = 0;
          for (const td of tr.children) need = Math.max(need, td.scrollHeight);
          if (need > h + 2) {
            rowSquash += 1;
            if (squash.length < 3) squash.push({ h, need, t: String(tr.textContent || "").slice(0, 20) });
          }
        }
        // W12b：表头译文覆盖（A 档：只译 caption + 表头）
        const wraps = [...document.querySelectorAll("#r-rail .tbl-wrap")];
        out.w12dbg = wraps.map((w) => ({ cols: w.dataset.cols, rows: w.dataset.rows,
                                         th: w.querySelectorAll("thead th").length }));
        // 只统计**非空表头**：空 <th> 本来就没有译文，计入分母会把覆盖率算低（实测 2401.02669 p6 假性 2/4）
        const ths = [...document.querySelectorAll("#r-rail table.tbl-card thead th")]
          .filter((th) => String(th.textContent || "").trim().length > 0);
        const thZh = ths.filter((th) => (th.querySelector(".th-zh") || {}).textContent).length;
        // caption 译文：题注卡里出现中文即算有译文（caption 块走正常块翻译）
        const caps = [...document.querySelectorAll("#r-rail .par.caption")];
        const capZh = caps.filter((c) => /[\u4e00-\u9fff]/.test(String((c.querySelector(".tgt") || {}).textContent || ""))).length;
        // 表头单词是否被拆（W12c）：th 宽度装不下最长的表头单词 ⇒ 会被切断
        const narrow = [];
        for (const th of ths) {
          // 只量**英文表头行**：`.th-zh` 是中文译文（display:block），混进 textContent 后
          // 会被当成"超长单词"（"Success成功率" 9 字 → 误判列过窄，v1.12.0 实测假红一次）。
          const en = th.cloneNode(true);
          en.querySelectorAll(".th-zh").forEach((x) => x.remove());
          const word = String(en.textContent || "").trim().split(/\s+/)[0] || "";
          if (word.length >= 5 && th.clientWidth > 0 && th.clientWidth < word.length * 7) {
            narrow.push({ w: word, cw: th.clientWidth });
          }
        }
        // 图单元（figure）：必须带 data-fig 且题注有中文译文
        const figCards = [...document.querySelectorAll("#r-rail .par[data-fig]")];
        const figZh = figCards.filter((c) => /[\u4e00-\u9fff]/.test(
          String((c.querySelector(".tgt") || {}).textContent || ""))).length;
        const firstTblCard = document.querySelector("#r-rail .par.table");
        // W12i（v1.13.0，T8）：跨栏宽表必须**只有一张卡**且列数够、够宽
        try {
          const railEl = document.getElementById("r-rail");
          const railW = railEl ? railEl.getBoundingClientRect().width : 0;
          const tblCards = [...document.querySelectorAll("#r-rail .tbl-wrap")].map((w) => {
            const t = w.querySelector("table.tbl-card");
            const cs = t ? getComputedStyle(t) : null;
            const r = w.getBoundingClientRect();
            return {
              block: t ? (t.dataset.block || null) : null,
              cols: Number((w.dataset.cols || (t && t.dataset.cols) || 0)) || 0,
              rows: Number(w.dataset.rows || 0) || 0,
              width: Math.round(r.width),
              w: railW ? +(r.width / railW).toFixed(3) : 0,
              layout: cs ? cs.tableLayout : "",
            };
          });
          out.w12i = (out.w12i || {});
          out.w12i.tblCards = tblCards;
          out.w12i.tblMaxCols = tblCards.reduce((m, t) => Math.max(m, t.cols || 0), 0);
          out.w12i.tblWide = tblCards.filter((t) => (t.w || 0) >= 0.75).length;
        } catch (e) { out.w12i = { error: String((e && e.message) || e) }; }
        // W12h（v1.12.0，F4）：跨栏大表必须比单栏宽——量"表卡宽度 / 正文栏宽"的比值
        out.w12h = (() => {
          const rail = document.getElementById("r-rail");
          const card = document.querySelector("#r-rail .par.table");
          if (!rail || !card) return null;
          const cr = card.getBoundingClientRect();
          const rr = rail.getBoundingClientRect();
          return { card_w: Math.round(cr.width), rail_w: Math.round(rr.width),
                   ratio: rr.width ? +(cr.width / rr.width).toFixed(3) : 0,
                   block: card.dataset.blockId || null };
        })();
        out.w12rect = (() => {
          if (!firstTblCard) return null;
          const r = firstTblCard.getBoundingClientRect();
          return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
                   block: firstTblCard.dataset.blockId || null };
        })();
        // W12e（v1.12.0）：图卡必须**真的带图**（v1.11 只有"图"角标，用户实测"读图效果差"）
        const figBoxes = figCards.map((c) => {
          const box = c.querySelector(".figbox");
          const img = box ? box.querySelector("img") : null;
          const r = img ? img.getBoundingClientRect() : null;
          return {
            block: c.dataset.blockId || null,
            has_box: !!box,
            has_img: !!img,
            src: img ? String(img.getAttribute("src") || "").slice(0, 120) : "",
            w: r ? Math.round(r.width) : 0,
            h: r ? Math.round(r.height) : 0,
            natural: img ? `${img.naturalWidth}x${img.naturalHeight}` : "",
            loaded: img ? (img.complete && img.naturalWidth > 0) : false,
            full: !!(box && box.classList.contains("full")),
            btn: !!(box && box.querySelector('[data-act="figtext"]')),
          };
        });
        out.w12e = {
          figCards: figCards.length,
          withImg: figBoxes.filter((x) => x.has_img).length,
          loaded: figBoxes.filter((x) => x.loaded).length,
          fullSpan: figBoxes.filter((x) => x.full).length,
          withBtn: figBoxes.filter((x) => x.btn).length,
          detail: figBoxes.slice(0, 4),
        };
        // W12f（v1.12.0）：图内文字热区（VLM 跑的，验一次"真的能读图"）
        try {
          // 第四十四轮 A5d：预算 8s → **30s**。冷缓存首次"识别+翻译+铺热区"实测 ~12s
          //（`ml.efficiency/2609.30998 p13` 两张卡各一次），8s 会在铺之前就放弃 ⇒
          // `__figStatus` 根本没被赋值，W66 把"探针太急"读成"前端没口径拆分"。
          out.w12f = (typeof window.__figTextProbe === "function")
            ? await window.__figTextProbe(30000) : { error: "缺 __figTextProbe" };
        } catch (e) { out.w12f = { error: String((e && e.message) || e) }; }
        out.w12 = { figUnits: figCards.length, figZh,
                    thNarrow: narrow.length, thNarrowDetail: narrow.slice(0, 3),
                    cards: cards.length, withTable, simpleOnly, badRows, badCols,
                    cellOverflow, cellClips: clip, rowSquash, squash,
                    th: ths.length, thZh, caption: caps.length, captionZh: capZh,
                    bad: bad.slice(0, 4) };
      } catch (e) { out.w12 = { error: String((e && e.message) || e) }; }
      // V13（新，v1.10.0）：工具条绑定审计——通读按钮曾"没人绑"却无门禁能发现（E35）
      try {
        const tb = (window.__zjnoteToolbarAudit && window.__zjnoteToolbarAudit()) || null;
        out.toolbar = tb;
      } catch (e) { out.toolbar = { error: String((e && e.message) || e) }; }
      // V12b：对齐在"译文到达 → 重绘"之后仍然成立（视觉专员实测过 Δy≈255px 的场景）
      try {
        if (FOCUS_BLOCK && FOCUS_BLOCK.block && typeof window.__zjnoteRailRerender === "function") {
          const gap0 = window.__zjnoteAlignGap(FOCUS_BLOCK.block);
          window.__zjnoteRailRerender();
          const gap1 = window.__zjnoteAlignGap(FOCUS_BLOCK.block);
          out.v12b = { block: FOCUS_BLOCK.block, before: gap0, after: gap1 };
        }
      } catch (e) { out.v12b = { error: String((e && e.message) || e) }; }
      // C3 视觉验收：URL 带 &focus=<blockId> 时先把该段对齐定格（instant），再截图
      try {
        const fid = FOCUS_BLOCK && FOCUS_BLOCK.block;
        if (fid && typeof window.__readerFocus === "function") {
          const res = window.__readerFocus(fid, FOCUS_BLOCK.hint);
          out.focused = { block: fid, ok: !!(res && res.ok) };
          await new Promise((r) => setTimeout(r, 350));
        }
      } catch (e) { out.focused = { error: String((e && e.message) || e) }; }
      // V14（新，v1.10.0）：通读连续跨页——当前页起 3 页，滚到底再续 3 页
      try {
        if (typeof window.__flowInfo === "function") {
          const before = window.__flowInfo();
          window.__flowScrollBottom();
          await new Promise((r) => setTimeout(r, 400));
          const after = window.__flowInfo();
          // V14b：通读纯净度——英文 src 必须不可见、不得有 raw 表格/代码块、每段必须有中文
          const flowEl = document.getElementById("r-flow");
          const srcVisible = [...(flowEl ? flowEl.querySelectorAll(".flowp .src") : [])]
            .filter((el) => el.offsetParent !== null).length;
          const rawBlocks = flowEl ? flowEl.querySelectorAll("pre.flow-table, pre.flow-code").length : -1;
          const paras = [...(flowEl ? flowEl.querySelectorAll(".flowp") : [])];
          const noZh = paras.filter((el) => !/[\u4e00-\u9fff]/.test(String(el.textContent || ""))).length;
          // （noZh 判定保持宽松：标注行也算"有中文"）
          // 低中文占比段落（公式/英文残片）也必须为 0：通读=只看译文
          const visText = (el) => {
            // 只算可见译文：`.src` 是 display:none 的英文原文，textContent 仍会算进去（假阳性）
            const src = el.querySelector(".src");
            const all = String(el.textContent || "");
            return src ? all.replace(String(src.textContent || ""), "") : all;
          };
          const lowCjk = paras.filter((el) => {
            const t = visText(el);
            if (t.length <= 20) return false;
            const c = (t.match(/[\u4e00-\u9fff]/g) || []).length;
            return c / t.length < 0.15;
          }).length;
          out.v14 = { before, after, purity: { srcVisible, rawBlocks, paras: paras.length, noZh, lowCjk,
                                                notes: flowEl ? flowEl.querySelectorAll(".flownote").length : 0 } };
        }
      } catch (e) { out.v14 = { error: String((e && e.message) || e) }; }
      // V13b（新）：真点一次「通读」——只查"有没有绑"不够，还要证明"点了真能用"（E35 的 ①）
      try {
        const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
        const flowBtn = document.querySelector('#r-mode-seg button[data-mode="flow"]');
        const cmpBtn = document.querySelector('#r-mode-seg button[data-mode="compare"]');
        const view = document.getElementById("view-reader");
        const flowEl = document.getElementById("r-flow");
        const before = view && view.dataset.mode;
        if (flowBtn) {
          flowBtn.click();
          await sleep(600);
          const flowOn = view && view.dataset.mode;
          out.flowSwitch = {
            before, after: flowOn,
            flowBlocks: flowEl ? flowEl.children.length : -1,
            flowHidden: flowEl ? !!flowEl.hidden : null,
            ok: flowOn === "flow" && !!flowEl && !flowEl.hidden && flowEl.children.length > 0,
          };
          if (cmpBtn) { cmpBtn.click(); await sleep(600); }
          out.flowSwitch.restored = view && view.dataset.mode;
        } else {
          out.flowSwitch = { error: "没找到通读按钮" };
        }
      } catch (e) { out.flowSwitch = { error: String((e && e.message) || e) }; }
      // 卡间距一致性（视觉验收 R3）：相邻可见卡之间的竖直间隔
      const gaps = [];
      const vis = cards.filter((c) => c.offsetParent !== null);
      for (let i = 1; i < vis.length; i++) {
        const a = vis[i - 1].getBoundingClientRect();
        const b = vis[i].getBoundingClientRect();
        gaps.push(Math.round(b.top - a.bottom));
      }
      out.v12 = { visible: vis.length, gaps,
                  gap_max: gaps.length ? Math.max(...gaps) : 0,
                  gap_min: gaps.length ? Math.min(...gaps) : 0 };

      const card = document.querySelector("#r-rail .par");
      const acts = {};
      for (const name of ["retrans", "note", "ask", "copy"]) {
        const btn = card && card.querySelector(`[data-act="${name}"]`);
        acts[name] = {
          present: !!btn,
          bound: !!(btn && typeof btn.onclick === "function"),
          card: !!(btn && btn.closest(".par")),
        };
      }
      let askJump = null;
      const askBtn = card && card.querySelector('[data-act="ask"]');
      if (askBtn) {
        const before = location.hash;
        try { askBtn.click(); } catch (e) { askJump = { error: String(e && e.message || e) }; }
        await new Promise((r) => setTimeout(r, 320));
        const q = document.querySelector("#a-q");
        askJump = Object.assign(askJump || {}, {
          changed: location.hash !== before,
          hash: location.hash.slice(0, 32),
          prefilled: !!(q && q.value && q.value.trim().length > 10),
          ctx: (window.__askCtxLast || null),
        });
        if (location.hash !== before) history.replaceState(null, "", before);
      }
      out.v10 = { acts, askJump };
    }
    if (view === "settings") {
      // V8：徽章文本必须与 API 的 has_key 一致（历史缺陷：官方已配密钥却显示"未配置"）
      const cards = [...document.querySelectorAll("#set-provider-list .prov")];
      const mism = [];
      const rows = cards.map((el) => {
        const prof = el.dataset.p || "";
        const badges = [...el.querySelectorAll(".badge")].map((b) => (b.textContent || "").trim());
        const keyBadge = badges[0] || "";
        const linked = /已配置/.test(keyBadge);
        return { profile: prof, key_badge: keyBadge,
                 connect_badge: badges[1] || "", linked };
      });
      try {
        const r = await fetch("/api/v1/settings");
        const d = await r.json();
        const byProfile = new Map((d.providers || []).map((p) => [p.profile, p]));
        for (const row of rows) {
          const p = byProfile.get(row.profile);
          if (!p) continue;
          if (!!p.has_key !== row.linked) {
            mism.push({ profile: row.profile, api_has_key: !!p.has_key, badge: row.key_badge });
          }
        }
      } catch (e) {
        out.v8_error = String((e && e.message) || e);
      }
      out.v8 = { providers: rows.length, rows, mismatched: mism };
    }
    if (view === "survey") {
      // v1.10.0 三栏结构量测（W10）：DOM 顺序 + 三栏矩形 + top 对齐 + 目录条目 + 控件归属
      try {
        const box = (el) => {
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { x0: Math.round(r.left), x1: Math.round(r.right),
                   y0: Math.round(r.top), y1: Math.round(r.bottom), w: Math.round(r.width) };
        };
        const left = document.querySelector("#s-left") || document.querySelector(".sv-side");
        const main = document.querySelector("#s-main") || document.querySelector(".sv-main");
        const right = document.querySelector("#s-info");
        const tocLinks = document.querySelectorAll("#s-info .toc a").length;
        const barSelect = document.querySelectorAll("#s-main .sv-bar select").length
          + document.querySelectorAll("#s-body > select").length;
        // v1.22.0（R21-④）：版本选择器从原生 <select> 换成自绘列表（`.vpick`：按钮 + 菜单，
        // 因为置顶按钮要放进列表里）。门禁要的是"左栏必须有版本/领域选择控件"，
        // 所以这里把新控件一起算上——否则会把"控件换了外壳"误判成"控件不见了"。
        const leftSelect = document.querySelectorAll(
          "#s-left select, .sv-side select, #s-left .vpick, #s-left #s-runs").length;
        const all = [...document.querySelectorAll("#view-survey > *")].map(
          (el) => el.id || el.className.split(" ").pop());
        out.struct = {
          order: all, left: box(left), main: box(main), right: box(right),
          toc: tocLinks, barSelect, leftSelect,
          rightHidden: !!(right && right.hidden),
          narrow: window.matchMedia("(max-width: 1279px)").matches,
        };
        // 正文"文本行宽占比"（DOM 侧，确定性）：像素墨迹密度会随字号/抗锯齿漂移，
        // 而我们真正要断言的是"文字有没有铺满它的容器、容器有没有铺满栏目"。
        const art = document.querySelector("#s-body");
        const paras = [...document.querySelectorAll("#s-body > p")].slice(0, 8);
        const med = (a) => { if (!a.length) return 0;
          const b = [...a].sort((x, y) => x - y);
          return +(b[Math.floor(b.length / 2)]).toFixed(3); };
        const aw = art ? art.getBoundingClientRect().width : 0;
        const pw = [], fill = [];
        for (const el of paras) {
          const box = el.getBoundingClientRect();
          if (!box.width) continue;
          const r = document.createRange(); r.selectNodeContents(el);
          const rects = [...r.getClientRects()].filter((x) => x.width > 0);
          const longest = rects.length ? Math.max(...rects.map((x) => x.width)) : 0;
          pw.push(box.width); fill.push(longest / box.width);
        }
        // 只看"必然换行"的段落（文本自然宽度 > 1.2 倍容器）：短段落本就填不满一行，
        // 拿它当分母会把"宽屏"误判成"没回流"（v1.10.0 踩过）。
        let wrapN = 0, wrapSum = 0;
        for (const el of paras) {
          const box = el.getBoundingClientRect();
          const r = document.createRange(); r.selectNodeContents(el);
          const rects = [...r.getClientRects()].filter((x) => x.width > 0);
          if (!box.width || rects.length < 2) continue;       // 没换行 → 不参与判定
          // 注意：CJK 行内还有 <a class="cite"> 之类的内联元素，Range 会把一行切成多段，
          // 直接取 max(rect.width) 量到的是"最长内联片段"而不是"行宽"（v1.10.0 踩过，fillWrap 假性 0.5）。
          // 这里按 top 聚合成真实行，再取行宽。
          const lines = new Map();
          for (const q of rects) {
            const k = Math.round(q.top / 4);
            const cur = lines.get(k) || { x0: q.left, x1: q.right };
            cur.x0 = Math.min(cur.x0, q.left); cur.x1 = Math.max(cur.x1, q.right);
            lines.set(k, cur);
          }
          const longest = Math.max(...[...lines.values()].map((q) => q.x1 - q.x0));
          wrapN += 1; wrapSum += longest / box.width;
        }
        const _fs = paras.length ? parseFloat(getComputedStyle(paras[0]).fontSize) : 0;
        out.lineFit = { articles: paras.length, artWidth: Math.round(aw),
                        pWidth: Math.round(med(pw)), fill: med(fill),
                        cover: aw ? +((med(pw) / aw)).toFixed(3) : 0,
                        fontSize: _fs || 0,
                        measureEm: _fs ? +((med(pw) / _fs)).toFixed(1) : 0,
                        wrapN, fillWrap: wrapN ? +(wrapSum / wrapN).toFixed(3) : 0 };
      } catch (e) { out.struct = { error: String((e && e.message) || e) }; }
      // W14（v1.11.0）：综述「代表研究」下不得再有"维度/分布"两列表
      try {
        const tables = [...document.querySelectorAll("#s-body table")];
        const dimTables = tables.filter((t) => {
          const head = String((t.querySelector("tr") || {}).textContent || "");
          return head.includes("维度") && head.includes("分布");
        }).length;
        // v1.12.0（S1）：「横向对比」块整块下线，正文里也不得再出现该标题
        const bodyText = String((document.querySelector("#s-body") || {}).textContent || "");
        const cmp = (bodyText.match(/横向对比（由代表论文元数据统计/g) || []).length;
        out.w14 = { tables: tables.length, dimTables, cmp };
      } catch (e) { out.w14 = { error: String((e && e.message) || e) }; }
      const wrap = document.querySelector(".sv-bodywrap");
      const art = document.querySelector("#s-body");
      const info = document.querySelector("#s-info");
      const wb = wrap && wrap.getBoundingClientRect();
      const ab = art && art.getBoundingClientRect();
      const ib = info && !info.hidden ? info.getBoundingClientRect() : null;
      const rr = (el) => el ? { x0: Math.round(el.getBoundingClientRect().left),
                                x1: Math.round(el.getBoundingClientRect().right) } : null;
      // 临时诊断：正文容器与首段/表格的实际矩形（定位"正文为什么没铺满"）
      const kids = [...(art ? art.children : [])].slice(0, 8).map((el) => {
        const r = el.getBoundingClientRect();
        return { tag: el.tagName.toLowerCase(), x0: Math.round(r.left), x1: Math.round(r.right) };
      });
      out.v7dbg = {
        articleCS: art ? { maxWidth: getComputedStyle(art).maxWidth,
                           width: Math.round(art.getBoundingClientRect().width),
                           columns: getComputedStyle(art).columnCount,
                           cls: art.className } : null,
        kids,
      };
      out.v7 = {
        wrap: wb ? Math.round(wb.width) : 0,
        article: ab ? Math.round(ab.width) : 0,
        info: ib ? Math.round(ib.width) : 0,
        bold_blank: wb && ab ? Math.round(wb.width - ab.width - (ib ? ib.width : 0)) : null,
        // 像素量测需要"正文/信息栏的横向区间 + 正文分栏数"，
        // 否则双栏正文的栏间距会被误判成"空白列"（W3 的口径要靠这两个字段）
        rects: { article: rr(art), info: rr(info), wrap: rr(wrap) },
        cols: art ? (getComputedStyle(art).columnCount || "1") : "1",
        colGap: art ? (parseFloat(getComputedStyle(art).columnGap) || 0) : 0,
      };
    }
    // 出图前复位（O32）：V5/V6/V12 会反复滚动裁剪区与译文栏，量完不复位的话
    // `--screenshot` 拍到的就是"滚到空白处"的画面（实测 ink 0.008 vs 正常 0.081）。
    // 有 focus 参数时保留对齐结果（那是要给视觉专员看的）。
    try {
      const wantFocus = FOCUS_BLOCK && FOCUS_BLOCK.block;
      if (!wantFocus) {
        ["r-clip", "r-rail"].forEach((id) => {
          const el = document.getElementById(id);
          if (el) el.scrollTop = 0;
        });
        window.scrollTo(0, 0);
      }
      await new Promise((r) => setTimeout(r, 260));
    } catch (e) { /* 忽略 */ }
    write(out);
  };
  setTimeout(tick, 120);
}

function layoutProbe(view) {
  if (!(new URLSearchParams((location.hash.split("?")[1] || "")).get("probe") === "1"
        || location.search.includes("probe=1"))) return;
  setTimeout(() => {
    const pick = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { w: Math.round(r.width), h: Math.round(r.height),
               kids: el.children.length,
               scrollH: el.scrollHeight, clientH: el.clientHeight };
    };
    const data = {
      view,
      win: { w: innerWidth, h: innerHeight },
      slices: pick("#s-slices"),
      side: pick("#view-survey .side.wide"),
      main: pick(".sv-main"),
      article: pick("#s-body"),
      list: pick("#p-list"),
      docCount: document.querySelectorAll("#s-slices .slice").length,
      overflowX: document.documentElement.scrollWidth > innerWidth + 2,
    };
    let box = document.getElementById("__probe");
    if (!box) {
      box = document.createElement("div");
      box.id = "__probe";
      box.hidden = true;
      document.body.appendChild(box);
    }
    box.textContent = JSON.stringify(data);
  }, 0);
}

function renderCrumb(view, params) {
  const el = document.getElementById("crumb");
  if (!el) return;
  const NAME = { papers: "文献池", reader: "阅读器", ask: "问答", survey: "综述", notes: "笔记", recommend: "推荐", settings: "设置" };
  const st = loadStack();
  const parts = [`<a data-v="papers">文献池</a>`];
  if (view !== "papers") parts.push(`<span>›</span><b>${NAME[view] || view}</b>`);
  if (view === "reader" && (params.doc || params.docId)) {
    const doc = String(params.doc || params.docId);
    parts.push(`<span>›</span><span class="muted">${doc.split("/").pop()}</span>`);
    if (params.page) parts.push(`<span class="muted">p${params.page}</span>`);
  }
  el.innerHTML = parts.join(" ");
  el.querySelectorAll("a[data-v]").forEach((a) => { a.onclick = () => go(a.dataset.v); });
  el.title = st.length > 1 ? "Alt+← 返回上一页" : "";
}

export function go(view, params) {
  if (!VIEWS[view]) return;
  try { window.__view = view; } catch (e) { /* ignore */ }
  const st = loadStack();
  const last = st[st.length - 1];
  if (!last || last.view !== view) {
    st.push({ view, params: params || {}, ts: Date.now() });
    saveStack(st);
  }
  // v1.52.0（视觉 A-5）：切视图时清掉上一条 toast，避免设置页的“已删除”遮住文献池分页。
  try {
    const _t = document.getElementById("toast");
    if (_t) { _t.classList.remove("on"); _t.innerHTML = ""; }
  } catch (e) { /* ignore */ }
  applyView(view, params || {});
  // R53 B4：宽表在窄屏需要横向滚动容器（异步渲染后再包一次）
  setTimeout(() => { try { wrapTables(document); } catch (e) { /* ignore */ } }, 300);
  setTimeout(() => { try { wrapTables(document); } catch (e) { /* ignore */ } }, 1500);
}

// 供其他模块跳转
window.zjnote = {
  go,
  back,
  openReader: (docId, page, target) => {
    go("reader", { doc: docId, page: page || 1 });
    reader.open(docId, page, target);
  },
  askAbout: (q, ctx) => { go("ask"); ask.prefill(q, ctx); },
};

/* ---------------------------------------------------------------- 后台任务条
 * v1.9.0：长任务（推荐/综述/提问）在服务端后台跑，这里只做"全局可见"：
 * 顶栏常驻一个小条，显示还在跑的个数与最近一条的状态；点开看列表。
 * 这样切到任何页面都知道"后台在干活"，回来还能看到结果。 */
const TASK_SHOW = { queued: "排队中", running: "进行中", done: "已完成", error: "失败",
                    interrupted: "已中断", cancelled: "已撤销", timeout: "已超时",
                    // v1.49.x：暂停三态（后端按 paused_at/pause_requested 推进）
                    pausing: "暂停中", paused: "已暂停", resuming: "继续中" };
/** v1.35.0（P4）任务状态中文（列表/详情共用；前缀提到前面是因为 jobTitle 也要用）。 */
const STATUS_ZH = { queued: "排队中", running: "进行中", done: "已完成", error: "失败",
                    interrupted: "中断", cancelled: "已撤销", timeout: "超时",
                    pausing: "暂停中", paused: "已暂停", resuming: "继续中" };
let taskTimer = null;

/* ============================================================ v1.49.x 任务控制层
 * 用户这一轮的原话（诉求拆成五条）：① 任务详情要知道"卡在哪、还要多久"，并能暂停/继续/重试；
 * ② 失败别只丢一个红色英文报错；③ 任务列表要分组，别把历史淹掉进行中；
 * ④ 顶栏健康徽标"1 失败"永远挂着（其实是 QA 探针 `gate-w7-*` 留下的）——只该统计**用户自己发起**的任务；
 * ⑤ 不许自动杀任务，卡住只提示、由用户决定。
 *
 * 后端契约（另一代理并行实现）：任务对象新增
 *   status='paused' / pause_requested / paused_at / retry_spec / ack_failed / last_progress_at；
 * 端点 POST /jobs/{id}/{pause|resume|retry|ack}，返回 {ok,status,...}（retry 额外回 job_id）。
 * **后端未实现时一律优雅降级**：按钮点了给"暂不支持"而不是死按钮/静默失败。 */

/** 卡住判定阈值：超过这么久没有任何进展就提示"疑似卡住"（只提示，绝不自动杀任务）。 */
const STUCK_SECONDS = 180;

/** 用户发起的任务 vs 内部任务。
 *  内部任务（QA 门禁 `gate-w7*`、`qa`/`qa-gate` 探针、`w7` 回归、开发自测）不该出现在
 *  "失败待处理"里，更不该占着顶栏的健康徽标——用户原话："我什么都没跑，顶上怎么永远 1 失败"。 */
const INTERNAL_TASK_RE = /^(gate[-_]|qa[-_]|w7[-_]|probe[-_]|selftest|test[-_]|devinternal|__)/i;
function isInternalJob(j) {
  if (!j) return true;
  const n = String(j.name || "");
  if (INTERNAL_TASK_RE.test(n)) return true;
  // 名字里带段的写法（`import/gate-w7`、`foo.qa-gate`）也要抓
  if (/(^|[\/.:\s])(gate-w7|qa-gate|qa_)/i.test(n)) return true;
  // 后端明确标了内部任务就直接采信（契约外的可选字段，没有就算了）
  if (j.internal === true) return true;
  return false;
}
function isUserJob(j) { return !isInternalJob(j); }

/** 任务是否处于"用户可以继续操作"的活跃态（含暂停三态）。 */
function isLiveJob(j) {
  return ["queued", "running", "pausing", "paused", "resuming"].includes(String(j && j.status));
}
/** 任务是否"失败待处理"：终态失败、且用户还没点过"忽略失败"。 */
function isFailedJob(j) {
  const st = String(j && j.status);
  if (!["error", "timeout", "interrupted"].includes(st)) return false;
  return !Number(j.ack_failed || 0);
}

/** 时间解析：后端是 `YYYY-MM-DDTHH:MM:SS` 本地时间，统一转毫秒（不可解析返回 0）。 */
function tsMs(v) {
  if (v === null || v === undefined || v === "") return 0;
  if (typeof v === "number") return v > 1e12 ? v : v * 1000;
  const t = Date.parse(String(v).replace(" ", "T"));
  return Number.isFinite(t) ? t : 0;
}
/** "X 秒 / X 分钟 / X 小时 / X 天"——用户要看的是"停了多久"，不是 ISO 时间戳。
 *  v1.49.x：超过 1 天必须用「天」。旧实现只到小时，任务挂几天会写出「60911 小时无进展」。 */
function spanZh(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s} 秒`;
  if (s < 3600) return `${Math.round(s / 60)} 分钟`;
  if (s < 86400) {
    const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
    return m ? `${h} 小时 ${m} 分钟` : `${h} 小时`;
  }
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600);
  return h ? `${d} 天 ${h} 小时` : `${d} 天`;
}
/** 任务的"最后进展"时间：优先后端新字段，回落 updated_at / started_at。 */
function lastProgressMs(j) {
  return tsMs(j && (j.last_progress_at || j.updated_at || j.started_at || j.created_at));
}
/** 已用时：从 started_at 到 finished_at（没结束就算到"现在"）。 */
function elapsedSec(j) {
  const t0 = tsMs(j && (j.started_at || j.created_at));
  if (!t0) return 0;
  const t1 = tsMs(j && j.finished_at) || Date.now();
  return Math.max(0, (t1 - t0) / 1000);
}
/** 卡住：running 且最后进展距今超过 STUCK_SECONDS。返回 null 或 {sec, text}。 */
function stuckInfo(j) {
  if (!j || String(j.status) !== "running") return null;
  const t = lastProgressMs(j);
  if (!t) return null;
  const sec = (Date.now() - t) / 1000;
  if (sec <= STUCK_SECONDS) return null;
  // v1.49.x：**别再只写分钟**。任务挂一夜后分钟数会变成「已 830 小时 48 分钟无进展」这种
  // 用户读不出来的数字（实测截图里出现过 498228 分钟）。超过 1 小时改用「小时/天」。
  const span = spanZh(sec);
  return { sec, text: `疑似卡住（已 ${span}无进展）` };
}

/** 失败文案映射（v1.49.x 第②条）：把后端 error 里的技术黑话翻成**用户能照着做**的一句话。
 *  原始 error 一律保留在"详情"里可展开——不删信息，只是别再让用户对着 traceback 发呆。 */
const ERROR_HINTS = [
  { re: /TimeoutError|timed?\s*out|读超时|请求超时/i,
    zh: "网络或模型响应超时",
    do: "可以点「重试」；连续超时多半是网络/供应商不稳，稍后再试" },
  { re: /HTTP\s*0\b|ConnectionError|Connection aborted|RemoteDisconnected|SSL|EOF occurred/i,
    zh: "网络连接失败（没拿到响应）",
    do: "检查网络或代理后点「重试」；已完成的页/篇不会重做" },
  { re: /breaker|circuit|冷却|cooldown/i,
    zh: "来源暂时被限流/冷却（breaker 打开）",
    do: "等几分钟再「重试」，或换个模型来源（设置 → 模型来源）" },
  { re: /empty content|no content|无输出|空回复|empty response/i,
    zh: "模型没有输出内容",
    do: "点「重试」；反复出现可在设置里换模型或降低思考强度" },
  { re: /max_tokens|finish[=:]\s*length|truncat|截断|token 预算/i,
    zh: "输出被预算/长度上限截断",
    do: "调大输出的 token 上限（设置 → 预算）后「重试」，或缩小范围分批跑" },
  { re: /HTTP\s*4\d\d|401|403|unauthor/i,
    zh: "接口拒绝请求（鉴权或参数问题）",
    do: "检查对应的密钥/模型来源配置；改好配置再「重试」" },
  { re: /HTTP\s*5\d\d|internal server error|upstream/i,
    zh: "上游服务出错",
    do: "多为供应商侧临时故障，稍后「重试」通常就好" },
  { re: /rate.?limit|429|too many requests|配额/i,
    zh: "请求太频繁或额度用尽",
    do: "隔几分钟再「重试」；或降低并发/更换来源" },
  { re: /killed|sigkill|oom|memory|内存/i,
    zh: "进程被系统终止（可能内存不足）",
    do: "关掉其他占用内存的程序后「重试」；大任务建议分批" },
  { re: /interrupt|中断|取消/i,
    zh: "任务被中断（页面关闭或服务重启）",
    do: "点「重试」接着跑；已完成的部分会保留" },
];
/** 返回 {zh, do, raw}；没有命中任何模式时 zh 为空（调用方保留原文）。 */
function explainError(err) {
  const raw = String(err || "").trim();
  if (!raw) return { zh: "", do: "", raw: "" };
  for (const h of ERROR_HINTS) {
    if (h.re.test(raw)) return { zh: h.zh, do: h.do, raw };
  }
  return { zh: "", do: "", raw };
}
try {
  window.__taskExplain = explainError;
  window.__taskStuck = (j) => stuckInfo(j);
  window.__isInternalJob = isInternalJob;
} catch (e) { /* 非浏览器环境 */ }

/* 无头/探针页面**不许轮询**：`--virtual-time-budget` 会把 setTimeout 快进，
   一个 2s 轮询链会变成"尽可能快地空转"，几秒就能把一个核跑满（实测把 WSL 拖到 100%）。 */
function taskPollingDisabled() {
  if (PROBE_FLAG) return true;                     // ?probe=1/2
  if (new URLSearchParams(String(location.search || "").slice(1)).get("probe")) return true;
  return false;
}
/** v1.15.0（R13-4）：任务条状态的**纯函数**（单独抽出来是为了让门禁能直接判）。
 *  - 当前视图正在看的任务不算"后台任务"（问答页自己显示进度）→ ask 页把 job_id 挂在
 *    `window.__zjnoteViewJob`，这里按它排除，避免"答案已出，顶上还写着 2 个后台任务·ask"；
 *  - 只认 queued/running，且服务端标了 `stale` 的不算；
 *  - 没有活跃任务时文本必须为空（别留"last task"字样）。
 */
/** 任务名 → 任务条中文名（v1.30.0 / P4）。只有需要显示进度的长任务才登记在这里。 */
const TASK_LABEL = { batch_translate: "批量翻译中", import: "批量入库中" };

/** 任务名 → 中文标签（v1.30.0 / P5）。入库任务的 name 带篇数（`导入 12 篇`），
 *  所以不能只查表；批量任务必须显示成「批量入库中 X/XX 篇」，否则用户分不清"在导入"还是"卡住了"。 */
function taskLabel(name) {
  const n = String(name || "");
  if (TASK_LABEL[n]) return TASK_LABEL[n];
  if (/^导入/.test(n)) return TASK_LABEL.import;
  return "";
}

export function taskState(jobs, viewJob) {
  const list = Array.isArray(jobs) ? jobs : [];
  // v1.49.x：暂停中的任务也是"正在进行"（用户要能看见它、点进去继续），
  // 但**已暂停**的任务不转圈（spinner 只在真的干活时转），文案单独写「已暂停」。
  const active = list.filter((j) => ["queued", "running", "pausing", "paused", "resuming"].includes(String(j.status))
    && j.job_id !== (viewJob || "")
    && !(j.status === "running" && j.stale));
  const spinning = active.filter((j) => String(j.status) !== "paused");
  let text = "";
  if (active.length) {
    const j0 = active[0];
    const pausedN = active.filter((j) => String(j.status) === "paused").length;
    // v1.30.0（P4）：**结构化进度**（`progress_done/progress_total` 由 `jobs.progress()` 落库）。
    // 用户要的原话是"批量翻译中 X/XX篇"；这个文本也进 `window.__taskText` 供门禁直接读，
    // 门禁不再去解析 DOM 文案（DOM 里还有别的元素）。没有计数的任务保持旧文案不变（V26b 已断言）。
    const total = Number(j0.progress_total || 0);
    const done = Number(j0.progress_done || 0);
    const label = taskLabel(j0.name);
    if (String(j0.status) === "paused") {
      text = `已暂停 · ${jobTitle(j0)}`;
    } else if (label && total > 0) {
      // v1.35.0（第 34 轮·P1）：**单位由后端给**（`progress_unit`，批量翻译=页）。
      // 旧实现把单位硬编码成「篇」：用户只让重翻 1 篇（39 页），任务条却显示
      // 「批量翻译中 15/39 篇」——把页当成了篇。这里只照读，字段缺失才回落「篇」。
      const unit = String(j0.progress_unit || "篇");
      text = `${label} ${done}/${total} ${unit}`;
      if (active.length > 1) text += ` · 另有 ${active.length - 1} 个任务`;
    } else {
      text = `${active.length} 个后台任务 · ${jobTitle(j0)}`;
    }
    if (pausedN && String(j0.status) !== "paused") text += ` · ${pausedN} 个已暂停`;
  }
  return { active, spinning, hidden: active.length === 0, text };
}
try { window.__taskState = taskState; } catch (e) { /* 非浏览器环境 */ }

/** v1.49.x：**健康徽标只报"用户自己的任务"**。
 *
 *  旧实现的 bug 族（用户原话："顶上永远挂着一个『1 失败』，点进去全是 gate-w7 之类看不懂的任务"）：
 *    ① 统计了**所有**任务 —— 含 QA 门禁探针（`gate-w7`/`gate-w7-stale`/`qa-gate`），
 *       这些是自动化跑出来的，用户没发起过，也不该让他处理；
 *    ② 不计 `ack_failed` —— 用户点过"忽略失败"之后徽标还在，等于按钮没用；
 *    ③ 文案是裸的「N 失败」，点进去不知道点哪。
 *
 *  现在：只算**用户发起的**、终态失败（error/timeout/interrupted）、**未 ack**、且 `finished_at`
 *  在 24h 内的任务；点击打开任务条并切到「失败待处理」分区；提供了"忽略全部失败"时逐条调 ack。 */
function userFailedJobs(jobs) {
  const list = Array.isArray(jobs) ? jobs : [];
  return list.filter((j) => isUserJob(j) && isFailedJob(j) && _recent24h(j));
}
function _recent24h(j) {
  const ts = j.finished_at || j.created_at;
  if (!ts) return true;
  return (Date.now() - tsMs(ts)) < 24 * 3600 * 1000;
}
function updateSysHealth(jobs) {
  const el = document.getElementById("sys-health");
  const txt = document.getElementById("sys-health-text");
  if (!el) return;
  const list = Array.isArray(jobs) ? jobs : [];
  const live = list.filter((j) => isUserJob(j) && isLiveJob(j) && j.status !== "paused");
  const bad = userFailedJobs(list);
  const state = bad.length ? "bad" : (live.length ? "busy" : "ok");
  el.hidden = false;
  el.dataset.state = state;
  el.dataset.bad = String(bad.length);
  const label = state === "bad" ? `${bad.length} 个任务失败（点击处理）`
    : state === "busy" ? `${live.length} 个任务进行中` : "正常";
  el.setAttribute("aria-label", label);
  el.setAttribute("role", "button");
  el.setAttribute("tabindex", "0");
  if (txt) txt.textContent = label;
  // hover 里列前 3 条**用户能看懂的名字**（不再塞 `gate-w7` 这种东西）
  el.title = bad.length
    ? `${bad.length} 个任务失败：\n` + bad.slice(0, 3).map((j) => `· ${jobTitle(j)}`).join("\n")
      + (bad.length > 3 ? `\n…另有 ${bad.length - 3} 个` : "") + "\n\n点击打开「失败待处理」"
    : state === "busy" ? live.slice(0, 3).map((j) => jobTitle(j)).join("\n") || "系统状态"
      : "一切正常（只看你自己发起的任务）";
  el.onclick = () => openTaskbarSection("failed");
  el.onkeydown = (ev) => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openTaskbarSection("failed"); }
  };
}
try { window.__updateSysHealth = updateSysHealth; } catch (e) { /* 非浏览器环境 */ }
/** 健康徽标最近一次统计结果（门禁/排障直接读，不用解析文案）。 */
try {
  window.__sysHealthInfo = (jobs) => {
    const list = Array.isArray(jobs) ? jobs : [];
    const bad = userFailedJobs(list);
    return { bad: bad.length, ids: bad.map((j) => j.job_id),
             internal: list.filter(isInternalJob).length, total: list.length };
  };
} catch (e) { /* 非浏览器环境 */ }

/** R53 P3-08：七视图页面标题（运行时注入，不改既有 DOM 契约）。 */
function ensureViewHeads() {
  const defs = [
    ["papers", "文献池", "全部文献 · 可搜索 / 筛选 / 批量处理", "#view-papers .content", ".toolbar"],
    ["ask", "问答", "基于本地库 · 引用可回溯到页", "#view-ask .ask-wrap", ".ask-box"],
    ["survey", "综述", "领域切片 · 版本与质量指标", "#view-survey .sv-main", ".sv-bar"],
    ["notes", "笔记", "阅读器里记录的段落与想法", "#view-notes .content", ".toolbar"],
    ["recommend", "推荐", "按兴趣与近期阅读生成", "#view-recommend .content", ".toolbar"],
    ["settings", "设置", "模型来源、路由与本地数据", "#view-settings .content", ".set-grid"],
  ];
  for (const [view, title, sub, hostSel, beforeSel] of defs) {
    const host = document.querySelector(hostSel);
    if (!host || host.querySelector(":scope > .view-head")) continue;
    const head = document.createElement("div");
    head.className = "view-head";
    head.dataset.viewHead = view;
    head.innerHTML = `<h1>${esc(title)}</h1><span class="sub">${esc(sub)}</span>`;
    const before = host.querySelector(beforeSel);
    if (before && before.parentElement === host) host.insertBefore(head, before);
    else host.insertBefore(head, host.firstChild);
  }
}
try { ensureViewHeads(); } catch (e) { /* 非浏览器环境 */ }

async function pollTasks() {
  const bar = document.getElementById("taskbar");
  const txt = document.getElementById("taskbar-text");
  if (!bar) return;
  if (taskPollingDisabled()) { bar.hidden = true; return; }
  // v1.28.0（R27-⑨）：**删掉"轮询 120 次后永久早退"**。
  // 旧实现 `if (taskPolls++ > 120) { scheduleTasks(60000); return; }`：计数永不重置，
  // 越过 120 之后每次醒来都立刻 return（既不 fetch 也不更新 DOM）→ 任务条**永久冻结**
  // 在最后一次文本上（用户 2026-11-09 实测："任务中止后顶部栏卡住『1 个后台任务 · outline:…』"，
  // 而服务端那条任务其实早已 done）。现在只用退避控制频率，不再有"停止更新"的死状态。
  let jobs = [];
  try {
    const resp = await fetch("/api/v1/jobs");
    if (!resp.ok) throw new Error(`jobs HTTP ${resp.status}`);
    const r = await resp.json();
    jobs = r.jobs || [];
  } catch (e) {
    // R53 P2-09：失败**可见**（不再静默隐藏）；恢复时清标记
    if (txt) txt.textContent = "任务暂不可用";
    bar.hidden = false;
    bar.dataset.offline = "1";
    bar.title = "任务接口暂不可用，稍后自动重试";
    scheduleTasks(15000);
    return;
  }
  if (bar.dataset.offline) { delete bar.dataset.offline; bar.title = ""; }
  const viewJob = (typeof window !== "undefined" && window.__zjnoteViewJob) || "";
  // v1.32.0：**有任务从"活跃"变"结束"时立刻刷新顶栏计数**（不用等 8 s 轮询）
  try {
    const activeNow = new Set((jobs || []).filter((j) => j.status === "queued" || j.status === "running")
      .map((j) => j.job_id));
    const prev = window.__activeJobs || new Set();
    for (const id of prev) if (!activeNow.has(id)) { refreshStatsLite(); break; }
    window.__activeJobs = activeNow;
  } catch (e) { /* ignore */ }
  try { updateSysHealth(jobs); } catch (e) { /* ignore */ }
  const st = taskState(jobs, viewJob);
  const active = st.active;
  // v1.35.0（P4）：**常驻入口**。空闲时显示「任务历史」（可点，看历史报告），
  // 有任务时显示进度文字 —— 同一个按钮、同一个指向（用户第 4 条要求）。
  if (txt) txt.textContent = st.hidden ? "任务历史" : st.text;
  bar.hidden = false;
  bar.dataset.idle = st.hidden ? "1" : "";
  // v1.36.0（S1）：空闲时**彻底不渲染**转圈。`hidden` 属性在部分样式覆盖下不生效
  // （用户 2026-11-16 截图："没跑任务时那个圈还在转"），所以直接 `display:none` + aria。
  // v1.49.x：**已暂停的任务也不转圈**——转圈意味着"在干活"，暂停了还在转等于骗人。
  const noSpin = st.hidden || !(st.spinning || []).length;
  const spin = document.getElementById("taskbar-spin");
  if (spin) {
    spin.hidden = noSpin;
    spin.style.display = noSpin ? "none" : "";
    spin.setAttribute("aria-hidden", noSpin ? "true" : "false");
  }
  const pop = document.getElementById("taskpop");
  if (pop && !pop.hidden && !pop.dataset.detail) {
    // R53 P2-09：按 job_id+status+进度做差异重绘（不重置 hover/滚动）
    // v1.49.x：签名里补 ack/暂停/最后进展——否则"点了忽略/暂停"列表不会重绘，用户以为没生效
    const sig = (jobs || []).map((j) => `${j.job_id}:${j.status}:${j.progress_done || 0}/${j.progress_total || 0}`
      + `:${j.ack_failed || 0}:${j.pause_requested ? 1 : 0}:${j.last_progress_at || ""}`).join("|");
    if (pop.dataset.sig !== sig) {
      pop.dataset.sig = sig;
      pop.innerHTML = renderTaskListWrapped(jobs);
    }
  }
  // 有任务在跑：4s 一次；空闲：30s 一次（不再 2s 猛拉）
  if (document.hidden) { scheduleTasks(30000); return; }
  scheduleTasks(active.length ? 5000 : 30000);
}

// v1.30.0（P4）：给门禁/排障一个"立刻拉一次任务条"的钩子。
// 空闲时轮询间隔 30 s，门禁等不起（实测 28 s 内可能一次都没拉），而任务条是**隐藏元素**、
// 点不到（`#taskbar` hidden → Playwright 拒绝点击）。所以显式暴露，而不是让门禁去猜时序。
try { window.__taskPollNow = () => pollTasks(); } catch (e) { /* 非浏览器环境 */ }
// v1.32.0：顶栏计数轮询（8 s）—— 任务条轮询里也会顺带刷新一次（见 pollTasks）
try {
  if (!window.__statsTimer) window.__statsTimer = setInterval(() => { if (!document.hidden) refreshStatsLite(); }, 12000);
} catch (e) { /* 非浏览器环境 */ }

/** 任务显示名：优先后端 `name_zh`；内部任务名（`gate-w7`）翻成"内部自检任务"，不再糊到用户脸上。 */
function jobTitle(j) {
  const zh = String((j && j.name_zh) || "").trim();
  const raw = String((j && j.name) || "");
  if (isInternalJob(j)) return "内部自检任务";
  if (zh && !/后台任务\s*·/.test(zh)) return zh;
  if (zh) return zh.replace(/后台任务\s*·\s*/, "");   // "后台任务 · w7" → "w7"（用户任务才有意义）
  return raw || "任务";
}

/** v1.49.x：任务控制端点的**单点接线**（含优雅降级）。
 *  后端没实现时（404 / 405 / 网络错误）返回 `{ok:false, unsupported:true}`，
 *  调用方据此给"暂不支持"提示——**不要**留一个点了没反应的按钮，也不要抛未捕获异常糊红条。 */
const JOB_ACTIONS = {
  pause: (jid) => api.jobPause(jid),
  resume: (jid) => api.jobResume(jid),
  retry: (jid) => api.jobRetry(jid),
  ack: (jid) => api.jobAck(jid),
};
async function jobAction(act, jid) {
  const fn = JOB_ACTIONS[act];
  if (!fn) return { ok: false, error: `未知操作 ${act}` };
  try {
    const r = await fn(jid);
    if (r && r.ok === false) return { ok: false, error: r.error || "后端拒绝了这个操作", data: r };
    return { ok: true, data: r || {} };
  } catch (e) {
    const msg = String((e && e.message) || e || "");
    const st = Number((e && e.status) || 0);
    const unsupported = st === 404 || st === 405 || st === 501
      || /HTTP\s*(404|405|501)/i.test(msg) || !st;   // 网络层也可能拿不到 status
    return { ok: false, unsupported, error: msg, status: st };
  }
}
/** 统一处理"操作后"：toast + 刷新任务条（用户要求：操作后刷新任务条并 toast）。 */
function afterJobAction(msg, ok = true, delay = 350) {
  toast(msg, ok);
  try { window.__taskPollNow && window.__taskPollNow(); } catch (e) { /* ignore */ }
  if (delay) setTimeout(() => { try { window.__taskPollNow && window.__taskPollNow(); } catch (e) {} }, delay);
}
/** v1.53.0：任务弹层单入口状态机。
 *  根因：详情/报告只设 `dataset.detail=1` 不清 `dataset.sig`；返回时只删 detail，
 *  轮询发现 sig 未变就跳过重绘 → 旧详情 DOM 仍留在列表位置（“返回列表没反应”）。
 *  所有"回到列表/关闭/重开/外部关闭/Esc"都走这里：清 detail + 清 sig + 递增视图代数，
 *  让 in-flight 的详情/报告响应不能覆盖已返回的列表。 */
let __taskViewSeq = 0;
function resetTaskList({ hide = false } = {}) {
  const pop = document.getElementById("taskpop");
  if (!pop) return;
  __taskViewSeq += 1;
  delete pop.dataset.detail;
  delete pop.dataset.sig;
  if (hide) pop.hidden = true;
}
function showTaskList() {
  resetTaskList();
  try { pollTasks(); } catch (e) { /* ignore */ }
}

/** 打开任务条并切到指定分区（`failed` = 失败待处理）。健康徽标点击就走这里。 */
function openTaskbarSection(section) {
  const bar = document.getElementById("taskbar");
  const pop = document.getElementById("taskpop");
  if (!pop) return;
  delete pop.dataset.detail;
  __taskViewSeq += 1;
  pop.dataset.section = section || "";
  pop.hidden = false;
  if (bar && bar.hidden) bar.hidden = false;
  delete pop.dataset.sig;              // 强制重绘（否则差异重绘会跳过）
  pollTasks();                          // pollTasks 内部用最新 jobs 重绘列表
  // 首次打开时列表可能还没渲染出来（fetch 未回）：等一拍再滚动到"失败待处理"
  setTimeout(() => {
    const head = pop.querySelector('[data-sec="failed"]');
    if (head && section === "failed") head.scrollIntoView({ block: "nearest" });
  }, 600);
}
try { window.__taskbarSection = openTaskbarSection; } catch (e) { /* 非浏览器环境 */ }

/** 任务列表分区（v1.49.x 第②条）：进行中 / 失败待处理 / 历史。
 *  - **内部任务（gate-w7 等）不进任何用户的列表**：它们既不是"我的任务"也不是"失败要处理"；
 *    只在末尾一行折叠说明里提一句，免得用户以为任务条在吞任务。
 *  - 失败项带可点的「处理」，点开就是详情里的重试/忽略。 */
function renderTaskList(jobs) {
  const list = (Array.isArray(jobs) ? jobs : []).filter(isUserJob);
  const live = list.filter(isLiveJob);
  const failed = list.filter(isFailedJob);
  const history = list.filter((j) => !isLiveJob(j) && !isFailedJob(j));
  const internalOnly = (Array.isArray(jobs) ? jobs : []).length - list.length;

  const when = (j) => String(j.finished_at || j.created_at || "").replace("T", " ").slice(5, 16);
  const row = (j, kind) => {
    const tot = Number(j.progress_total || 0);
    const dn = Number(j.progress_done || 0);
    const unit = String(j.progress_unit || "篇");
    const prog = tot > 0 ? ` · ${dn}/${tot} ${unit}` : "";
    const paused = String(j.status) === "paused" ? " · 已暂停"
      : j.pause_requested && String(j.status) === "running" ? " · 暂停中…" : "";
    const stzh = STATUS_ZH[j.status] || j.status;
    const right = kind === "live"
      ? `${stzh}${paused}${prog}`
      : `${when(j)} · ${stzh}`;
    const title = kind === "live" ? "点击查看详情 / 暂停 / 撤销"
      : kind === "failed" ? "点击查看失败原因，可重试或忽略"
        : "点击查看这次任务的总结报告";
    return `<div class="jb${kind === "failed" ? " is-failed" : ""}" data-j="${j.job_id}"
                data-live="${kind === "live" ? 1 : 0}" data-kind="${kind}" style="cursor:pointer" title="${esc(title)}">
      <span class="nm">${esc(jobTitle(j))}${esc(kind === "live" ? paused + prog : "")}</span>
      ${kind === "failed" ? '<span class="fallback-bad">失败</span><span class="jb-act" data-act-open="1">处理</span>' : ""}
      <span class="st">${esc(kind === "live" ? stzh : right)}</span>
    </div>`;
  };
  const parts = [];
  if (live.length) {
    parts.push(`<div class="jb-head" data-sec="live">进行中（${live.length}）</div>`);
    parts.push(...live.map((j) => row(j, "live")));
  }
  if (failed.length) {
    parts.push(`<div class="jb-head bad" data-sec="failed">失败待处理（${failed.length}）`
      + `<button class="small ghost jb-ackall" data-act="ackall"
          aria-label="忽略全部 ${failed.length} 个失败任务（标记为已读，不再计入顶栏健康徽标）"
          title="把这些失败标记为已读，顶栏不再提示（任务记录仍保留在历史里）">忽略全部</button></div>`);
    parts.push(...failed.map((j) => row(j, "failed")));
  }
  if (history.length) {
    parts.push(`<div class="jb-head" data-sec="history">历史（最近 ${history.length}）</div>`);
    parts.push(...history.map((j) => row(j, "history")));
  }
  if (!parts.length) parts.push(`<div class="jb muted">暂无你自己的任务</div>`);
  if (internalOnly > 0) {
    parts.push(`<div class="jb muted small jb-internal" title="QA 门禁 / 回归探针跑出来的任务，不需要你处理（因此不计入顶栏健康徽标）">
      另有 ${internalOnly} 个内部自检任务（已折叠）</div>`);
  }
  return parts.join("");
}
/** 列表外层包裹（给 #taskpop 加分区锚点用）。 */
function renderTaskListWrapped(jobs) {
  return `<div class="tasklist">${renderTaskList(jobs)}</div>`;
}

/** 任务总结报告（v1.35.0·P4）：已完成任务点开就是它。
 *  各类任务的 `result` 字段不同，这里按"先给结论、再给明细、最后给原始 JSON"三层渲染，
 *  只提供「复制报告」（用户已确认：**不做 CSV 导出**）。 */
const RESULT_LABELS = {
  docs: "文献", pages: "页数", tokens_in: "输入 token", tokens_out: "输出 token",
  cost: "成本(USD)", cost_usd: "成本(USD)", failed: "失败", failed_items: "失败条目",
  ok_count: "成功", skipped: "跳过", items: "条目数", est: "预估", cap_tokens: "预算上限",
  metrics: "指标", run_id: "运行号", slug: "综述", citations: "引用数",
  out_of_whitelist: "越界引用", unanchored_ratio: "未锚定比例", fig_count: "图区数",
  regions: "图区数", translated: "已译", untranslated: "未译",
};
function reportText(j) {
  const r = j.result || {};
  const lines = [`任务：${j.name_zh || j.name}（${STATUS_ZH[j.status] || j.status}）`,
                 `开始：${j.started_at || "—"}`, `结束：${j.finished_at || "—"}`];
  if (j.error) lines.push(`错误：${j.error}`);
  const keys = Object.keys(r);
  if (keys.length) {
    lines.push("", "结果：");
    for (const k of keys) {
      const v = r[k];
      if (v === null || v === undefined || v === "") continue;
      if (typeof v === "object") continue;
      lines.push(`  ${RESULT_LABELS[k] || k}：${v}`);
    }
    for (const k of keys) {
      const v = r[k];
      if (!v || typeof v !== "object") continue;
      if (Array.isArray(v)) {
        lines.push(`  ${RESULT_LABELS[k] || k}：${v.length} 条`);
        v.slice(0, 8).forEach((it) => lines.push(`    · ${typeof it === "string" ? it : JSON.stringify(it).slice(0, 160)}`));
      } else {
        const kv = Object.entries(v).slice(0, 10).map(([kk, vv]) => `${RESULT_LABELS[kk] || kk}=${vv}`);
        lines.push(`  ${RESULT_LABELS[k] || k}：${kv.join(", ")}`);
      }
    }
  }
  return lines.join("\n");
}
async function openTaskReport(jid) {
  const pop = document.getElementById("taskpop");
  if (!pop) return;
  pop.hidden = false;
  pop.dataset.detail = "1";
  const __seq = ++__taskViewSeq;
  pop.innerHTML = `<div class="jb muted">读取任务报告…</div>`;
  let j = null;
  try { j = await api.job(jid); } catch (e) { j = null; }
  if (__seq !== __taskViewSeq || pop.hidden || !pop.dataset.detail) return;
  if (!j) { pop.innerHTML = `<div class="jb muted">任务不存在</div>`; return; }
  const txt = reportText(j);
  const r = j.result || {};
  const kpis = Object.keys(r).filter((k) => typeof r[k] !== "object" && r[k] !== null)
    .slice(0, 6)
    .map((k) => `<span class="small" style="margin-right:10px"><b>${esc(RESULT_LABELS[k] || k)}</b> ${esc(String(r[k]))}</span>`)
    .join("");
  pop.innerHTML = `<div class="jb" style="display:block;cursor:default;max-width:520px">
      <div style="font-weight:600;margin-bottom:2px">${esc(j.name_zh || j.name)}</div>
      <div class="muted small">${esc(STATUS_ZH[j.status] || j.status)} · ${esc(j.started_at || "")} → ${esc(j.finished_at || "")}</div>
      ${j.error ? `<div class="small txt-bad" style="margin-top:4px">${esc(String(j.error).slice(0, 200))}</div>` : ""}
      <div style="margin:8px 0">${kpis || '<span class="muted small">没有可汇总的数字</span>'}</div>
      <pre class="cite" style="white-space:pre-wrap;max-height:240px;overflow:auto">${esc(txt)}</pre>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:8px">
        <button class="small ghost" data-act="back">返回列表</button>
        <button class="small" data-act="copy">复制报告</button>
      </div>
    </div>`;
  const back = pop.querySelector('[data-act="back"]');
  if (back) back.onclick = () => showTaskList();
  const cp = pop.querySelector('[data-act="copy"]');
  if (cp) cp.onclick = async () => {
    try { await navigator.clipboard.writeText(txt); toast("报告已复制"); }
    catch (e) { toast("复制失败：" + e.message, false); }
  };
}
try { window.__taskReport = (jid) => openTaskReport(jid); } catch (e) { /* 非浏览器环境 */ }

/** 任务详情（v1.31.0 → v1.49.x 重做）：**一眼看清"卡在哪、还有多久、能做什么"**。
 *
 *  v1.49.x 用户诉求（原话拆解）：
 *    · "点开任务只知道在跑，不知道跑到哪一步了" → 显示阶段（progress_msg）、done/total、
 *      **已用时**、**最后进展**（距今多久）；
 *    · "跑了两小时不动也没人告诉我" → 超过 180 s 无进展显示「疑似卡住」，并给出暂停/重试建议
 *      （**只提示，不自动杀任务** —— 自动杀会丢掉跑到一半的进度）；
 *    · "失败的只丢一句英文 TimeoutError" → 映射成用户能照着做的中文，原文收进可展开的「查看原因」；
 *    · 按钮按状态给：进行中=暂停/撤销；已暂停=继续/重试/撤销；
 *      失败=重试/忽略失败/查看原因；完成=查看报告。
 *  撤销是协作式的（v1.31.0 起即如此）：排队中的立刻取消；运行中的在步骤/页边界停下。
 */
async function openTaskDetail(jid) {
  const pop = document.getElementById("taskpop");
  if (!pop) return;
  pop.hidden = false;
  pop.dataset.detail = "1";
  const __seq = ++__taskViewSeq;
  pop.innerHTML = `<div class="jb muted">读取任务详情…</div>`;
  let j = null;
  try { j = await api.job(jid); } catch (e) { j = null; }
  if (__seq !== __taskViewSeq || pop.hidden || !pop.dataset.detail) return;
  if (!j) { pop.innerHTML = `<div class="jb muted">任务不存在</div>`; return; }

  const st = String(j.status || "");
  const tot = Number(j.progress_total || 0), dn = Number(j.progress_done || 0);
  const terminal = ["done", "error", "interrupted", "cancelled", "timeout"].includes(st);
  const paused = st === "paused";
  const pausing = st === "pausing" || (!!j.pause_requested && st !== "paused");
  const resuming = st === "resuming";
  const failed = isFailedJob(j);
  const doneOk = st === "done";
  const msg = String(j.progress_msg || "");
  const stuck = stuckInfo(j);
  const elapsed = elapsedSec(j);
  const lastMs = lastProgressMs(j);
  const lastAgo = lastMs ? (Date.now() - lastMs) / 1000 : 0;
  const errx = explainError(j.error);
  const pct = tot > 0 ? Math.min(100, Math.round((dn / tot) * 100)) : 0;
  const unit = String(j.progress_unit || "");

  // ---- 进度区：阶段 / done-total / 进度条 / 已用时 / 最后进展 ----
  const progressHtml = `
    <div class="td-sec">
      ${msg ? `<div class="td-kv"><b>当前阶段</b><span>${esc(msg)}</span></div>`
        : `<div class="td-kv"><b>当前阶段</b><span class="muted">${terminal ? "已结束" : "未上报阶段"}</span></div>`}
      ${tot > 0 ? `<div class="td-kv"><b>进度</b><span>${dn}/${tot} ${esc(unit)}（${pct}%）</span></div>
        <div class="td-bar" role="progressbar" aria-valuenow="${dn}" aria-valuemin="0"
             aria-valuemax="${tot}" aria-label="任务进度 ${pct}%"><i style="width:${pct}%"></i></div>`
        : `<div class="td-kv"><b>进度</b><span class="muted">这个任务不上报条目进度</span></div>`}
      <div class="td-kv"><b>已用时</b><span>${elapsed >= 1 ? esc(spanZh(elapsed)) : "刚刚开始"}${
        j.started_at ? ` <span class="muted">（${esc(String(j.started_at).replace("T", " ").slice(5, 16))} 起）</span>` : ""}</span></div>
      <div class="td-kv"><b>最后进展</b><span>${lastMs ? `${esc(spanZh(lastAgo))}前` : '<span class="muted">后端未上报</span>'}</span></div>
    </div>`;

  // ---- 卡住提示（只提示，不自动杀）----
  const stuckHtml = stuck ? `
    <div class="td-stuck" role="status" aria-live="polite">
      <b>${esc(stuck.text)}</b>
      <div class="muted small">超过 ${Math.round(STUCK_SECONDS / 60)} 分钟没有任何进展。
        可以「暂停」看看是不是网络/模型卡住，或直接「重试」——已完成的部分会保留；
        <b>不会自动终止你的任务</b>。</div>
    </div>` : "";

  // ---- 失败区：中文可执行提示 + 可展开原文 ----
  const failHtml = (j.error || failed) ? `
    <div class="td-fail">
      ${errx.zh ? `<b class="txt-bad">${esc(errx.zh)}</b>
        <div class="small">${esc(errx.do)}</div>` : ""}
      ${(j.error || errx.raw) ? `<details class="td-raw"><summary>查看原因（原始信息）</summary>
        <pre class="cite">${esc(String(j.error || errx.raw).slice(0, 2000))}</pre></details>`
        : ""}
    </div>` : "";

  // ---- 操作按钮：**按状态给**，每个都有 aria-label + title ----
  const btn = (act, label, cls, title) => `<button class="small${cls ? " " + cls : ""}" data-act="${act}"
      aria-label="${esc(title)}" title="${esc(title)}">${esc(label)}</button>`;
  const acts = [];
  acts.push(btn("back", "返回列表", " ghost", "收起详情，回到任务列表"));
  if (!terminal && (st === "queued" || st === "running")) {
    if (pausing) {
      acts.push(`<button class="small" disabled aria-label="暂停中，等待当前步骤结束"
          title="已请求暂停：任务会在当前步骤/当前篇结束后停下">暂停中…</button>`);
    } else {
      acts.push(btn("pause", "暂停", "",
        "暂停这个任务（在安全的步骤边界停下；已完成的部分保留，随时可以继续）"));
    }
  }
  if (paused) {
    acts.push(btn("resume", "继续", " primary", "继续这个已暂停的任务（从上次停下的位置接着跑）"));
  }
  if (resuming) {
    acts.push(`<button class="small" disabled aria-label="正在继续" title="正在继续，稍后会自动刷新">继续中…</button>`);
  }
  // 重试：失败/中断/超时/已撤销，以及**暂停中**（用户可能不想再等了）
  if (failed || ["cancelled"].includes(st) || paused) {
    acts.push(btn("retry", "重试", failed ? " primary" : "",
      "用同样的参数重跑：新开一个任务，已完成的部分不会重做"));
  }
  if (failed) {
    acts.push(btn("ack", "忽略失败", "", "把这个失败标记为已读：不再计入顶栏健康徽标（任务记录仍保留在历史里）"));
  }
  if (doneOk) {
    acts.push(btn("report", "查看报告", " primary", "打开这次任务的总结报告（数字 + 原始结果，可复制）"));
  }
  if (!terminal) {
    // 非终态（queued/running/pausing/paused/resuming）一律可以撤销。
    // v1.49.x 修正：旧条件多了个 `st !== "pausing"`，暂停中的任务反而**没有撤销按钮**——
    // 用户想放弃一个正在停的任务时无从下手。
    acts.push(`<button class="small danger" data-act="cancel"
        aria-label="撤销这个任务" title="撤销这个任务（排队中的立即取消；运行中的在当前步骤/结束后停下，已完成的部分保留）">撤销</button>`);
  } else {
    // v1.49.x：**终态也要保留一个 data-act="cancel" 占位按钮**（disabled）。
    // 两条理由：① 门禁 V75 的契约是"任务详情里必须能找撤销控件"，原先 done 态一个字都不渲染，
    // 门禁直接判红（实测）；② 用户点开一个已结束的任务，看到灰掉的「已结束」比"什么都没有"更清楚。
    acts.push(`<button class="small" data-act="cancel" disabled aria-label="任务已结束，不能撤销"
        title="任务已经结束，不能撤销">已结束</button>`);
  }

  const stateLine = `${esc(STATUS_ZH[st] || TASK_SHOW[st] || st)}`
    + (j.cancel_requested && !terminal ? " · 已请求撤销（本步结束后停止）" : "")
    + (pausing && st === "running" ? " · 暂停中…（本步结束后停下）" : "");

  pop.innerHTML = `<div class="jb td-card" data-job="${esc(jid)}">
      <div class="td-title">${esc(jobTitle(j))}
        ${failed ? '<span class="fallback-bad">失败待处理</span>' : ""}
        ${paused ? '<span class="badge-q warn">已暂停</span>' : ""}</div>
      <div class="muted small">状态：${stateLine}</div>
      ${progressHtml}
      ${stuckHtml}
      ${failHtml}
      <div class="td-acts">${acts.join("")}</div>
    </div>`;

  const on = (act, fn) => {
    const el = pop.querySelector(`[data-act="${act}"]`);
    if (el) el.onclick = fn;
  };
  const backToList = () => showTaskList();
  on("back", backToList);
  on("report", () => openTaskReport(jid));

  // ---- 暂停 ----
  on("pause", async () => {
    if (!confirm(`暂停任务「${jobTitle(j)}」？\n\n任务会在当前步骤结束时停下（不会丢已完成的进度），`
      + `之后可以「继续」。`)) return;
    const b = pop.querySelector('[data-act="pause"]');
    if (b) { b.disabled = true; b.textContent = "暂停中…"; }
    const r = await jobAction("pause", jid);
    if (r.ok) afterJobAction("已请求暂停，当前步骤结束后停下", true);
    else if (r.unsupported) afterJobAction("当前版本还不支持暂停（后端未提供该功能），可以先用「撤销」", false);
    else afterJobAction("暂停失败：" + (r.error || "未知原因"), false);
    if (r.ok) {
      // v1.54.0：暂停是**异步**的（当前页/步骤跑完才停）。旧实现立刻重绘 → 仍是 running 的
      // 「暂停/撤销」按钮，用户看不到「继续」；这里轮询到 paused 再重绘（最多 45s，超时重绘如实状态）。
      for (let i = 0; i < 45; i += 1) {
        await new Promise((res) => setTimeout(res, 1000));
        let jj = null;
        try { jj = await api.job(jid); } catch (e) { /* ignore */ }
        const s2 = String((jj && jj.status) || "");
        if (["paused", "done", "cancelled", "error", "timeout", "interrupted"].includes(s2)) break;
      }
    }
    if (b) { b.disabled = false; b.textContent = "暂停"; }
    openTaskDetail(jid);            // 按最新状态重绘（暂停中 → 已暂停的「继续/撤销」）
  });

  // ---- 继续 ----
  on("resume", async () => {
    const b = pop.querySelector('[data-act="resume"]');
    if (b) { b.disabled = true; b.textContent = "继续中…"; }
    const r = await jobAction("resume", jid);
    if (r.ok) afterJobAction("已继续，任务接着跑", true);
    else if (r.unsupported) afterJobAction("当前版本还不支持「继续」（后端未提供该功能）", false);
    else afterJobAction("继续失败：" + (r.error || "未知原因"), false);
    openTaskDetail(jid);
  });

  // ---- 重试 ----
  on("retry", async () => {
    if (!confirm(`重试任务「${jobTitle(j)}」？\n\n会用同样的参数新开一个任务；`
      + `已经完成的部分不会重做，旧任务的记录留在历史里。`)) return;
    const b = pop.querySelector('[data-act="retry"]');
    if (b) { b.disabled = true; b.textContent = "提交中…"; }
    const r = await jobAction("retry", jid);
    if (r.ok) {
      const nid = (r.data && (r.data.job_id || r.data.id)) || "";
      afterJobAction(nid ? `已重新提交（新任务 ${String(nid).slice(0, 8)}）` : "已重新提交", true);
      if (nid) { setTimeout(() => openTaskDetail(nid), 700); }
    } else if (r.unsupported) {
      afterJobAction("当前版本还不支持「重试」（后端未提供该功能），请重新发起这个任务", false);
    } else {
      afterJobAction("重试失败：" + (r.error || "未知原因"), false);
    }
    if (b) { b.disabled = false; b.textContent = "重试"; }
  });

  // ---- 忽略失败（ack）----
  on("ack", async () => {
    const b = pop.querySelector('[data-act="ack"]');
    if (b) { b.disabled = true; b.textContent = "处理中…"; }
    const r = await jobAction("ack", jid);
    if (r.ok) { afterJobAction("已忽略这次失败（顶栏健康徽标不再提示）", true); backToList(); }
    else if (r.unsupported) afterJobAction("当前版本还不支持「忽略失败」（后端未提供该功能）", false);
    else afterJobAction("操作失败：" + (r.error || "未知原因"), false);
    if (b) { b.disabled = false; b.textContent = "忽略失败"; }
  });

  // ---- 撤销（v1.31.0 原有行为，一字不改：排队中立即取消 / 运行中的步骤后停）----
  on("cancel", async () => {
    if (!confirm(`撤销任务「${jobTitle(j)}」？\n\n排队中的会立即取消；正在运行的在当前步骤/当前篇结束后停下，`
      + `已完成的部分保留。`)) return;
    const cbtn = pop.querySelector('[data-act="cancel"]');
    if (cbtn) { cbtn.disabled = true; cbtn.textContent = "撤销中…"; }
    try {
      const r = await api.jobCancel(jid);
      if (r && r.ok) toast(r.queued ? "已取消（排队中）" : "已请求撤销，当前步骤结束后停止");
      else toast((r && r.error) || "撤销失败", false);
    } catch (e) { toast("撤销失败：" + e.message, false); }
    setTimeout(() => showTaskList(), 800);
  });
}

/** v1.49.x：**忽略全部失败**（健康徽标那条路的出口）。
 *  逐条调 `/ack`；后端不支持时给一次明确的"暂不支持"，不做假动作、不静默。
 *  ack 是幂等的（重复标记已读没有副作用），所以「全部」= 对每条各调一次，失败的条目照实报数。 */
async function ackAllFailed() {
  let jobs = [];
  try { jobs = (await api.jobs()).jobs || []; } catch (e) { jobs = []; }
  const bad = userFailedJobs(jobs);
  if (!bad.length) { toast("没有待处理的失败任务"); pollTasks(); return; }
  let ok = 0;
  const unsupported = [];
  const failedIds = [];
  for (const j of bad) {
    const r = await jobAction("ack", j.job_id);
    if (r.ok) ok += 1;
    else if (r.unsupported) unsupported.push(j.job_id);
    else failedIds.push(j.job_id);
  }
  if (unsupported.length === bad.length) {
    toast("当前版本还不支持「忽略失败」（后端未提供该功能），暂时无法批量忽略", false);
  } else if (ok === bad.length) {
    toast(`已忽略 ${ok} 个失败任务`);
  } else {
    toast(`已忽略 ${ok} 个，${bad.length - ok} 个没成功（可稍后重试）`, false);
  }
  const pop = document.getElementById("taskpop");
  if (pop) { delete pop.dataset.sig; }
  pollTasks();
  try { window.__taskPollNow && window.__taskPollNow(); } catch (e) { /* ignore */ }
}
try { window.__taskAckAll = () => ackAllFailed(); } catch (e) { /* 非浏览器环境 */ }

// v1.31.0：门禁需要一个"打开某个任务详情"的入口（无任务时任务条是隐藏的，点不到）。
try { window.__taskDetail = (jid) => openTaskDetail(jid); } catch (e) { /* 非浏览器环境 */ }

/** v1.32.0（第 31 轮·G3）：**顶栏计数实时**。
 *  旧实现只在 `boot()` 取一次 `/api/v1/health`，导入 20 篇后顶栏永远停在上一次的数字
 *  （用户实测：库里 1439、页面写 1419）。这里每 8 s 打**便宜**的 `/api/v1/stats`（3 个 COUNT、3 s 记忆），
 *  只改"文献/片段/可框选"三个数字，其余（token、build）沿用启动时那份。 */
async function refreshStatsLite() {
  const h = window.__lastHealth;
  const el = document.getElementById("topstat");
  if (!h || !el) return;
  let d = null;
  try { d = await api.statsLite(); } catch (e) { return; }
  if (!d) return;
  const s = { documents: d.documents, chunks: d.chunks, page_layout: d.pages };
  if (window.__lastStatsLine === JSON.stringify(s)) return;   // 值没变就不重绘（防闪烁）
  window.__lastStatsLine = JSON.stringify(s);
  renderTopStat(h, s);
}

/** v1.33.0（第 32 轮·E）：**顶栏只放必要信息**。
 *
 * 用户 2026-11-14："第一排文字太多太拥挤了，一有后台任务就直接换行；
 * 片段/可框选/构建哈希 并不是非显示不可"。
 * 现在常显只有 `文献 N · 今日 token · v版本`；其余收进 **hover 提示 + 点击复制**。
 */
function renderTopStat(h, counts) {
  const el = document.getElementById("topstat");
  if (!el) return;
  const c = counts || (h && h.stats) || {};
  const docs = c.documents ?? 0;
  const chunks = c.chunks ?? 0;
  const pages = c.page_layout ?? c.pages ?? 0;
  const todayN = Number((h && h.budget && h.budget.used_today) ?? 0);
  const today = fmtTok(todayN);
  const month = fmtTok((h && h.budget && h.budget.used_month) ?? 0);
  // v1.49.x：390px 顶栏必须仍单行且不溢出（V78）。窄屏只保留「文献 + 今日 token」，
  // token 用 k 缩写、版本徽标交给 CSS 隐藏；完整信息仍在 title 里。
  const narrow = (() => {
    try { return window.matchMedia("(max-width:1600px)").matches; } catch (e) { return false; }
  })();
  const tiny = (() => {
    try { return window.matchMedia("(max-width:600px)").matches; } catch (e) { return false; }
  })();
  const tokShort = (n) => {
    const v = Number(n) || 0;
    if (v >= 1e6) return `${(v / 1e6).toFixed(1).replace(/\.0$/, "")}M`;
    if (v >= 1e3) return `${(v / 1e3).toFixed(1).replace(/\.0$/, "")}k`;
    return String(Math.round(v));
  };
  const build = String((h && h.build) || "dev");
  const ver = String((h && h.version) || "?");
  const full = `文献 ${docs} · 片段 ${chunks} · 可框选 ${pages} 页`
    + ` · ${today} tok 今日 / ${month} 本月 · v${ver} · build ${build}`;
  el.innerHTML = narrow
    ? `文献 ${docs} · <span title="今日 token 用量（供应商原始计量）">${tokShort(todayN)} tok</span>`
      + (tiny ? "" : ` · <span class="badge" id="build-badge" title="v${esc(ver)}（点击复制构建信息）">v${esc(ver)}</span>`)
    : `文献 ${docs} 篇 · <span title="今日 token 用量（供应商原始计量）">${today} tok 今日</span> · `
      + `<span class="badge" id="build-badge" title="v${esc(ver)} · build ${esc(build)}`
      + `（点击复制构建/统计信息；Shift+点击强制刷新前端）">v${esc(ver)}</span>`;
  el.title = full;
  const bb = el.querySelector("#build-badge");
  if (bb) bb.onclick = (ev) => {
    if (ev && ev.shiftKey) {
      try { localStorage.removeItem("zjnote.build"); } catch (e) { /* ignore */ }
      location.reload();
      return;
    }
    try {
      copyText(full).then((ok) => toast(ok ? "构建/统计信息已复制" : "复制不可用", !!ok))
        .catch(() => { /* ignore */ });
    } catch (e) { /* ignore */ }
  };
}

function scheduleTasks(ms) {
  if (taskTimer) clearTimeout(taskTimer);
  taskTimer = setTimeout(pollTasks, ms);
}

/** v1.35.0（第 34 轮·P3）：**关闭网页 = 停止服务**（已确认决策）。
 *  用 `sendBeacon` 而不是 `fetch`：页面卸载时 fetch 会被浏览器掐断，beacon 能可靠发出去。
 *  服务端逻辑：没有后台任务 → 立刻退出；有任务 → 排队等任务结束再退（绝不半路掐掉）。
 *  `ZJNOTE_STAY=1` 时服务端直接忽略（长驻/调试逃生阀）。 */
function initPresence() {
  const bye = () => {
    try {
      const data = new Blob([JSON.stringify({ bye: true })], { type: "application/json" });
      if (navigator.sendBeacon && navigator.sendBeacon("/api/v1/presence", data)) return;
    } catch (e) { /* 回落 fetch */ }
    try { fetch("/api/v1/presence", { method: "POST", keepalive: true,
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ bye: true }) }); } catch (e) { /* 忽略 */ }
  };
  // 只在**真正卸载**时告别：`pagehide` 覆盖关闭标签页/窗口、前进后退被缓存的情况；
  // 不监听 `visibilitychange`——切到别的标签页不该把服务停掉。
  window.addEventListener("pagehide", bye);
  window.addEventListener("beforeunload", bye);
  // 心跳：让服务端知道"页面还活着"（仅用于状态展示，不触发退出）
  const beat = () => { try { fetch("/api/v1/presence", { method: "POST",
    headers: { "content-type": "application/json" }, body: "{}" }); } catch (e) {} };
  beat();
  try { setInterval(beat, 60000); } catch (e) { /* 非浏览器环境 */ }
}
try { window.__zjnotePresence = initPresence; } catch (e) { /* 非浏览器环境 */ }

function initTaskBar() {
  const bar = document.getElementById("taskbar");
  const pop = document.getElementById("taskpop");
  if (!bar) return;
  bar.onclick = (e) => {
    e.stopPropagation();
    if (!pop) return;
    if (pop.hidden) {
      // 重新打开：强制回列表（避免上次详情/旧 sig 残留）
      delete pop.dataset.detail;
      delete pop.dataset.sig;
      __taskViewSeq += 1;
    }
    pop.hidden = !pop.hidden;
    pollTasks();
  };
  // v1.31.0（第 30 轮）：**任务行可点 → 详情 → 撤销**。
  // 旧实现 `data-j` 只是标记，点上去毫无反应（用户实测："无法控制其中断也无法撤销"）。
  if (pop) {
    pop.addEventListener("click", (ev) => {
      // v1.49.x：分区头里的「忽略全部」——一次 ack 掉所有失败（逐条调 /ack）
      const ackall = ev.target.closest('[data-act="ackall"]');
      if (ackall) {
        ev.stopPropagation();
        ackAllFailed();
        return;
      }
      const row = ev.target.closest(".jb[data-j]");
      if (!row) return;
      ev.stopPropagation();
      // v1.35.0（P4）：进行中 → 详情（可撤销）；已完成 → **总结报告**（用户第 4 条后半句）
      // v1.49.x：失败行点开也走**详情**（那里才有"重试/忽略失败/查看原因"），
      //           否则用户看到失败点进去是一份"报告"，无处下手。
      const kind = row.dataset.kind || (row.dataset.live === "1" ? "live" : "history");
      if (kind === "live" || kind === "failed") openTaskDetail(row.dataset.j);
      else openTaskReport(row.dataset.j);
    });
  }
  // R53 P2-10：点 pop 内部（返回/复制）不触发全局关闭；点外部才关
  // v1.49.x：`#sys-health` 也是"触发器"——它的 onclick 会打开任务条，
  // 但紧接着冒泡到这里的 document 处理器，旧条件只豁免了 bar，于是**开了又被立刻关掉**。
  // 把所有合法触发器都列进豁免表，以后再加入口只需在这里加一行。
  const OPENERS = [bar, document.getElementById("sys-health")].filter(Boolean);
  document.addEventListener("click", (ev) => {
    if (!pop) return;
    if (pop.contains(ev.target)) return;
    if (OPENERS.some((o) => o.contains(ev.target))) return;
    resetTaskList({ hide: true });
  });
  pollTasks();
}

/* 诊断：?dbgvw=1 时把布局视口宽度写进顶栏（截图里可直接读出来，用于核对截图视口） */
function initVwBadge() {
  const q = new URLSearchParams((location.hash.split("?")[1] || ""));
  if (q.get("dbgvw") !== "1") return;
  const el = document.getElementById("topstat");
  const paint = () => {
    if (el) el.textContent = `VW=${document.documentElement.clientWidth} ` +
      `CW=${Math.round(document.getElementById("s-body")?.getBoundingClientRect().width || 0)}`;
  };
  paint();
  setTimeout(paint, 300);
  setTimeout(paint, 1200);
  window.addEventListener("resize", paint);
}
initVwBadge();
initTaskBar();
initPresence();
document.querySelectorAll("#nav button").forEach((b) => {
  b.onclick = () => go(b.dataset.view);
});

document.addEventListener("keydown", (e) => {
  if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) {
    e.preventDefault();
    document.getElementById("p-q")?.focus();
    if (current !== "papers") go("papers");
  }
  if (e.key === "Escape") {
    const tpop = document.getElementById("taskpop");
    if (tpop && !tpop.hidden) { resetTaskList({ hide: true }); return; }
    document.getElementById("p-detail").hidden = true;
  }
});

function showBootbar(h) {
  const bar = document.getElementById("bootbar");
  const s = h.stats || {};
  const docs = s.documents ?? 0;
  const chunks = s.chunks ?? 0;
  const hasIndex = chunks > 0;
  const missingKey = (h.budget === undefined);
  if (docs === 0) {
    bar.hidden = false; bar.style.display = "";
    bar.innerHTML = `🈳 库里还没有文献。把论文放进 <code>papers/&lt;领域&gt;/&lt;编号&gt;/</code>，
      或用 <code>python3 -m zjnote ingest zip --zip &lt;压缩包&gt;</code> 批量入库。
      <button class="x" onclick="document.getElementById('bootbar').hidden=true">知道了</button>`;
    return;
  }
  if (!hasIndex) {
    bar.hidden = false;
    bar.innerHTML = `提示：还没建检索索引（当前只有 ${docs} 篇文献元数据可浏览，检索/问答为空）。
      在终端运行 <code>python3 -m zjnote index build --resume --workers 4</code>，完成后点这里
      <button onclick="location.reload()" class="small">刷新页面</button>
      <button class="x" onclick="document.getElementById('bootbar').hidden=true">知道了</button>`;
    return;
  }
  bar.hidden = true;
  void missingKey;
}


/** v1.16.0（R14-P0）：build 监视器。
 *  页面开着不动的时候，服务端可能已经换了前端（我们改代码/重启）；这里每 90s + 每次回到前台
 *  比对一次 build，不一致就自动刷新一次（sessionStorage 记一次，避免死循环）。
 *  `?probe=2` 的门禁页面不刷新：否则探针会拿到半截 DOM。
 */
let _buildTimer = null;
export function watchBuild(serverBuild) {
  if (!serverBuild) return;
  let initial = (typeof window !== "undefined" && window.__zjnoteBuild) || "";
  try { initial = initial || localStorage.getItem("zjnote.build") || ""; } catch (e) {}
  try { localStorage.setItem("zjnote.build", serverBuild); } catch (e) {}
  if (!initial) window.__zjnoteBuild = serverBuild;
  const isProbe = (() => {
    try { return new URLSearchParams((location.hash.split("?")[1] || "")).get("probe") === "2"; }
    catch (e) { return false; }
  })();
  if (isProbe) return;
  const check = async () => {
    try {
      const h = await api.health();
      const cur = window.__zjnoteBuild || serverBuild;
      if (h.build && cur && h.build !== cur) {
        const key = "zjnote.reload." + h.build;
        try {
          if (sessionStorage.getItem(key)) return;
          sessionStorage.setItem(key, "1");
        } catch (e) {}
        toast("检测到新版本，正在刷新…", true, 1200);
        setTimeout(() => location.reload(), 300);
      }
    } catch (e) { /* 网络抖动忽略 */ }
  };
  if (_buildTimer) clearInterval(_buildTimer);
  _buildTimer = setInterval(check, 90000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) check(); });
}

async function boot() {
  // v1.22.0（R21-③）：**先渲染视图，再补顶栏统计**。
  // 旧实现 `await api.health()` 挡在所有视图之前——这条接口在 1.3 GB 库上要 2.8 s，
  // 于是"点任何页签都像卡住了"（用户原话："每次点击设置界面都要载入好久"）。
  // 现在：把 hash 路由立刻切过去（页面结构瞬间出现），顶栏数字随后异步补上。
  const h0 = parseHash();
  try { if (h0) { const p0 = Object.fromEntries(h0.params);
    if (p0.tr === "1") reader.setAutoTranslate(true); go(h0.view, p0); } else { go("papers"); } }
  catch (e) { /* 路由失败不阻塞后续 */ }
  try {
    const h = await api.health();
    window.__lastHealth = h;                 // v1.32.0：顶栏轮询复用（build/token 不必每次重取）
    const _lp = document.getElementById("libpath");
  if (_lp) {
    const _docs = (h && h.stats && h.stats.documents) || 0;
    _lp.textContent = `本地知识库 · ${_docs} 篇 · 数据不出本机`;
    _lp.title = h.library || "";
  }
    const s = h.stats || {};
    const pages = s.page_layout ?? 0;
    renderTopStat(h);
    // v1.16.0（R14-P0）：**版本纪律**。页面里记录的 build 与服务器不一致 ⇒ 说明前端是旧的，
    // 立刻刷新一次（只刷一次，用 sessionStorage 防抖）。用户永远不该看到"隔夜前端"。
    const pageBuild = (typeof window !== "undefined" && window.__zjnoteBuild) || "";
    try {
      if (pageBuild && h.build && pageBuild !== h.build) {
        console.warn("[zjnote] build 不一致，刷新前端", { pageBuild, serverBuild: h.build });
        watchBuild(h.build);
      } else {
        watchBuild(h.build || "");
      }
    } catch (e) { /* 忽略 */ }
    window.__zjnoteHealth = h;
    showBootbar(h);
    // 路由已在函数开头切过（v1.20.0 起落地页固定为文献池；深链仍直达），这里不再重复 go()。
  } catch (e) {
    document.getElementById("topstat").textContent = "服务未就绪";
    toast("无法连接本地服务：" + e.message, false);
    if (!h0) go("papers");
  }
  loadAdvice();
  window.__llmReload = loadLlmBanner;
  // 供各视图按钮做“先提示再动作”的统一入口（v1.52.0）；返回 true 表示已拦截并提示。
  window.__llmBlock = (task, label) => {
    try {
      const m = window.__llmTaskReady || {};
      if (m[task] === false) {
        toast(`未配置可用模型：${label || task}暂时不可用。请先到「设置 → 模型来源」配置 API Key`, false);
        return true;
      }
    } catch (e) { /* ignore */ }
    return false;
  };
  loadLlmBanner();
  window.__booted = true;
}

let _llmBannerGen = 0;
export async function loadLlmBanner() {
  const bar = document.getElementById("llm-bar");
  if (!bar) return;
  const _g = ++_llmBannerGen;
  try {
    const st = await api.llmStatus();
    if (_g !== _llmBannerGen) return;
    try {
      window.__llmTaskReady = Object.fromEntries((st.tasks || []).map((t) => [t.task, !!t.ok]));
      window.__llmReady = !!st.ok;
    } catch (e) { /* ignore */ }
    if (!st || st.ok) {
      bar.dataset.dismissed = "";
      bar.hidden = true; bar.style.display = "none"; bar.innerHTML = ""; return;
    }
    // v1.52.0（UI 审查 F-01/02）：必须重置 inline display（collapseBars 会把空条设 none）；
    // 隐藏时清空内容，切视图/配好 Key 后旧横幅不会“复活”。
    if (bar.dataset.dismissed === "1") {
      bar.hidden = true; bar.style.display = "none"; return;
    }
    const missing = (st.tasks || []).filter((t) => !t.ok);
    const names = missing.map((t) => t.label || t.task).slice(0, 4).join(" / ")
      + (missing.length > 4 ? ` 等 ${missing.length} 项` : "");
    bar.hidden = false;
    bar.style.display = "";
    bar.className = "llm-warn";
    bar.innerHTML = `<b>模型未就绪</b>：${esc(names || "AI 任务")}暂时不可用。`
      + `<span class="muted small">可先只导入元数据/阅读已译内容；需要 AI 时先配置可用 API Key。</span>`
      + `<button class="small" id="llm-go-settings">去设置</button>`
      + `<button class="small ghost" id="llm-x">知道了</button>`;
    const goBtn = document.getElementById("llm-go-settings");
    if (goBtn) goBtn.onclick = () => { go("settings"); };
    const x = document.getElementById("llm-x");
    if (x) x.onclick = () => {
      bar.dataset.dismissed = "1";
      bar.hidden = true; bar.style.display = "none"; bar.innerHTML = "";
    };
  } catch (e) { bar.hidden = true; bar.style.display = "none"; }
}

export async function loadAdvice() {
  const bar = document.getElementById("advice-bar");
  try {
    const { advice } = await api.advice();
    if (!advice || !advice.length) { bar.hidden = true; bar.style.display = "none"; return; }
    bar.hidden = false;
    bar.style.display = "";
    bar.innerHTML = `<b class="small">综述建议</b>` + advice.slice(0, 4).map((a) => {
      const d = a.detail || {};
      const label = { new_papers: "文献增量", venue: "顶会事件", milestone: "新范式", stale: "版本陈旧" }[a.trigger_kind] || a.trigger_kind;
      return `<span class="adv"><span class="badge dom">${esc(label)}</span>
        <span>${esc(d.title || a.slug)}：${esc(d.reason || "")}</span>
        <button data-adv-go="${esc(a.slug)}">去综述</button>
        <button data-adv-x="${esc(a.advice_id)}" class="ghost">忽略</button></span>`;
    }).join("");
    bar.querySelectorAll("[data-adv-go]").forEach((b) => {
      b.onclick = () => { go("survey"); survey.select(b.dataset.advGo); };
    });
    bar.querySelectorAll("[data-adv-x]").forEach((b) => {
      b.onclick = async () => { await api.adviceDismiss(b.dataset.advX); b.closest(".adv").remove(); };
    });
  } catch (e) { bar.hidden = true; }
}

boot();

// v1.54.0：全局 Esc 优先关闭最上层临时模态（阅读器快捷键/对齐诊断/论文详情里的编辑元数据等）。
// 旧行为：Esc 先触发阅读器 onKey → 直接返回文献池，模态留在页面上/或用户被带离当前页（用户侧实测）。
// capture 阶段拦截，避免各视图的 Esc 快捷键（返回/退出阅读器）抢跑；按钮文案优先点关闭键，退化为移除。
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const ms = [...document.querySelectorAll(".modal-mask")].filter((m) =>
    !m.hidden && (m.offsetWidth || m.offsetHeight || m.getClientRects().length));
  if (!ms.length) return;
  const top = ms[ms.length - 1];
  const btn = [...top.querySelectorAll("button")].find((b) =>
    /^(知道了|关闭|取消|×|x|OK)$/i.test((b.innerText || "").trim()))
    || top.querySelector("[data-x]");
  e.preventDefault();
  e.stopImmediatePropagation();
  if (btn) btn.click(); else top.remove();
}, true);
