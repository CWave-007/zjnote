// 问答：结构化 claims + 引用徽标 + 点击反查（跳到阅读器并框选原文）
import { api, waitJob } from "./api.js";
import { esc, toast } from "./util.js";

const $ = (s) => document.querySelector(s);
let last = null;

export function prefill(q, ctx) {
  $("#a-q").value = q;
  $("#a-q").focus();
  // 记录"这道题从哪一段来的"（v1.9.0：问答历史要能回溯到 doc/page/段落）
  window.__askCtxLast = ctx || null;
  const bar = document.getElementById("a-ctx");
  if (bar) {
    bar.hidden = !ctx;
    bar.textContent = ctx
      ? `来自 《${ctx.title || ctx.docId}》 p${ctx.page} 第 ${ctx.paraIndex} 段 · ${ctx.role || "body"}`
      : "";
  }
}

/** 深链参数必须在**模块加载时**读一次：applyView → writeHash 会把 hash 重写掉
 *  （历史缺陷 E23/E35 同一类），届时 `#ask?thread=…` 里的 thread 已经不存在。 */
const DEEPLINK_THREAD = (() => {
  try {
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    return q.get("thread") || "";
  } catch (e) { return ""; }
})();

function updateAskEmpty() {
  const empty = document.getElementById("a-empty");
  const out = document.getElementById("a-out");
  if (!empty || !out) return;
  const hasMsgs = !!out.querySelector(".ask-msg,.ans,.claim,.empty");
  empty.hidden = hasMsgs;
  // R53 P5-02：空态自带示例；避免与输入框下方示例行同屏重复
  const ex = document.getElementById("ask-examples");
  if (ex) ex.hidden = !hasMsgs;
}

/** v1.54.0：提问示例按**当前文献库**生成（demo=Transformer/Qwen/DeepSeek；旧静态示例写死 CPO/硅光，
 *  在 demo 库里点示例必然拒答，展示效果差）。无文献时退回通用问题；不改变输入/发送语义。 */
async function refreshExamples() {
  const exBox = document.getElementById("ask-examples");
  const emBox = document.querySelector("#a-empty .ask-empty-ex");
  if (!exBox) return;
  let items = [];
  try {
    const r = await fetch("/api/v1/papers?per=3&page=1&sort=added&order=desc").then((x) => x.json());
    items = (r && r.items) || [];
  } catch (e) { items = []; }
  const short = (t) => {
    const s0 = String(t || "").replace(/[:：].*$/, "").trim();
    return s0.length > 26 ? s0.slice(0, 26) + "…" : s0;
  };
  let exs;
  if (items.length >= 2) {
    const a = short(items[0] && items[0].title), b = short(items[1] && items[1].title);
    exs = [
      [`${a} 的核心贡献是什么？`, `${a} 的核心贡献`],
      [`${a} 与 ${b} 的主要差异是什么？`, `${a} vs ${b}`],
      ["这批论文的共同局限与未解决问题？", "共同局限与未解决问题"],
    ];
  } else {
    exs = [
      ["这个方向有哪些代表性工作？", "代表性工作"],
      ["主要方法之间有什么差异？", "方法差异"],
      ["这批论文有哪些局限？", "局限与未解决问题"],
    ];
  }
  exBox.innerHTML = `<span class="muted small">试试：</span>` + exs.map(([v, label]) =>
    `<button class="small ghost" data-ex="${esc(v)}">${esc(label)}</button>`).join("");
  exBox.querySelectorAll("[data-ex]").forEach((b) => {
    b.onclick = () => { const q = $("#a-q"); q.value = b.dataset.ex; askNow(); };
  });
  if (emBox) {
    emBox.innerHTML = exs.slice(0, 2).map(([v, label]) =>
      `<button class="small" data-ex="${esc(v)}">${esc(label)}</button>`).join("");
    emBox.querySelectorAll("[data-ex]").forEach((b) => {
      b.onclick = () => { const q = $("#a-q"); q.value = b.dataset.ex; askNow(); };
    });
  }
}

export async function show() {
  updateAskEmpty();
  refreshExamples();
  const _out = document.getElementById("a-out");
  if (_out && !_out.__r53Obs) {
    _out.__r53Obs = new MutationObserver(() => updateAskEmpty());
    _out.__r53Obs.observe(_out, { childList: true, subtree: true });
  }
  renderHistory();
  loadThreads();
  initRouteBar();          // v1.15.0：来源/模型/思考选择器（切换即写回全局 ask 路由）
  resumePending();
  // 深链：#ask?thread=<tid> → 直接打开该会话。
  // 优先用"运行期"的 thread（含页面内跳转/home 回退），再退回模块加载时捕获的值。
  const _tid = (typeof window !== "undefined" && window.__zjnoteThread) || DEEPLINK_THREAD;
  if (_tid) openThread(_tid);
}

/** 服务端问答历史（落库，可回溯来源） */
async function loadThreads() {
  const box = document.getElementById("a-threads");
  if (!box) return;
  try {
    const r = await fetch("/api/v1/ask/history?limit=30").then((x) => x.json());
    const rows = r.threads || [];
    const _day = (ts) => {
      const d = new Date(String(ts || "").replace(" ", "T"));
      if (Number.isNaN(d.getTime())) return "更早";
      const now = new Date();
      const d0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
      const t0 = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
      return t0 >= d0 ? "今天" : (t0 === d0 - 86400000 ? "昨天" : "更早");
    };
    if (!rows.length) { box.innerHTML = `<div class="muted small" style="padding:8px">还没有历史提问</div>`; return; }
    const groups = { "今天": [], "昨天": [], "更早": [] };
    for (const t of rows) groups[_day(t.created_at)].push(t);
    const rowHtml = (t) => `<div class="thread" data-t="${esc(t.thread_id)}">
        <div class="tq">${esc((t.title || t.q || "").slice(0, 40))}</div>
        <div class="muted small"><span>${esc(String(t.created_at || "").slice(5, 16))} ·
          <span title="每轮 = 1 个提问 + 1 个回答">${t.turns ?? 0} 轮</span></span>
          <button class="del" title="删除该会话" data-del="${esc(t.thread_id)}">✕</button></div>
      </div>`;
    box.innerHTML = Object.entries(groups).filter(([, v]) => v.length)
      .map(([k, v]) => `<div class="thread-group">${k}（${v.length}）</div>${v.map(rowHtml).join("")}`)
      .join("");
    box.querySelectorAll("[data-t]").forEach((el) => {
      el.onclick = () => openThread(el.dataset.t);
    });
    box.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = (e) => { e.stopPropagation(); deleteThread(b.dataset.del, b); };
    });
  } catch (e) { /* 历史不可用不影响提问 */ }
}

/** 删除整个会话（用户决策 A：整条会话删，不做逐条）。删前二次确认，删后刷新列表。 */
async function deleteThread(tid, btn) {
  const row = btn && btn.closest("[data-t]");
  const title = row ? (row.querySelector(".tq")?.textContent || "").slice(0, 30) : "";
  if (!window.confirm(`删除会话「${title}」及其全部问答？\n此操作不可撤销。`)) return;
  try {
    const r = await fetch(`/api/v1/ask/thread/${encodeURIComponent(tid)}`, { method: "DELETE" });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
    if (window.__askThreadId === tid) {
      window.__askThreadId = null;
      const out = $("#a-out");
      if (out) out.innerHTML = `<div class="empty">会话已删除</div>`;
    }
    toast(`已删除会话（${d.messages || 0} 条消息）`, true);
    loadThreads();
  } catch (e) { toast("删除失败：" + e.message, false); }
}

/** 打开历史会话：渲染成**对话流**（v1.11.0，R5/L2）。
 *  旧实现只回看"最后一条答案"，看不出这是连续对话；现在 user/assistant 成对接排，
 *  每条回答带置信度、引用数、时间与「追问」按钮（追问会把上文与 thread 一起带上）。 */
async function openThread(tid) {
  const out = $("#a-out");
  try {
    const d = await fetch(`/api/v1/ask/thread/${encodeURIComponent(tid)}`).then((x) => x.json());
    const msgs = d.messages || [];
    if (!msgs.length) { out.innerHTML = `<div class="empty">该会话还没有消息</div>`; return; }
    window.__askThreadId = tid;
    document.querySelectorAll("#a-threads .thread").forEach((el) => {
      el.classList.toggle("on", el.dataset.t === tid);
    });
    const html = msgs.map((m) => {
      const t = String(m.created_at || "").slice(5, 16);
      if (m.role === "user") {
        const src = m.source_doc
          ? `<div class="msg-src">来自 ${esc(m.source_doc)} p${esc(String(m.source_page || ""))}`
            + ` 第 ${esc(String(m.source_para || ""))} 段</div>` : "";
        return `<div class="ask-msg user" data-msg="${esc(m.msg_id || "")}">
            <div class="bubble">${esc(m.question || "")}</div>
            <div class="meta">${esc(t)}${src}</div></div>`;
      }
      const a = m.answer || {};
      const conf = a.confidence || "low";
      return `<div class="ask-msg assistant" data-msg="${esc(m.msg_id || "")}">
          <div class="bubble">${answerHtml(a)}</div>
          <div class="meta"><span class="conf ${esc(conf)}">${esc(conf)}</span>
            · ${routeLine(a, m)}
            · ${esc(t)}
            <button class="small ghost" data-followup="${esc(m.msg_id || "")}">追问</button></div></div>`;
    }).join("");
    out.innerHTML = `<div class="ask-stream">${html}</div>`;
    bindCites(out);
    out.querySelectorAll("[data-followup]").forEach((b) => {
      b.onclick = () => {
        const q = $("#a-q");
        q.value = "关于上一条回答，请再具体说明：";
        q.focus();
        q.setSelectionRange(q.value.length, q.value.length);
        window.__askCtxLast = window.__askCtxLast || null;
      };
    });
    out.scrollTop = out.scrollHeight;
  } catch (e) { toast("历史读取失败：" + e.message, false); }
}

/** 答案的**全量**渲染（v1.12.0，A1）：实时与历史共用同一个渲染器。
 *  历史会话此前只渲染 claim 文本，引用细节/证据/耗时/tokens 全丢（用户投诉"信息不全"）——
 *  根因是两处各写一套简化模板，现在收敛到 answerHtml()，两边不可能再漂移。 */
function answerHtml(a) {
  const claims = a.claims || [];
  const st = a.stats || {};
  const ti = a.timings_ms || {};
  const us = a.usage || {};
  const ev = a.evidence || [];
  const cites = claims.reduce((n, c) => n + ((c.sources || []).length), 0);
  const conf = a.confidence || "low";

  const claimRows = claims.map((c) => {
    const refs = (c.sources || []).map((x) =>
      `<a class="cit" data-doc="${esc(x.doc_id || "")}" data-page="${x.page || 1}"
          data-cs="${x.char_start || 0}" data-ce="${x.char_end || 0}"
          data-quote="${esc((x.quote || "").slice(0, 120))}"
          data-strength="${esc(c.anchor_strength || "")}"
          title="${esc((x.title || "").slice(0, 60))} p.${esc(x.page || "-")}｜点开原文并框选">[${x.n}]</a>`).join("");
    const srcs = (c.sources || []).map((x) =>
      `<div class="cit-src"><a data-doc="${esc(x.doc_id || "")}" data-page="${x.page || 1}"
          data-cs="${x.char_start || 0}" data-ce="${x.char_end || 0}"
          data-quote="${esc((x.quote || "").slice(0, 120))}" data-strength="${esc(c.anchor_strength || "")}">
          [${x.n}] ${esc((x.title || x.doc_id || "").slice(0, 60))}</a>
        <span class="muted small">· p.${esc(x.page || "-")} · ${esc(x.source_type || "")}</span>
        ${x.quote ? `<div class="quote">「${esc(String(x.quote).slice(0, 160))}」</div>` : ""}</div>`).join("");
    const _strength = ["strong", "weak", "unsupported", "unknown"].includes(c.anchor_strength)
      ? c.anchor_strength : "unknown";
    const _TAG = { strong: "● 强锚定", weak: "◐ 弱锚定", unsupported: "○ 未锚定", unknown: "? 未核验" };
    return `<div class="claim ${esc(_strength)}">
      <span class="claim-tag">${_TAG[_strength]}</span>
      <div class="txt">${esc(c.text || "")} ${refs}</div>
      ${srcs ? `<details class="cite-det"><summary>引用 ${(c.sources || []).length} 处</summary>${srcs}</details>` : ""}
    </div>`;
  }).join("");

  const evRows = ev.map((e) => `
    <div class="ev">
      <div class="h"><span class="chip">[${e.n}]</span>
        <a href="#" data-doc="${esc(e.doc_id || "")}" data-page="${e.page || 1}"
           data-cs="${e.char_start || 0}" data-ce="${e.char_end || 0}"
           data-quote="${esc((e.text || "").slice(0, 120))}">${esc((e.title || e.doc_id || "").slice(0, 80))}</a>
        <span class="muted small">p.${esc(e.page || "-")} · ${esc(e.source_type || "")}</span>
      </div>
      <div class="body">${esc((e.text || "").slice(0, 400))}</div>
    </div>`).join("");


  const detail = `<details class="ans-det">
      <summary>明细 · 引用 ${cites} 处 · 论断 ${st.claims || claims.length}（强 ${st.strong || 0}/弱 ${st.weak || 0}/弃 ${st.dropped || 0}）
        · 证据 ${ev.length} · 用时 ${ti.total || 0}ms</summary>
      <div class="det-grid">
        <div>置信度</div><div><b>${esc(conf)}</b>${a.refused ? " · 已拒答" : ""}</div>
        <div>耗时</div><div>检索 ${ti.retrieve || 0}ms · 重排 ${ti.rerank || 0}ms · 生成+核验 ${ti.verify || 0}ms · 合计 ${ti.total || 0}ms</div>
        <div>Token</div><div>入 ${(us.tokens_in || 0).toLocaleString()} · 出 ${(us.tokens_out || 0).toLocaleString()} · ${esc(us.model || "—")}${us.cached ? " · 缓存命中" : ""}</div>
        <div>检索词</div><div>${(a.queries || []).map((q) => esc(q)).join(" · ") || "—"}</div>
        <div>引用</div><div>${cites} 处（点击编号跳原文框选）</div>
      </div>
      ${ev.length ? `<h4>证据（${ev.length}）</h4>${evRows}` : ""}
      ${(a.warnings || []).length ? `<div class="muted small">告警：${(a.warnings || []).map((w) => esc(String(w))).join("；")}</div>` : ""}
      ${a.refused ? `<div class="refuse">${esc(a.unanswered || "")}</div>` : ""}
      ${a.unanswered && !a.refused ? `<div class="muted small">补充：${esc(a.unanswered)}</div>` : ""}
    </details>`;

  return (claimRows || `<div class="muted small">（未返回可核验结论）</div>`) + detail;
}

/** 引用点击 → 打开阅读器并框选（实时/历史共用一个绑定） */
function bindCites(root) {
  root.querySelectorAll("[data-doc]").forEach((a) => {
    a.onclick = (e) => {
      e.preventDefault();
      const doc = a.dataset.doc;
      if (!doc) return;
      window.zjnote.openReader(doc, Number(a.dataset.page || 1));
      setTimeout(() => {
        import("./reader.js").then((r) => r.highlight({
          doc_id: doc, page: Number(a.dataset.page || 1),
          char_start: Number(a.dataset.cs || 0), char_end: Number(a.dataset.ce || 0),
          quote: a.dataset.quote || "", anchor_strength: a.dataset.strength || "strong",
        }));
      }, 350);
    };
  });
}

const HIST_KEY = "zjnote.ask.history";

function loadHist() {
  try { return JSON.parse(localStorage.getItem(HIST_KEY) || "[]"); } catch (e) { return []; }
}
function saveHist(rec) {
  const h = loadHist().filter((x) => x.q !== rec.q);
  h.unshift(rec);
  try { localStorage.setItem(HIST_KEY, JSON.stringify(h.slice(0, 8))); } catch (e) {}
}
/** v1.17.0（R16-②）：「最近提问（本机保存）」整块下线（占用整行，历史已在左侧会话列表）。
 *  `loadHist/saveHist` 仍然保留：`PEND_KEY` 断点恢复不依赖它，但导出/调试还在用。 */
function renderHistory() {
  const box = document.getElementById("a-hist");
  if (box) box.innerHTML = "";
}

const PEND_KEY = "zjnote.ask.pending";

async function askNow() {
  const q = $("#a-q").value.trim();
  if (!q) return toast("请输入问题", false);
  if (window.__llmBlock && window.__llmBlock("ask", "问答")) return;
  const out = $("#a-out");
  out.innerHTML = `<div class="empty"><span class="spinner"></span> 检索 → 重排 → 生成 → 引用核验…<br>
    <span class="small">后台运行：可以切到别的页面，回来还能看到结果</span></div>`;
  const source = window.__askCtxLast || null;
  // v1.54.0：打开历史会话/追问后，新问题必须带上 thread_id 才能接在同一会话里。
  // 旧实现只发 {question, limit, source} → 后端每次都新建 thread（"追问会把上文带上"名不副实；
  // 用户侧实测：打开会话后追问生成新会话、turns 仍为 1）。
  const _tid = (typeof window !== "undefined" && window.__askThreadId) || "";
  try {
    const r = await api.askAsync({ question: q, limit: 8, source,
                                  ...(_tid ? { thread_id: _tid } : {}) });
    if (r && r.answer) {                       // 极少：后端同步返回
      last = r.answer; render(r.answer); saveHist({ q, at: Date.now() }); return;
    }
    const jid = r.job_id;
    try { localStorage.setItem(PEND_KEY, JSON.stringify({ q, jid, at: Date.now() })); } catch (e) {}
    await finishJob(jid, q);
  } catch (e) {
    // 错误分型：别再"任何异常都提示模型不可用"（E35 里就是这样把 JS 契约错误伪装成 provider 问题）
    const st = Number(e && e.status) || 0;
    const kind = st === 0 ? "网络/前端错误"
      : st === 401 || st === 403 ? "鉴权失败（密钥无效/未配置）"
      : st === 404 ? "接口不存在（前端契约错误，请报告）"
      : st >= 500 ? "服务端错误"
      : `HTTP ${st}`;
    const hint = e.hint || (st === 401 || st === 403
      ? "到设置页填 DeepSeek API Key，或运行 zjnote provider check"
      : st === 404 ? `请报告：${esc(e.message)}` : "可重试；持续失败请查看 data/logs/");
    out.innerHTML = `<div class="refuse">问答失败（${esc(kind)}）：${esc(e.message)}<br>
      <span class="small">${hint}</span></div>`;
  }
}

async function finishJob(jid, q) {
  try { window.__zjnoteViewJob = jid; } catch (e) {}   // 任务条据此排除"正在看的这个任务"
  const out = $("#a-out");
  const j = await waitJob(jid, (st) => {
    const msg = (st.progress || []).slice(-1)[0];
    if (msg && msg.msg) {
      out.innerHTML = `<div class="empty"><span class="spinner"></span> ${esc(msg.msg)}</div>`;
    }
  }, 1500, 600000);
  try { localStorage.removeItem(PEND_KEY); } catch (e) {}
  try { window.__zjnoteViewJob = ""; } catch (e) {}
  const ans = (j.result && j.result.answer) || j.result;
  if (!ans) { out.innerHTML = `<div class="refuse">问答失败：任务无结果</div>`; return; }
  last = ans;
  // 记住本轮 thread：之后继续提问 = 同一会话的追问；刷新/新开会话由后端 thread 列表恢复。
  const _tid2 = String((ans && (ans.thread_id || ans.threadId)) || "").trim();
  if (_tid2) {
    try { window.__askThreadId = _tid2; } catch (e) { /* ignore */ }
    document.querySelectorAll("#a-threads .thread").forEach((el) => {
      el.classList.toggle("on", el.dataset.t === _tid2);
    });
  }
  render(ans);
  saveHist({ q: q || "", at: Date.now() });
  loadThreads();
}

/** 进页面时若上次提问还在跑 / 已完成但你切走了，直接恢复 */
export async function onEnter() {
  await initRouteBar();
  return resumePending();
}

export async function resumePending() {
  let pend = null;
  try { pend = JSON.parse(localStorage.getItem(PEND_KEY) || "null"); } catch (e) {}
  if (!pend || !pend.jid) return false;
  const out = $("#a-out");
  if (out) out.innerHTML = `<div class="empty"><span class="spinner"></span> 上次提问还在后台运行…</div>`;
  try { await finishJob(pend.jid, pend.q); return true; } catch (e) { return false; }
}

/** v1.15.0（R13-3）：问答页的"来源 / 模型 / 思考"选择器。
 *  用户决策：**切换即写回全局 ask 路由**（下次进来还是这个组合），保存后立即生效。 */
import { saveAskFields, subscribeRoute, fetchAskRoute } from "./route.js";

async function initRouteBar() {
  const profSel = document.getElementById("a-route-prof");
  const modelSel = document.getElementById("a-route-model");
  const thinkSel = document.getElementById("a-route-think");
  const state = document.getElementById("a-route-state");
  if (!profSel || !modelSel || !thinkSel) return;
  let data = null;
  try {
    data = await fetch("/api/v1/providers").then((r) => r.json());
  } catch (e) {
    if (state) state.textContent = "读取来源失败";
    return;
  }
  // v1.32.0：**失效来源不再被静默隐藏**（用户 2026-11-14：南湖 MaaS 失效后"选了又被还原"，
  // 完全看不出原因）。现在照常列出并标「不可用」，选中时给出明确拒绝理由。
  const provs = (data.profiles || []);
  const routes = data.routes || {};
  const cur = routes.ask || {};
  profSel.innerHTML = provs.map((p) => {
    const off = p.enabled === false;
    const label = (p.label || p.profile) + (off ? "（不可用：已停用/无密钥）" : "");
    return `<option value="${esc(p.profile)}"${off ? ' data-off="1"' : ""}>${esc(label)}</option>`;
  }).join("");
  // v1.16.0（R14-P3）：**模型跟来源走**。之前是全来源并集，能选出"deepseek 来源 + 南湖模型"
  // 这种运行期必然 400 的组合（用户实测过）。现在只列当前来源的模型；手动输入框仍然保留。
  const fillModels = () => {
    const p = provs.find((x) => x.profile === profSel.value);
    const ms = (p && p.models) || [];
    const keep = (profSel.value === cur.profile && cur.model) ? cur.model : "";
    modelSel.innerHTML = ms.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("")
      + (keep && !ms.includes(keep) ? `<option value="${esc(keep)}">${esc(keep)}（配置值，来源清单里没有）</option>` : "");
    if (keep && [...modelSel.options].some((o) => o.value === keep)) modelSel.value = keep;
  };
  if (cur.profile) profSel.value = cur.profile;
  fillModels();
  thinkSel.value = cur.thinking || "off";
  if (state) state.textContent = "";   // R53 P5-03：下拉已展示同样信息，不再重复
  // v1.17.0（R16-③）：**只提交本次改动的字段**（服务端其余字段保持不变）。
  // 旧实现把三个字段一起写，于是"旧标签页只改思考"会把设置页刚改的 profile/model 顶回去。
  const save = async (field) => {
    try {
      // v1.32.0：**切来源必须连 model 一起提交**。旧实现只发 profile，
      // `saveAskFields` 会与服务器当前 ask 路由合并 → `model` 还是**旧来源**的模型 →
      // `models.includes()` 必然失败 → 抛错 → 控件被还原，用户看到"切了不生效"。
      const patch = field === "profile"
        ? { profile: profSel.value, model: modelSel.value }
        : { [field]: field === "model" ? modelSel.value : thinkSel.value };
      const _pickedOff = provs.find((p) => p.profile === profSel.value && p.enabled === false);
      if (field === "profile" && _pickedOff) {
        throw new Error(`来源「${_pickedOff.label || _pickedOff.profile}」不可用（已停用或无密钥），`
          + "请先到设置页把它启用/补密钥");
      }
      const next = await saveAskFields(patch, { providers: provs });
      if (field === "profile" && next.model) {
        fillModels();
        modelSel.value = next.model;
      }
      // 回读服务端值再显示（证明真的写进去了，而不是前端自说自话）
      try {
        const fresh = await fetchAskRoute();
        const a = fresh.ask || {};
        if (state) state.textContent = `已切换（服务端已生效）：${a.profile} · ${a.model} · 思考 ${a.thinking}`;
      } catch (e2) {
        if (state) state.textContent = `已切换：${next.profile} · ${next.model} · 思考 ${next.thinking}（下次提问生效）`;
      }
    } catch (e) {
      // v1.32.0：失败必须**显眼**（旧实现只写灰字状态行，用户以为"切换无效"）
      if (state) state.textContent = "切换失败：" + e.message;
      try { toast("切换失败：" + e.message, false); } catch (e2) { /* 忽略 */ }
      try { await reloadBar(); } catch (e2) { /* 忽略 */ }
    }
  };
  const reloadBar = async () => {
    const fresh = await fetchAskRoute();
    const a = fresh.ask || {};
    if (a.profile) profSel.value = a.profile;
    fillModels();
    if (a.model) modelSel.value = a.model;
    if (a.thinking) thinkSel.value = a.thinking;
    if (state) state.textContent = `当前：${a.profile || "—"} · ${a.model || "—"} · 思考 ${a.thinking || "off"}`;
  };
  profSel.onchange = () => { cur.model = ""; fillModels(); save("profile"); };
  modelSel.onchange = () => save("model");
  thinkSel.onchange = () => save("thinking");
  // 另一端（设置页/别的标签页）改了路由 → 这里自动跟上，不覆盖、不重写。
  subscribeRoute(() => { reloadBar().catch(() => {}); });
}


/** v1.16.1（R15-2）：**共用**的"谁答的"一行（实时答案与历史回看必须同一口径）。
 *  - 新记录：`profile · model · 思考 level`（来自 answer.usage）
 *  - 旧记录（v1.15 之前没有 usage）：显示 `旧记录 · 仅模型`，不伪造思考等级
 *  - 同一会话里换过模型：每条回答各自显示，天然可区分
 */
export function routeLine(a, m) {
  const us = (a && a.usage) || {};
  const model = us.model || (m && m.model) || "";
  // v1.54.0（用户侧视觉审计）：不把内部 provider 代号（nanhuinfer / deepseek-official）直接摆在用户面前。
  const _PROF_ZH = { "nanhuinfer": "南湖 MaaS", "deepseek-official": "DeepSeek 官方" };
  const prof = _PROF_ZH[us.profile] || us.profile || "";
  const think = us.thinking || "";
  // v1.16.1（R15-2）：**只要缺来源或缺思考档，就明确标"旧记录"**。
  // 旧数据里常见 `usage={model}`（有模型、没来源/思考），只显示"— · 模型"会被误读成"没有留痕"。
  if (!us.profile || !us.thinking) {
    if (!model) return `<span class="muted small">旧记录（未保存来源/思考）</span>`;
    return `<span class="muted small" title="该条产生于 v1.15 之前，没有保存来源与思考等级"
      >旧记录 · 仅模型 <b>${esc(model)}</b></span>`;
  }
  if (!model) return `<span class="muted small">来源未知（旧记录）</span>`;
  return `${esc(prof || "—")} · <b>${esc(model)}</b>`
    + (think ? ` · 思考 ${esc(think)}` : "")
    + (us.failed ? ` · <span class="badge" class="badge bad"
        >调用失败：${esc(us.error_kind || "未知")}</span>` : "");
}

function render(ans) {
  const out = $("#a-out");
  const st = ans.stats || {};
  // v1.15.0（R13-3）：把"谁答的"摆到最显眼处——来源 · 模型 · 思考等级。
  const us = ans.usage || {};
  const who = routeLine(ans, null);
  // v1.17.0（R16-②）：把"检索增强"的结果显式写出来（改写几条查询、有没有重排），
  // 用户不用再猜那两个开关到底有没有用。
  const nq = (ans.queries || []).length;
  const rerankMs = ans.timings_ms?.rerank || 0;
  const aug = nq ? ` · 检索增强：改写 <b>${nq}</b> 条查询${rerankMs ? " · 重排 ✓" : " · 重排 —"}` : "";
  const head = `<div class="muted small" style="margin-bottom:8px">
    ${who} · 置信度 <b>${esc(ans.confidence || "低")}</b> · 论断 ${st.claims || 0}（强锚定 ${st.strong || 0} / 弱锚定 ${st.weak || 0}）
    · 证据 ${(ans.evidence || []).length} 条 · 用时 ${ans.timings_ms?.total || 0}ms${aug}
    ${ans.usage?.cached ? "· <span class='badge'>缓存命中</span>" : ""}
  </div>`;
  if (ans.refused) {
    out.innerHTML = head + `<div class="refuse"><b>知识库中没有足够依据。</b><br>${esc(ans.unanswered || "")}</div>`;
    return;
  }
  out.innerHTML = head + answerHtml(ans);
  bindCites(out);
}

/** 门禁用钩子（W9d/W9e，v1.12.0）：
 *  - W9d：每条历史都有删除键；点它会弹二次确认（把 confirm 打桩成 false，**不真删**）；
 *  - W9e：历史会话回看必须是**全信息**（引用可点、明细含耗时/token、证据可跳）。
 *  打桩必须还原，否则会影响同页面后续的其它交互。 */
window.__askProbe = async () => {
  const out = { threads: 0, delBtns: 0, confirmCalls: 0, deleted: false };
  const rows = [...document.querySelectorAll("#a-threads .thread")];
  out.threads = rows.length;
  out.delBtns = rows.filter((r) => r.querySelector("[data-del]")).length;
  if (rows.length) {
    const orig = window.confirm;
    window.confirm = () => { out.confirmCalls += 1; return false; };   // 拒绝删除
    try {
      const before = rows.length;
      rows[0].querySelector("[data-del]").click();
      await new Promise((r) => setTimeout(r, 400));
      out.deleted = document.querySelectorAll("#a-threads .thread").length < before;
    } finally { window.confirm = orig; }
    // 回看：优先打开"有论断/引用"的会话（门禁与截图都需要看到真内容，不能停在空壳上）
    const pick = [];
    for (const r of rows.slice(0, 6)) pick.push(r);
    for (const r of pick) {
      r.click();
      let ok = false;
      for (let i = 0; i < 40; i++) {
        await new Promise((res) => setTimeout(res, 100));
        const a = document.querySelector("#a-out .ask-msg.assistant");
        if (a) { ok = true; break; }
      }
      if (!ok) continue;
      if (document.querySelector("#a-out .claim")) break;      // 有论断就停
    }
  }
  const asst = [...document.querySelectorAll("#a-out .ask-msg.assistant")];
  out.msgs = document.querySelectorAll("#a-out .ask-msg").length;
  out.assistant = asst.length;
  out.withClaims = asst.filter((m) => m.querySelector(".claim")).length;
  out.withCiteLinks = asst.filter((m) => m.querySelector(".claim .cit[data-doc]")).length;
  out.withDetail = asst.filter((m) => m.querySelector("details.ans-det")).length;
  out.withTimings = asst.filter((m) => /耗时/.test(m.textContent || "")).length;
  out.withTokens = asst.filter((m) => /Token/.test(m.textContent || "")).length;
  out.withEvidence = asst.filter((m) => m.querySelector("details.ans-det .ev")).length;
  out.claims = document.querySelectorAll("#a-out .claim").length;
  out.cites = document.querySelectorAll("#a-out .claim .cit[data-doc]").length;
  out.summaryHasCite = /引用 \d+ 处/.test(String((document.querySelector("#a-out details.ans-det summary") || {}).textContent || ""));
  out.citeDetails = document.querySelectorAll("#a-out details.cite-det").length;
  return out;
};

document.querySelectorAll("#ask-examples [data-ex], #a-empty [data-ex]").forEach((b) => {
  b.onclick = () => { $("#a-q").value = b.dataset.ex; askNow(); };
});

$("#a-go").onclick = askNow;
$("#a-q").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); askNow(); }
});


/** V26（v1.15.0，R13-3）门禁探针：路由条可见 → 就地切换 → **写回全局 ask 路由** → 还原。
 *  为什么要真切一次：只读 DOM 只能证明"下拉框有值"，证明不了"改了真的生效"
 *  （历史缺陷 E35 就是控件在、没人绑定）。切换用"思考等级"（不影响下一次提问的成本口径以外的语义），
 *  量完立即 PUT 回原值。
 */
/** v1.17.0（R16-②）门禁探针：用一条假答案走真实 render()，只读答案头（量完还原）。 */
window.__askRenderProbe = () => {
  const holder = document.getElementById("a-out");
  const keep = holder ? holder.innerHTML : "";
  const demo = { refused: false, confidence: "中", usage: { profile: "p", model: "m", thinking: "off" },
                 stats: { claims: 1, strong: 1, weak: 0 }, evidence: [], claims: [],
                 queries: ["q1", "q2", "q3", "q4"], timings_ms: { total: 9, rerank: 5 }, answer: "x" };
  try {
    render(demo);
    const head = holder && holder.querySelector(".small");
    return { head: (head && head.textContent || "").replace(/\s+/g, " ").trim().slice(0, 200) };
  } finally {
    if (holder && keep) holder.innerHTML = keep;
  }
};

window.__askRouteProbe = async () => {
  const out = { bar: {}, cur: null, switch: {}, header: null };
  const profSel = document.getElementById("a-route-prof");
  const modelSel = document.getElementById("a-route-model");
  const thinkSel = document.getElementById("a-route-think");
  const bar = document.getElementById("a-routebar");
  const state = document.getElementById("a-route-state");
  out.bar = { present: !!bar, visible: !!(bar && bar.offsetParent !== null),
              profs: profSel ? profSel.options.length : 0,
              models: modelSel ? modelSel.options.length : 0,
              thinks: thinkSel ? thinkSel.options.length : 0,
              stateText: (state && state.textContent) || "" };
  // v1.18.0（R17-②）：量「提问」按钮是否真在 来源/模型/思考 同一行最右（V38 门禁据此判定）。
  // 旧版按钮独占一行（独立 .ask-actions），用户反馈浪费版面。
  try {
    const go = document.getElementById("a-go");
    const th = document.getElementById("a-route-think");
    if (bar && go) {
      const br = bar.getBoundingClientRect();
      const gr = go.getBoundingClientRect();
      const tr = th ? th.getBoundingClientRect() : null;
      out.bar.go = {
        inBar: go.parentElement === bar,
        rightGap: Math.round(br.right - gr.right),       // 与条右端距离（应 ≈0）
        sameRowAsThink: tr ? (gr.top < br.bottom - 2 && tr.top < br.bottom - 2) : false,
        dyCenter: tr ? Math.round(Math.abs((gr.top + gr.height / 2) - (tr.top + tr.height / 2))) : -1,
        overflowX: Math.round(gr.right - window.innerWidth),   // ≤0 才算没溢出
        rows: Math.round(br.height), w: Math.round(gr.width), h: Math.round(gr.height),
      };
    }
  } catch (e) { out.bar.goError = String(e.message || e); }
  const getRoute = async () => {
    const j = await fetch("/api/v1/providers").then((r) => r.json());
    return (j.routes || {}).ask || null;
  };
  try { out.cur = await getRoute(); } catch (e) { out.switch.error = String(e.message || e); }
  const put = async (r) => {
    await fetch("/api/v1/settings", { method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ routes: { ask: { profile: r.profile, model: r.model,
                                              thinking: r.thinking } } }) }).then((x) => x.json());
  };
  if (out.cur && thinkSel) {
    const orig = out.cur.thinking || "off";
    const alt = orig === "off" ? "low" : "off";        // off/low 都是合法档位（THINKING_MAP）
    try {
      thinkSel.value = alt;
      thinkSel.dispatchEvent(new Event("change"));
      await new Promise((r) => setTimeout(r, 900));
      const after = await getRoute();
      out.switch = { from: orig, to: alt, got: after && after.thinking,
                     written: !!(after && after.thinking === alt) };
      thinkSel.value = orig;
      thinkSel.dispatchEvent(new Event("change"));
      await new Promise((r) => setTimeout(r, 900));
      const back = await getRoute();
      out.switch.restored = !!(back && back.thinking === orig);
      if (state) state.textContent = `当前：${orig ? (out.cur.profile || "—") : "—"} · ` +
        `${out.cur.model || "—"} · 思考 ${orig}`;
    } catch (e) { out.switch.error = String(e.message || e); }
  }
  // 答案头必须写明"来源 · 模型 · 思考等级"：用一条假答案走真实 render()，量完还原
  const holder = document.getElementById("a-out");
  const keep = holder ? holder.innerHTML : "";
  try {
    const demo = { refused: false, confidence: "中", usage: { profile: "p0", model: "m0", thinking: "off" },
                   stats: { claims: 1, strong: 1, weak: 0 }, evidence: [], timings_ms: { total: 1 },
                   claims: [], answer: "x" };
    render(demo);
    const head = holder && holder.querySelector(".small");
    out.header = (head && head.textContent || "").replace(/\s+/g, " ").trim().slice(0, 120);
    out.headerHasModel = !!(out.header && out.header.includes("m0") && out.header.includes("思考"));
  } catch (e) {
    out.header = "ERR " + String(e.message || e);
  } finally {
    if (holder && keep && holder.innerHTML !== keep) holder.innerHTML = keep;   // 量完必须还原
  }
  return out;
};

/** V26b 门禁探针：任务条纯函数的三种情形（当前视图任务 / 别的视图任务 / 已完成）。 */
window.__askTaskProbe = async () => {
  const f = window.__taskState;
  if (typeof f !== "function") return { error: "缺 __taskState" };
  // v1.35.0（P1）：`progress_unit` 由后端给；探针必须带上它，否则测的还是"前端自己猜单位"。
  const mk = (id, name, status, done, total, unit) => ({ job_id: id, name, status,
                                                   progress_done: done, progress_total: total,
                                                   progress_unit: unit });
  const a = f([mk("J1", "ask", "running")], "J1");            // 正在看的那个：不算后台任务
  const b = f([mk("J2", "recommend", "running"), mk("J1", "ask", "running")], "J1");
  const c = f([mk("J1", "ask", "done")], "");
  const d = f([], "");
  // v1.30.0（P4）：批量任务的进度文案必须是"批量翻译中 X/XX 篇"（用户原话），
  // 且**多任务并存**时不能把别的任务藏掉（只追加"另有 N 个任务"）。
  // v1.35.0（第 34 轮·P1）：批量翻译的单位是**页**（后端 `progress_unit`），不是篇。
  const e = f([mk("J3", "batch_translate", "running", 3, 9, "页")], "");
  const g = f([mk("J3", "batch_translate", "running", 3, 9, "页"), mk("J4", "outline:x", "running")], "");
  // v1.30.0（P5）：入库任务的 name 带篇数（`导入 12 篇`），必须映射成「批量入库中 X/XX 篇」
  const h = f([mk("J6", "导入 12 篇", "running", 4, 12)], "");
  return { selfExcluded: a.hidden === true && a.text === "",
           otherCounted: b.active.length === 1 && /1 个后台任务/.test(b.text),
           doneHidden: c.hidden === true && c.text === "",
           emptyHidden: d.hidden === true && d.text === "",
           batchText: e.text,
           batchOk: /批量翻译中\s*3\/9\s*页/.test(e.text) && !/篇/.test(e.text),
           batchMulti: g.text, batchMultiOk: /另有\s*1\s*个任务/.test(g.text),
           importText: h.text, importOk: /批量入库中\s*4\/12\s*篇/.test(h.text),
           ok: a.hidden === true && b.active.length === 1 && c.hidden === true && d.hidden === true
               && /批量翻译中\s*3\/9\s*页/.test(e.text) && !/篇/.test(e.text)
               && /另有\s*1\s*个任务/.test(g.text)
               && /批量入库中\s*4\/12\s*篇/.test(h.text) };
};

/** v1.16.1（R15-2）门禁探针：历史回看里每条 assistant 消息都必须带"谁答的"。 */
window.__historyProbe = async () => {
  // 历史是异步加载的：等 assistant 气泡出现（最多 5s），否则会误判"没有消息"
  for (let i = 0; i < 20 && !document.querySelector("#a-out .ask-msg.assistant"); i++) {
    await new Promise((r) => setTimeout(r, 250));
  }
  const msgs = [...document.querySelectorAll("#a-out .ask-msg.assistant")];
  const metas = msgs.map((m) => {
    const meta = m.querySelector(".meta");
    const txt = (meta && meta.textContent || "").replace(/\s+/g, " ").trim();
    return { text: txt.slice(0, 120), hasModel: /deepseek|nanhu|glm|kimi|021|旧记录/i.test(txt),
             hasThink: /思考\s*(off|low|high|max)/i.test(txt) };
  });
  return { assistants: metas.length,
           withModel: metas.filter((x) => x.hasModel).length,
           withThink: metas.filter((x) => x.hasThink).length,
           sample: metas.slice(0, 3) };
};
