// 设置：模型来源（可增删改 + 密钥 + 路由 + 预算）/ 缓存 / 用量 / 任务
import { api } from "./api.js";
import { esc, fmtBytes, toast, wrapTables } from "./util.js";

/** models 允许数组或逗号分隔字符串。 */
const HEALTH = { ok: "已连通", no_key: "未配置密钥", auth_error: "密钥无效",
  unreachable: "无法连接", http_error: "接口报错", disabled: "已停用" };
const healthLabel = (h) => HEALTH[h] || (h && h !== "未检测" ? h : "未检测");

const asList = (v) => Array.isArray(v) ? v
  : (v && typeof v === "object" ? Object.keys(v)               // 后端默认配置用 {模型名: {...}}
    : (typeof v === "string" ? v.split(/[,，]/).map((x) => x.trim()).filter(Boolean) : []));

const $ = (s) => document.querySelector(s);

/** 研究兴趣（v1.13.0，T12）：门类多选 + 关键词。与导入默认门类、推荐查询、综述切片联动。 */
async function renderInterest() {
  const box = document.getElementById("set-interest");
  if (!box) return;
  try {
    const [tree, cur] = await Promise.all([
      fetch("/api/v1/taxonomy").then((r) => r.json()),
      fetch("/api/v1/profile/interest").then((r) => r.json()),
    ]);
    const on = new Set(cur.disciplines || []);
    box.innerHTML = `<div class="muted small" style="margin-bottom:6px">
        勾选你主要关注的学科门类（影响：导入默认门类 / 每日推荐查询 / 综述切片范围）</div>
      <div id="int-discs" style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px">
        ${(tree.disciplines || []).map((d) => `<label class="chip" title="${(d.fields || []).map((f) => f.name).join(" / ")}">
          <input type="checkbox" value="${d.slug}" ${on.has(d.slug) ? "checked" : ""}> ${d.name}</label>`).join("")}
      </div>
      <div class="form-row"><label>兴趣关键词</label>
        <input id="int-kw" value="${(cur.keywords || []).join(", ")}"
               placeholder="逗号分隔，例如：光互连, KV cache, RDMA"></div>
      <button id="int-save" class="small">保存兴趣</button>
      <span id="int-status" class="muted small"></span>`;
    const save = document.getElementById("int-save");
    save.onclick = async () => {
      const discs = [...box.querySelectorAll("#int-discs input:checked")].map((x) => x.value);
      // 分隔符全支持：中英文逗号/分号/顿号（用户常用中文分号，旧实现会存成一整串）
      const kws = (document.getElementById("int-kw").value || "")
        .split(/[,，;；、/|]/).map((x) => x.trim()).filter(Boolean);
      const r = await fetch("/api/v1/profile/interest", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ disciplines: discs, keywords: kws }),
      }).then((x) => x.json());
      if (r && r.ok) {
        // v1.14.0：**用服务端回读值重绘**（勾选/关键词以库为准，避免"保存后勾选消失"）
        await renderInterest();
        const st2 = document.getElementById("int-status");
        if (st2) st2.textContent = `已保存（${(r.disciplines || []).length} 个门类 / ${(r.keywords || []).length} 个关键词）`;
      } else {
        document.getElementById("int-status").textContent = "保存失败";
      }
    };
  } catch (e) {
    // v1.42.0（第四十二轮 S5）：错误文案也是**可能含外部文本**的（后端 error/detail 会带用户输入），
    // 必须过 esc()——全仓 23 处 innerHTML 拼接里这是唯一没转义的一处。
    box.innerHTML = `<span class="muted small">兴趣设置不可用：${esc(e.message)}</span>`;
  }
}

const st = { data: null, selected: "", draft: {} };

const THINK = [["off", "不思考"], ["low", "低"], ["high", "高"]];
const TASK_LABEL = {
  translate: "翻译", ask: "问答", query_rewrite: "检索改写", rerank: "重排",
  verify_claim: "引用核验", survey_compile: "综述编译", notes_gen: "精读笔记",
  tldr: "TL;DR", recommend: "推荐", qa_judge: "质量评审", figure_ocr: "图内文字",
};

let _autocheck = false;

/** v1.22.0（R21-③）：**骨架先画、数据后填**。
 *
 * 用户原话："每次点击设置界面，都要载入好久才能加载出来完整页面"。
 * 旧实现 `await Promise.all([...四路])` —— 任一慢（用量/缓存的全表统计 3–10 s）就整页空白等着。
 * 现在：进入页面立刻画出完整骨架（<1 帧），四个面板各自独立填充，谁先回来谁先亮；
 * 面板已有内容时**不重画骨架**（避免来回切换时闪白）。
 */
function skeletonInto(sel, text, rows = 0) {
  const box = document.querySelector(sel);
  if (!box || box.dataset.filled === "1") return;
  // v1.22.0（R21-③ 复验修复）：骨架行原来**不带任何文字**，小屏幕/低对比下整块像空白。
  // 现在骨架列表上方固定给一行「<spinner> 文案…」，文字与骨架条同时出现。
  box.innerHTML = rows
    ? `<div class="skel-note"><span class="spinner"></span> ${esc(text)}</div>
       <div class="skel-list">${Array.from({ length: rows }, () =>
        '<div class="skel-row"><span class="skel-dot"></span><span class="skel-bar"></span></div>').join("")}</div>`
    : `<div class="empty muted"><span class="spinner"></span> ${esc(text)}</div>`;
}

function paintSkeleton() {
  skeletonInto("#set-provider-list", "载入模型来源…", 2);
  skeletonInto("#set-cache-list", "统计缓存（首次约 3–10 秒，之后即时）…");
  skeletonInto("#set-cost", "统计用量（首次约 3–10 秒，之后即时）…");
  skeletonInto("#set-jobs", "载入任务…");
  const routes = document.querySelector("#set-routes");
  if (routes && !routes.dataset.filled) routes.innerHTML = `<span class="muted small">载入路由…</span>`;
  const budget = document.querySelector("#set-budget");
  if (budget && !budget.dataset.filled) budget.innerHTML = `<span class="muted small">载入用量上限…</span>`;
}

export async function show() {
  paintSkeleton();                       // ① 先出骨架（同步，立刻可见）
  renderInterest();                      // ② 研究兴趣独立加载（不阻塞首屏）
  loadSettings()                         // ③ 四个面板并行，各自填充
    .then(maybeProbeProviders)
    .catch(() => {});
  loadCache();
  loadCost();
  loadJobs();
}

/** 连通性探测：只探测"有密钥但没测过/测早了"的来源，10 分钟内不重复打网络。 */
async function maybeProbeProviders() {
  const ps = (st.data?.providers || []).filter((x) => x.has_key && x.health !== "ok");
  if (!ps.length) return;
  const now = Date.now();
  const stale = ps.filter((p) => {
    const t = Date.parse(p.last_check || 0);
    return !_autocheck || !Number.isFinite(t) || (now - t) > 10 * 60 * 1000;
  });
  if (!stale.length) return;
  _autocheck = true;
  // 并发探测（旧实现串行 await，N 个来源 = N 次往返叠加）
  const res = await Promise.allSettled(stale.map((p) => api.providerCheckProfile(p.profile)));
  // v1.52.0（UI 审查 F-12）：只更新行内健康态；不 loadSettings 重绘，避免冲掉用户正在编辑/测试的表单。
  let changed = false;
  res.forEach((r, i) => {
    if (r.status !== "fulfilled" || !r.value) return;
    const row = (st.data.providers || []).find((x) => x.profile === stale[i].profile);
    if (row) {
      row.health = r.value.health || "未检测";
      row.last_check = r.value.at || "";
      changed = true;
    }
  });
  if (changed) renderProviders();
}

async function loadSettings() {
  try {
    st.data = await api.settings();
  } catch (e) {
    $("#set-provider-list").innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
    return;
  }
  if (!st.selected || !st.data.providers.some((p) => p.profile === st.selected)) {
    st.selected = (st.data.providers[0] || {}).profile || "";
  }
  renderProviders();
  renderForm();
  renderRoutes();
  renderBudget();
  autoProbeProviders();       // v1.26.0：把"未检测"变成"检测中 → 已连通/失败"
  // 标记已填充：此后进入设置页不再用骨架覆盖真实内容（只在空面板上画骨架）
  $("#set-provider-list").dataset.filled = "1";
  const _r = $("#set-routes"), _b = $("#set-budget");
  if (_r) _r.dataset.filled = "1";
  if (_b) _b.dataset.filled = "1";
  // v1.52.0：来源/Key/路由变化后刷新全局能力横幅
  try { if (window.__llmReload) window.__llmReload(); } catch (e) { /* ignore */ }
}

/** v1.26.0：来源连通性**自动补探测**（用户报"南湖显示灰点+未检测"）。
 *  旧行为：只有手动点「测试连接」才写状态 → 新来源永远"未检测"；且探测用启动快照。
 *  现在：页面加载后只探"没记录 / 超 6h / 上次失败"的来源，行内先显示"检测中…"，
 *  探测回来后局部刷新这一行（不整页重排，避免打断用户正在编辑的表单）。 */
async function autoProbeProviders() {
  const list = st.data && st.data.providers || [];
  if (!list.length) return;
  try { markProvidersChecking(); } catch (e) { /* 忽略 */ }
  try {
    const r = await api.providerCheckStale();
    if (r && r.skipped === "all_fresh") { return; }
    const got = (r && r.results) || [];
    if (got.length) {
      // 用探测结果就地更新 st.data（避免再拉一次 /settings 造成闪烁）
      for (const one of got) {
        const row = list.find((p) => p.profile === one.profile);
        if (row) { row.health = one.health; row.last_check = one.at; }
      }
      renderProviders();
    }
  } catch (e) { /* 探测失败不打断设置页 */ }
}

function markProvidersChecking() {
  const box = $("#set-provider-list");
  if (!box) return;
  const list = (st.data && st.data.providers) || [];
  const stale = list.filter((p) => p.has_key && !p.health);
  if (!stale.length) return;
  const names = new Set(stale.map((p) => p.profile));
  box.querySelectorAll(".prov").forEach((el) => {
    if (!names.has(el.dataset.p)) return;
    const badges = el.querySelectorAll(".badge");
    const last = badges[badges.length - 1];
    if (last && last.textContent.trim() === "未检测") {
      last.className = "badge";
      last.textContent = "检测中…";
    }
  });
}

function renderProviders() {
  const box = $("#set-provider-list");
  const rows = (st.data.providers || []).map((p) => {
    // v1.32.0：**探测失败也要有状态点**（旧实现 health!=ok 时给空 class →
    // 门禁/用户都看不出"到底探测了什么"，实测南湖 MaaS 密钥失效时就是这样）。
    const dot = !p.has_key ? "warn" : (p.health === "ok" ? "ok" : (p.health ? "warn" : ""));
    return `<div class="prov${p.profile === st.selected ? " on" : ""}" data-p="${esc(p.profile)}">
      <span class="dot ${dot}"></span>
      <div class="meta">
        <div class="name">${esc(p.label || p.profile)}${p.builtin ? ` <span class="badge" title="产品内置默认来源（可删除，删除后不会自动复活）">内置</span>` : ""}${p.enabled ? "" : ` <span class="muted small">（已停用）</span>`}</div>
        <div class="muted small">${esc(p.profile)} · ${asList(p.models).length} 个模型</div>
      </div>
      <span class="badge ${p.has_key ? "ok" : "warn"}" title="密钥来源：${esc(p.key_source)}">
        ${p.has_key ? "密钥：已配置" : "密钥：未配置"}</span>
      <span class="badge ${p.health === "ok" ? "ok" : "warn"}" title="连通性探测结果">
        连通性：${esc(healthLabel(p.health))}</span>
    </div>`;
  }).join("");
  box.innerHTML = rows || `<div class="empty">还没有模型来源，点右上「＋ 新增来源」。</div>`;
  box.querySelectorAll(".prov").forEach((el) => {
    el.onclick = () => { st.selected = el.dataset.p; renderProviders(); renderForm(); };
  });
}

function renderForm() {
  const box = $("#set-provider-form");
  const p = (st.data.providers || []).find((x) => x.profile === st.selected);
  if (!p) { box.innerHTML = `<div class="empty">选一个来源，或新建。</div>`; return; }
  box.innerHTML = `
    <div class="form-row"><label>标识（profile）</label>
      <input id="pf-profile" value="${esc(p.profile)}" ${p.profile === "deepseek-official" ? "readonly" : ""}></div>
    <div class="form-row"><label>显示名称</label><input id="pf-label" value="${esc(p.label || "")}"></div>
    <div class="form-row"><label>Base URL</label><input id="pf-base" value="${esc(p.base_url || "")}"
      placeholder="https://api.deepseek.com"></div>
    <div class="form-row"><label>模型（逗号分隔）</label><input id="pf-models" value="${esc(asList(p.models).join(", "))}"></div>
    <div class="form-row"><label>密钥</label>
      <input id="pf-key" type="password" placeholder="${p.has_key ? "已设置（留空不改）" : "粘贴 API Key"}" autocomplete="new-password">
    </div>
    <div class="form-row"><label>状态</label>
      <label class="muted small"><input type="checkbox" id="pf-enabled" ${p.enabled ? "checked" : ""}> 启用</label>
      ${p.has_key ? `<button id="pf-clear" class="ghost small" style="margin-left:10px">清除密钥</button>` : ""}
    </div>
    <div class="form-actions">
      <button class="ghost small" id="pf-test">测试连接</button>
      <span id="pf-test-out" class="muted small"></span>
      <span class="grow"></span>
      <button class="small danger" id="pf-del" data-provider-delete="${esc(p.profile)}"
        title="删除该来源（会同时删除它的密钥，不可恢复）">删除来源</button>
      <button class="small" id="pf-save">保存</button>
    </div>`;
  // v1.51.0（P4）：**设置页只能新增、不能删除来源** —— 用户加错一个来源就只能手改
  // `zjnote.json`。后端 DELETE 与 `api.providerDelete` 早就有，缺的只是入口。
  // 删除是破坏性操作：二次确认 → 在途禁用/loading → 成功清选中重拉 / 失败给后端原因。
  const _delBtn = $("#pf-del");
  if (_delBtn) _delBtn.onclick = () => deleteProviderFlow(p.profile, p.label || p.profile, _delBtn);
  $("#pf-test").onclick = async () => {
    const out = $("#pf-test-out");
    const out_ctx = {};
    out.innerHTML = `<span class="spinner"></span> 测试中…`;
    try {
      // v1.52.0：测试**当前表单**（未保存的 Base URL / 新 Key），不再用旧配置空跑。
      const _testBody = {};
      const _tb = ($("#pf-base") && $("#pf-base").value || "").trim();
      const _tk = ($("#pf-key") && $("#pf-key").value || "").trim();
      if (_tb) _testBody.base_url = _tb;
      if (_tk) _testBody.api_key = _tk;
      out_ctx.testBody = _testBody;
      // v1.52.0（UI 审查 F-13）：测试用当前表单里的 profile（未保存改名也生效），并与保存口径一致。
      const _prof = (($("#pf-profile") && $("#pf-profile").value || "").trim()) || p.profile;
      const r = await api.providerCheckProfile(_prof, _testBody);
      if (!r.ok) {
        out.innerHTML = `<span style="color:#c53030">✗ ${esc(r.error || r.health)}</span>`
          + (r.hint ? `<div class="muted small" style="margin-top:3px">${esc(r.hint)}</div>` : "");
        p.health = r.health || "error"; p.last_check = ""; renderProviders();
        return;
      }
      p.health = "ok"; p.last_check = r.fetched_at || p.last_check || ""; renderProviders();  // F-18
      const ms = r.models || [];
      // v1.14.0（P1-3）：把发现的模型**写回配置**，任务路由立刻可选。
      out.innerHTML = `✓ ${r.latency_ms} ms · 发现 <b>${r.count}</b> 个模型
        ${ms.length ? `<button class="small" id="pf-use-models" style="margin-left:8px">用这 ${ms.length} 个模型更新配置</button>` : ""}
        <div class="muted small" style="margin-top:4px">${esc(ms.slice(0, 40).join(", "))}${ms.length > 40 ? " …" : ""}</div>`;
      const useBtn = document.getElementById("pf-use-models");
      if (useBtn) useBtn.onclick = async () => {
        try {
          // v1.52.0（UI 审查 F-04）：更新模型时把刚测试过的 Base URL/Key 一起保存，
          // 否则 loadSettings 重绘会清掉用户刚填的表单、配置里仍为空。
          await api.providerSave(p.profile, { ...(out_ctx.testBody || {}), models: ms });
          toast(`已更新 ${ms.length} 个模型（任务路由即时生效）`);
          loadSettings();
        } catch (e) { toast("更新失败：" + e.message, false); }
      };
    } catch (e) {
      out.innerHTML = `<span style="color:#c53030">✗ ${esc(e.message)}</span>`
        + (e.hint ? `<div class="muted small" style="margin-top:3px">${esc(e.hint)}</div>` : "");
    }
  };
  if ($("#pf-clear")) $("#pf-clear").onclick = async () => {
    if (!window.confirm(`清除「${p.label || p.profile}」的 API Key？清除后该来源不可用，可重新粘贴。`)) return;
    await api.providerSave(p.profile, { clear_key: true });
    toast("已清除密钥");
    loadSettings();
  };
  const _enBox = $("#pf-enabled");
  if (_enBox) _enBox.addEventListener("change", () => { _enBox.dataset.dirty = "1"; });
  $("#pf-save").onclick = async () => {
    const profile = $("#pf-profile").value.trim() || p.profile;
    // 第四十三轮 D37 的第二道防线：不要凭"表单快照"改 enabled / base_url。
    // 事故现场：某次保存把 deepseek-official 的 enabled 写成 false、把 nanhuinfer 的 base_url
    // 写成 http://127.0.0.1:8788/maas/v1（正是本服务自己的端口）——之后页面一直显示"（已停用）"。
    // 原因：保存时读的是渲染那一刻的表单状态（可能已过期/被重绘），而服务端"给了就覆盖"。
    // 现在：①只有用户真的动过复选框才发送 enabled；②base_url 为空不发送（保留原值）。
    const body = {
      label: $("#pf-label").value.trim(),
      models: $("#pf-models").value.split(",").map((x) => x.trim()).filter(Boolean),
    };
    const _eb = $("#pf-enabled");
    if (_eb && _eb.dataset.dirty === "1") body.enabled = !!_eb.checked;
    const _base = $("#pf-base").value.trim();
    if (_base) body.base_url = _base;
    const key = $("#pf-key").value.trim();
    if (key) body.api_key = key;
    try {
      await api.providerSave(profile, body);
      toast("已保存（立即生效，无需重启）");
      st.selected = profile;
      loadSettings();
    } catch (e) { toast("保存失败：" + e.message + (e.hint ? "（" + e.hint + "）" : ""), false); }
  };
}

// >>> PF_DELETE_BLOCK（v1.51.0 P4：测试按这两行边界抽取**真实函数体**跑 node harness，别删）
/** 删除来源（v1.51.0 · P4）：二次确认 → 在途禁用/loading → 成功刷新 / 失败显示后端原因。
 *
 * 为什么单独成函数（而不是像「清除密钥」那样内联在 renderForm 里）：
 *   ① 删除是**破坏性且不可恢复**的操作，成败两条路径都要能被单测直接验证（node harness
 *      抽本块跑，不依赖浏览器/服务），内联在 renderForm 的模板回调里就没法抽；
 *   ② 失败必须把按钮**复位**（否则用户再也点不了第二次），逻辑集中才不容易漏。
 *
 * 语义分工：**"能不能删"由后端判定**（404 / 409 demo_builtin_provider / provider_in_use /
 * last_provider / builtin_provider），前端只负责把后端原因原样讲清楚：
 *   · 409 `provider_in_use` 带 `routes`（任务名列表）→ 追加到提示里，用户知道去改哪几个路由；
 *   · 其它 409（demo 内置 / 最后一个来源）→ 直接显示后端 `error` + `hint`。
 * 取消（点"取消"/按 Escape，`window.confirm` 都返回 false）→ **不发任何请求**。
 */
async function deleteProviderFlow(profile, label, btn) {
  if (btn && btn.disabled) return;          // 双击/重复调用：在途时直接忽略（不发第二个请求）
  const okDel = window.confirm(
    `确实要删除来源「${label}」（${profile}）吗？\n\n`
    + "· 该来源的 API 密钥会一并删除，不可恢复（需要时只能重新粘贴）；\n"
    + "· 若仍有任务路由指向它，或它是最后一个可用来源，服务端会拒绝删除并说明原因；"
    + "内置来源删除后会记住不再自动恢复。");
  if (!okDel) return;                       // 取消/Escape：不产生任何请求
  const oldText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "删除中…";
    btn.setAttribute("aria-busy", "true");
  }
  try {
    await api.providerDelete(profile);
    toast(`已删除来源「${label}」`);
    st.selected = "";                       // 清空选中，交给 loadSettings 重新选第一个
    await loadSettings();
  } catch (e) {
    const d = (e && e.data) || {};
    let msg = d.error || (e && e.message) || "未知错误";
    const rs = Array.isArray(d.routes) ? d.routes : [];
    if (rs.length) {
      const names = rs.slice(0, 8).join("、");
      msg += `（被引用的任务：${names}${rs.length > 8 ? " 等" : ""}）`;
    }
    if (d.hint) msg += `。${d.hint}`;
    toast("删除失败：" + msg, false);
    if (btn) {
      btn.disabled = false;
      btn.textContent = oldText || "删除来源";
      btn.removeAttribute("aria-busy");
    }
  }
}
// <<< PF_DELETE_BLOCK

/** v1.49.1：**max_tokens 可编辑**（用户诉求"设置页看不到也改不了 token 预算"）。
 *
 * 现场：综述编译一次输出 7543 tokens、上限 8000 → 截断 → 兜底。
 * 用户能看见的只有 profile/model/thinking，预算根本不可达（只能手改 zjnote.json）。
 * 现在每行多一列 `<input type=number>`：
 *   · 读 `st.data.routes[task].max_tokens`（后端 GET /settings 原样返回路由里所有键）；
 *   · 留空 = 用该任务的**内置默认值**（不发这个字段，后端字段级合并保留原值）；
 *   · 改动即标脏（与 profile/model/thinking 同一套 dirty/还原逻辑）；
 *   · 保存走既有的 `api.settingsSave({routes})`（后端 `_merge_section` 逐层合并），**不新增 API**。
 * 窄屏：数字列宽固定（`width:96px`），并用 title / aria-label 给出任务名与含义，不靠列宽表达。
 */
const TOK_MIN = 256;
const TOK_MAX = 200000;

/** v1.49.1：`max_tokens` 数字列的**局部样式**。
 *
 * 为什么写在这里而不是 `web/css/app.css`：本轮是 v1.49.x 可用性修复，`.css` 属于
 * 另一个代理的写域（避免并发改同一文件的冲突）。样式只作用于本文件渲染出的
 * `.tok-in` 元素，作用域收敛、可随时迁回 app.css。
 * 窄屏不溢出：列宽固定 104px（桌面）/ 84px（<520px），表格外层已有 `.tbl` 的横向滚动。
 */
function ensureTokStyle() {
  if (document.getElementById("set-tok-style")) return;
  try {
    const el = document.createElement("style");
    el.id = "set-tok-style";
    el.textContent = `
#set-routes{overflow-x:auto}
#set-routes .tok-cell{width:84px}
#set-routes input.tok-in{width:76px;padding:2px 4px;font-size:12.5px;text-align:right;
  font-variant-numeric:tabular-nums;box-sizing:border-box}
#set-routes input.tok-in:focus{outline:2px solid var(--accent,#3b82f6);outline-offset:0}
@media (max-width:520px){#set-routes .tok-cell{width:72px}#set-routes input.tok-in{width:64px;font-size:11.5px}}
`;
    document.head.appendChild(el);
  } catch (e) { /* 样式注入失败不影响功能 */ }
}

function tokInput(task, r) {
  ensureTokStyle();
  const v = r && r.max_tokens !== undefined && r.max_tokens !== null ? Number(r.max_tokens) : "";
  const label = TASK_LABEL[task] || task;
  return `<input class="tok-in" type="number" inputmode="numeric" step="256"
      min="${TOK_MIN}" max="${TOK_MAX}"
      data-task="${esc(task)}" data-k="max_tokens"
      value="${v === "" ? "" : esc(v)}" placeholder="默认"
      title="${esc(label)} 单次输出 token 上限（留空 = 内置默认；被截断时提示 finish=length）"
      aria-label="${esc(label)} 最大输出 token 数">`;
}

// v1.17.0（R16-③）：订阅路由变化——问答页改了路由，设置页要跟着刷新（不覆盖、不重写）
let _routeSub = false;
function ensureRouteSub() {
  if (_routeSub) return;
  _routeSub = true;
  import("./route.js").then((m) => m.subscribeRoute(() => {
    if (typeof loadSettings === "function") { try { loadSettings(); } catch (e) {} }
  })).catch(() => {});
}

function renderRoutes() {
  ensureRouteSub();
  const routes = st.data.routes || {};
  const provs = st.data.providers || [];
  const rows = Object.entries(routes).map(([task, r]) => {
    // v1.16.0（R14-P3）：模型**跟着来源走**（决策 D1）。旧实现是"全来源并集"，
    // 能选出 deepseek 来源 + 南湖模型这种必然 400 的组合（用户实测踩过）。
    const prov0 = provs.find((p) => p.profile === r.profile);
    const models = asList(prov0 && prov0.models);
    const extra = r.model && models.length && !models.includes(r.model) ? [r.model] : [];
    return `<tr>
      <td>${esc(TASK_LABEL[task] || task)}<br><span class="muted small">${esc(task)}</span></td>
      <td><select data-task="${esc(task)}" data-k="profile">
        ${provs.map((p) => `<option value="${esc(p.profile)}" ${p.profile === r.profile ? "selected" : ""}>${esc(p.profile)}</option>`).join("")}
      </select></td>
      <td><select data-task="${esc(task)}" data-k="model">
        ${models.map((m) => `<option value="${esc(m)}" ${m === r.model ? "selected" : ""}>${esc(m)}</option>`).join("")}
        ${extra.map((m) => `<option value="${esc(m)}" selected>${esc(m)}（来源清单里没有）</option>`).join("")}
      </select></td>
      <td><select data-task="${esc(task)}" data-k="thinking">
        ${THINK.map(([v, l]) => `<option value="${v}" ${v === (r.thinking || "off") ? "selected" : ""}>${l}</option>`).join("")}
        ${THINK.some(([v]) => v === (r.thinking || "off")) ? "" :
          // 第四十五轮 E3：库里若还残留旧档位（如 medium），**显式显示它**，
          // 而不是让 <select> 静默回落到第一项（用户看到的就是"设了中、这里显示不思考"）。
          `<option value="${esc(r.thinking)}" selected disabled>${esc(r.thinking)}（旧值，保存后归一为高）</option>`}
      </select></td>
      <td class="tok-cell">${tokInput(task, r)}</td>
    </tr>`;
  }).join("");
  // v1.24.0（R23-C）：**保存按钮显著化 + 脏标记**（用户原话"这个按钮非常不起眼，容易忽略过去不点"）。
  // 结构：吸顶操作条（滚动到表格任意位置都看得见） + 主色按钮 + 「● 有未保存改动」徽标。
  $("#set-routes").innerHTML = `<table class="tbl"><tr><th>任务</th><th>来源</th><th>模型</th><th>思考</th><th title="单次输出 token 上限 max_tokens（留空 = 内置默认）">token</th></tr>${rows}</table>
    <div class="muted small" style="margin:4px 0 0">max_tokens 是<b>单次输出上限</b>，留空＝用内置默认（本轮默认已整体抬高）；
      写太小会截断（<code>finish_reason=length</code>），结构化任务（综述编译/精读笔记）建议 ≥4000。</div>
    <div class="routes-act" id="set-routes-act">
      <span class="routes-dirty" id="set-routes-dirty" hidden>● 有未保存改动</span>
      <span class="grow"></span>
      <button class="small ghost" id="set-routes-reset" hidden>还原</button>
      <button class="primary small" id="set-routes-save">✓ 保存路由</button>
    </div>`;
  // v1.49.1：快照/收集都要覆盖 `select`（profile/model/thinking）**和**数字框（max_tokens）。
  const _collect = () => {
    const out = {};
    document.querySelectorAll("#set-routes [data-task][data-k]").forEach((el) => {
      const t = el.dataset.task;
      out[t] = out[t] || {};
      if (el.dataset.k === "max_tokens") {
        // 留空 = 不发（后端逐层合并保留原值 ⇒ 等同内置默认），所以快照里保留空串。
        const v = String(el.value || "").trim();
        out[t].max_tokens = v === "" ? "" : String(Math.round(Number(v)));
      } else {
        out[t][el.dataset.k] = el.value;
      }
    });
    return out;
  };
  const _routesSnapshot = () => JSON.stringify(_collect());
  const _baseline = _routesSnapshot();
  const _markDirty = () => {
    const dirty = _routesSnapshot() !== _baseline;
    const badge = document.getElementById("set-routes-dirty");
    const reset = document.getElementById("set-routes-reset");
    const btn = document.getElementById("set-routes-save");
    if (badge) badge.hidden = !dirty;
    if (reset) reset.hidden = !dirty;
    if (btn) btn.classList.toggle("is-dirty", dirty);
    st.routesDirty = dirty;
  };
  st._markRoutesDirty = _markDirty;
  document.querySelectorAll('#set-routes select[data-k="profile"]').forEach((sel) => {
    sel.onchange = () => {
      const tr = sel.closest("tr");
      const modelSel = tr && tr.querySelector('select[data-k="model"]');
      if (!modelSel) return;
      const p = provs.find((x) => x.profile === sel.value);
      const ms = asList(p && p.models);
      modelSel.innerHTML = ms.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
      _markDirty();
    };
  });
  document.querySelectorAll('#set-routes select[data-k="model"], #set-routes select[data-k="thinking"]')
    .forEach((sel) => { sel.onchange = _markDirty; });
  // v1.49.1：数字框的三种输入事件都要标脏（`change` 只在失焦时触发，
  // 用户改完直接点保存时 `input` 才靠谱；`keyup` 兜住部分浏览器的键盘编辑）。
  document.querySelectorAll('#set-routes input[data-k="max_tokens"]').forEach((inp) => {
    inp.oninput = () => { inp.dataset.dirty = "1"; _markDirty(); };
    inp.onchange = () => { inp.dataset.dirty = "1"; _markDirty(); };
    inp.onkeyup = _markDirty;
    inp.onblur = () => {
      // 失焦时把明显不合法的值夹回区间（不静默改用户输入，只夹边界并提示）
      const n = Number(inp.value);
      if (inp.value !== "" && (!Number.isFinite(n) || n < TOK_MIN)) { inp.value = String(TOK_MIN); _markDirty(); }
      else if (n > TOK_MAX) { inp.value = String(TOK_MAX); _markDirty(); }
    };
  });
  const reset = document.getElementById("set-routes-reset");
  if (reset) reset.onclick = () => { loadSettings(); };
  _markDirty();
  $("#set-routes-save").onclick = async () => {
    const _btn = document.getElementById("set-routes-save");
    const _oldTxt = _btn ? _btn.textContent : "";
    if (_btn) { _btn.disabled = true; _btn.textContent = "保存中…"; }
    const nextAll = _collect();
    const next = {};
    Object.entries(nextAll).forEach(([t, r]) => { next[t] = { ...r }; });
    try {
      // v1.17.0（R16-③）：**ask 走字段级合并**（只写改动字段 + 广播），其它任务保持整体写入。
      // 另外：模型不属于所选来源时**直接拒绝**（旧实现只给警告，运行期 400 静默失败）。
      const provs = st.data.providers || [];
      const bad = Object.entries(next).filter(([, r]) => {
        const p = provs.find((x) => x.profile === r.profile);
        const ms = (p && asList(p.models)) || [];
        return r.model && ms.length && !ms.includes(r.model);
      }).map(([t]) => TASK_LABEL[t] || t);
      if (bad.length) throw new Error(`${bad.slice(0, 3).join("、")} 的模型不属于所选来源，未保存`);
      // 只对有值 / 改过的 max_tokens 发字段（空串 = 保持原值，不发）
      const tokPatch = {};
      Object.entries(nextAll).forEach(([t, r]) => {
        if (r.max_tokens === "" || r.max_tokens === undefined) return;
        const n = Number(r.max_tokens);
        if (Number.isFinite(n) && n > 0) tokPatch[t] = n;
      });
      Object.entries(next).forEach(([, r]) => { delete r.max_tokens; });
      const ask = next.ask;
      if (ask) {
        const { saveAskFields } = await import("./route.js");
        // ⚠️ `saveAskFields` 的字段白名单只有 profile/model/thinking —— max_tokens 多传会被
        // 静默丢弃，所以 ask 的预算单独走同一个 PUT（后端 `_merge_section` 逐层合并），
        // 顺序无所谓（两次 PUT 都是字段级合并，不会互相覆盖）。
        await saveAskFields({ profile: ask.profile, model: ask.model, thinking: ask.thinking },
                            { providers: provs });
        if (tokPatch.ask) await api.settingsSave({ routes: { ask: { max_tokens: tokPatch.ask } } });
        delete next.ask;
        delete tokPatch.ask;
      }
      for (const [t, r] of Object.entries(next)) {
        if (tokPatch[t]) r.max_tokens = tokPatch[t];
      }
      if (Object.keys(next).length) await api.settingsSave({ routes: next });
      // v1.24.0（R23-A）：**文案必须与行为一致**——长任务在启动时读一次当前配置，
      // 已在跑的任务仍用旧配置（旧文案写"立即生效"，与实测不符）。
      toast("路由已保存 · 新任务立即生效（正在跑的任务用旧配置）");
      st.routesDirty = false;
      loadSettings();
    } catch (e) { toast("保存失败：" + e.message, false); }
    finally { if (_btn) { _btn.disabled = false; _btn.textContent = _oldTxt; } }
  };
}

function renderBudget() {
  const b = st.data.budget || {};
  // v1.19.0（R18-⑥）：**翻译范围**开关（不翻参考文献 / 附录）——用户第 3 条要求"可选"。
  // 读当前 translate 配置回填；改一个立刻 PUT（字段级合并，不动其它 translate 项）。
  try {
    // ⚠️ v1.33.0 修（第 32 轮·D）：这里原来写的是 `cfg.translate` —— **`cfg` 这个变量根本不存在**
    // （整个文件里只出现这一次），`ReferenceError` 被外层 `catch { /* 忽略 */ }` 吞掉，
    // 于是「翻译范围」两个勾选框 + 本轮新增的「术语表增强翻译」全都成了**空壳**：
    // 不显示当前状态、点了也不保存（截图实测 `#set-scope-state` 与 `#set-docterms-state` 都是空字符串）。
    // 设置数据的唯一来源是 `st.data`（`loadSettings()` 里赋的 `/api/v1/settings`）。
    const tr = ((st.data && st.data.translate) || {});
    const cbRefs = document.getElementById("set-skip-refs");
    const cbApp = document.getElementById("set-skip-appendix");
    const stEl = document.getElementById("set-scope-state");
    if (cbRefs) cbRefs.checked = !!tr.skip_refs;
    if (cbApp) cbApp.checked = !!tr.skip_appendix;
    if (stEl) {
      stEl.textContent = (tr.skip_refs || tr.skip_appendix)
        ? `当前：${tr.skip_refs ? "跳过参考文献" : ""}${tr.skip_refs && tr.skip_appendix ? " · " : ""}${tr.skip_appendix ? "跳过附录" : ""}（下一批翻译生效）`
        : "当前：全篇翻译（含参考文献与附录）";
    }
    const put = async (patch) => {
      try {
        await api.settingsSave({ translate: patch });
        toast("翻译范围已更新（下一批翻译生效）");
        if (stEl) stEl.textContent = "已保存 · 下一批翻译生效";
      } catch (e) { toast("保存失败：" + e.message, false); }
    };
    if (cbRefs && !cbRefs._bound) {
      cbRefs._bound = true;
      cbRefs.onchange = () => put({ skip_refs: cbRefs.checked });
    }
    if (cbApp && !cbApp._bound) {
      cbApp._bound = true;
      cbApp.onchange = () => put({ skip_appendix: cbApp.checked });
    }
    // v1.33.0（第 32 轮·D）：**术语表增强翻译**（默认开；每篇一次建模，图内文字也吃同一张表）
    const cbDT = document.getElementById("set-doc-terms");
    const selDT = document.getElementById("set-doc-terms-think");
    const stDT = document.getElementById("set-docterms-state");
    const _dtOn = (tr.doc_terms === undefined) ? true : !!tr.doc_terms;
    if (cbDT) cbDT.checked = _dtOn;
    if (selDT) selDT.value = String(tr.doc_terms_thinking || "");
    if (stDT) {
      stDT.textContent = _dtOn
        ? `当前：开启（建模思考档 ${tr.doc_terms_thinking || "默认"}）· 每篇首次翻译时建模一次`
        : "当前：关闭（翻译与 v1.32.0 完全一致）";
    }
    const putDT = async (patch) => {
      try {
        await api.settingsSave({ translate: patch });
        toast("术语表设置已保存（下一篇翻译生效）");
        if (stDT) stDT.textContent = "已保存 · 下一篇翻译生效";
      } catch (e) { toast("保存失败：" + e.message, false); }
    };
    if (cbDT && !cbDT._bound) {
      cbDT._bound = true;
      cbDT.onchange = () => putDT({ doc_terms: cbDT.checked });
    }
    if (selDT && !selDT._bound) {
      selDT._bound = true;
      selDT.onchange = () => putDT({ doc_terms_thinking: selDT.value || "" });
    }
  } catch (e) {
    // 静默吞异常让"空壳控件"活了很久（本轮实测：翻译范围/术语表两组控件都没接线）。
    // 现在至少留痕：状态行写出来、控制台报一句，门禁 V75/V78 也能看到。
    try {
      const el = document.getElementById("set-scope-state");
      if (el) el.textContent = "读取翻译设置失败：" + (e && e.message ? e.message : e);
    } catch (_) { /* ignore */ }
    console.error("renderBudget/translate 控件初始化失败", e);
  }

  // v1.24.0（R23-D）：预算改 **token** 口径（金额口径从产品面移除）。
  // 0 = 不限制；内部免费来源（限流不限钱）也能用同一套上限。
  //
  // v1.49.1（可用性修复）：**默认上限抬高 + 可明确置 0**。
  // ① 默认值同步到 `DEFAULT_BUDGET`（300 万/日、6000 万/月）——本轮各任务 max_tokens 整体抬高后
  //    （综述编译 8000→16000），旧上限对"一天跑几次综述编译"的用户偏紧；
  // ② 每行加「不限制」勾选框：`0` 在前端是"假值"，`Number(v) || 0` 会把它当默认处理，
  //    用户**想解除限制时无从下手**（填 0 看起来像没生效）。勾选框把"0=不限制"变成显式动作；
  // ③ 保存路径复用既有 `api.settingsSave({budget})`（PUT /settings，逐层合并），不新增 API。
  ensureBudgetStyle();
  const _cap = (v, dflt) => (v === undefined || v === null || v === "" ? dflt : Number(v));
  const dayCap = _cap(b.daily_tokens, 3000000);
  const monthCap = _cap(b.monthly_tokens, 60000000);
  const _fmt = (v) => (v ? Number(v).toLocaleString() : "0");
  $("#set-budget").innerHTML = `
    <div class="form-row"><label>每日上限（token）</label>
      <input id="bd-day" type="number" step="100000" min="0" class="bd-in"
             value="${Number(dayCap)}" placeholder="0 = 不限制" ${dayCap ? "" : "disabled"}>
      <label class="muted small bd-unlim"><input type="checkbox" id="bd-day-unlim"
        ${dayCap ? "" : "checked"}> 0 = 不限制</label></div>
    <div class="form-row"><label>每月上限（token）</label>
      <input id="bd-month" type="number" step="1000000" min="0" class="bd-in"
             value="${Number(monthCap)}" placeholder="0 = 不限制" ${monthCap ? "" : "disabled"}>
      <label class="muted small bd-unlim"><input type="checkbox" id="bd-month-unlim"
        ${monthCap ? "" : "checked"}> 0 = 不限制</label></div>
    <div class="form-row"><label>超限策略</label>
      <select id="bd-exceed">
        <option value="degrade" ${b.on_exceed === "degrade" ? "selected" : ""}>降级（跳过非必要调用）</option>
        <option value="refuse" ${b.on_exceed === "refuse" ? "selected" : ""}>拒绝（直接报错）</option>
      </select></div>
    <div class="muted small" style="margin:6px 0">今日已用 <b>${(b.used_today || 0).toLocaleString()}</b> /
      ${dayCap ? Number(dayCap).toLocaleString() : "不限制"} token ·
      本月 <b>${(b.used_month || 0).toLocaleString()}</b> /
      ${monthCap ? Number(monthCap).toLocaleString() : "不限制"} token
      ${b.migrated_from ? `（上限由旧的美元配置自动折算，来自 ${esc(b.migrated_from)}）` : ""}</div>
    <button class="small" id="bd-save">保存用量上限</button>`;
  // 勾选「不限制」→ 输入框置 0 并禁用（避免"打了勾又填数字"的歧义）
  [["#bd-day", "#bd-day-unlim"], ["#bd-month", "#bd-month-unlim"]].forEach(([sel, chk]) => {
    const inp = $(sel), box = $(chk);
    if (!inp || !box) return;
    box.onchange = () => {
      inp.disabled = !!box.checked;
      if (box.checked) inp.value = "0";
      else if (!Number(inp.value)) inp.value = String(sel === "#bd-day" ? 3000000 : 60000000);
    };
  });
  $("#bd-save").onclick = async () => {
    const day = $("#bd-day-unlim")?.checked ? 0 : (Number($("#bd-day").value) || 0);
    const mon = $("#bd-month-unlim")?.checked ? 0 : (Number($("#bd-month").value) || 0);
    try {
      await api.settingsSave({ budget: {
        daily_tokens: day,
        monthly_tokens: mon,
        on_exceed: $("#bd-exceed").value,
      } });
      toast(day || mon ? "用量上限已保存（token 口径）" : "已设为不限制（0 = 不限）");
      loadSettings();
    } catch (e) { toast("保存失败：" + e.message + (e.hint ? "（" + e.hint + "）" : ""), false); }
  };
}

/** v1.49.1：预算面板的局部样式（理由同 `ensureTokStyle`：app.css 不在本代理写域）。 */
function ensureBudgetStyle() {
  if (document.getElementById("set-budget-style")) return;
  try {
    const el = document.createElement("style");
    el.id = "set-budget-style";
    el.textContent = `
#set-budget input.bd-in{width:150px;box-sizing:border-box}
#set-budget .bd-unlim{display:inline-flex;align-items:center;gap:4px;margin-left:8px;white-space:nowrap}
@media (max-width:520px){#set-budget input.bd-in{width:120px}}
`;
    document.head.appendChild(el);
  } catch (e) { /* 样式注入失败不影响功能 */ }
}

// ---------------------------------------------------------------- 新增来源
$("#set-add-provider").onclick = () => {
  const name = prompt("新来源标识（英文，如 siliconflow）：", "");
  if (!name) return;
  const nm = name.trim();
  // v1.52.0（UI 审查 F-05）：重名新增会覆盖已有来源的 label/base/models；先拦住，让用户选中编辑。
  if ((st.data.providers || []).some((p) => p.profile === nm)) {
    toast(`来源「${nm}」已存在，请在左侧选中它编辑，不会覆盖已有配置`, false);
    st.selected = nm; renderProviders(); renderForm();
    return;
  }
  st.selected = nm;
  api.providerSave(st.selected, { label: st.selected, base_url: "", models: [], enabled: true })
    .then(() => { toast("已新建，请填写 Base URL 与密钥"); loadSettings(); })
    .catch((e) => toast("新建失败：" + e.message, false));
};

// ---------------------------------------------------------------- 缓存/用量/任务
async function loadCache() {
  try {
    const task = $("#set-cache-task").value;
    const d = await api.cache(task);
    const s = d.stats || {};
    $("#set-cache-stat").textContent =
      `${s.entries || 0} 条 · ${s.human_bytes || fmtBytes(s.bytes)} · 命中 ${s.hits || 0} 次 · `
      + `缓存内容 ${(s.tokens_total || 0).toLocaleString()} token`;
    const rows = (d.items || []).map((it) => `<tr>
      <td><code title="${esc(it.key)}">${esc(it.key.slice(0, 10))}…</code></td>
      <td>${esc(it.task)}</td><td>${esc(it.model || "")}</td>
      <td>${fmtBytes(it.bytes)}</td><td>${it.hits}</td>
      <td>${it.pinned ? "已固定" : ""}</td>
      <td>${esc((it.created_at || "").slice(5, 16))}</td>
      <td><button class="small danger" data-rm="${esc(it.key)}">删除</button></td>
    </tr>`).join("");
    $("#set-cache-list").dataset.filled = "1";
    $("#set-cache-list").innerHTML = rows
      ? `<table class="tbl cache-tbl"><tr><th>缓存键</th><th>任务</th><th>模型</th><th>体积</th><th>命中</th><th>固定</th><th>创建</th><th>操作</th></tr>${rows}</table>`
      : `<div class="empty">缓存为空（翻译/问答会自动填充；删除后下次重新计费）</div>`;
    wrapTables($("#set-cache-list"));
    $("#set-cache-list").querySelectorAll("[data-rm]").forEach((b) => {
      b.onclick = async () => { await api.cacheRm(b.dataset.rm); toast("已删除"); loadCache(); };
    });
  } catch (e) {
    $("#set-cache-list").innerHTML = `<div class="empty is-error">加载失败：${esc(e.message)}</div>`;
  }
}

/** v1.24.0（R23-D）：原「成本」面板改为「用量」——只报 token（唯一原始计量）。 */
async function loadCost() {
  try {
    const d = await api.usage();
    const r = d.report || {};
    const b = d.budget || {};
    const n = (v) => Number(v || 0).toLocaleString();
    const rows = (r.by_task || []).map((t) => `<tr>
      <td>${esc(t.task)}</td><td>${n(t.calls)}</td><td>${n(t.cached)}</td>
      <td>${n(t.tokens_in)}</td><td>${n(t.tokens_out)}</td>
      <td><b>${n(t.tokens_total ?? (t.tokens_in + t.tokens_out))}</b></td>
      <td>${t.avg_latency_ms}ms</td></tr>`).join("");
    $("#set-cost").dataset.filled = "1";
    $("#set-cost").innerHTML = `
      <div class="muted small">今日 <b>${n(b.used_today)}</b> / ${b.daily_cap ? n(b.daily_cap) : "不限制"} token ·
        本月 <b>${n(b.used_month)}</b> / ${b.monthly_cap ? n(b.monthly_cap) : "不限制"} token
        ${b.ok ? "" : `· <span style="color:var(--bad)">${esc(b.reason)}</span>`}
        <span class="muted">（近 ${r.days || 30} 天：${n(r.calls)} 次调用 · 命中缓存 ${n(r.cached)} 次 ·
        合计 ${n(r.tokens_total)} token）</span></div>
      <table class="tbl"><tr><th>任务</th><th>调用</th><th>命中缓存</th><th>in</th><th>out</th><th>合计 token</th><th>均延迟</th></tr>
      ${rows || '<tr><td colspan="7" class="muted">暂无调用</td></tr>'}</table>`;
  } catch (e) { $("#set-cost").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

async function loadJobs() {
  try {
    const d = await api.jobs();
    const rows = (d.jobs || []).slice(0, 12).map((j) => `<tr>
      <td>${esc(j.name)}</td><td>${esc(j.status)}</td>
      <td>${esc((j.created_at || "").slice(11))}</td>
      <td>${esc((j.error || "").slice(0, 80))}</td></tr>`).join("");
    $("#set-jobs").dataset.filled = "1";
    $("#set-jobs").innerHTML = `<table class="tbl">
      <tr><th>任务</th><th>状态</th><th>创建</th><th>错误</th></tr>
      ${rows || '<tr><td colspan="4" class="muted">暂无</td></tr>'}</table>`;
  } catch (e) { $("#set-jobs").innerHTML = ""; }
}

$("#set-cache-task").onchange = loadCache;
$("#set-cache-purge").onclick = async () => {
  const task = $("#set-cache-task").value;
  const payload = task ? { task } : { all: true };
  if (!confirm(task ? `清空任务 ${task} 的全部缓存？` : "清空全部缓存？（下一次翻译/问答将重新计费）")) return;
  const r = await api.cachePurge(payload);
  toast(`已清除 ${r.purged} 条`);
  loadCache();
};

// v1.24.0（R23-C）：有未保存路由改动时**拦一次**（关标签页 / 刷新 / 切到别的视图）。
// 只提醒、不阻止——用户真要走就走，但不会"改完忘了保存还以为生效了"。
window.addEventListener("beforeunload", (ev) => {
  if (st.routesDirty) {
    ev.preventDefault();
    ev.returnValue = "任务路由有未保存改动，确定离开？";
    return ev.returnValue;
  }
});
document.addEventListener("click", (ev) => {
  const nav = ev.target.closest && ev.target.closest("#nav button");
  if (!nav || !st.routesDirty) return;
  if (!window.confirm("任务路由有未保存改动（点「✓ 保存路由」才生效）。确定离开设置页？")) {
    ev.preventDefault();
    ev.stopPropagation();
  }
}, true);
