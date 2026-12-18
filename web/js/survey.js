// 综述：切片导航 / 版本与对比 / 增量提案 / 多候选
import { api, waitJob } from "./api.js";
import { esc, md, toast } from "./util.js";

const $ = (s) => document.querySelector(s);
const st = { slices: [], slug: "", run: null, runs: [], proposals: [], churn: {} };

// 把内部代号翻译成人话（用户反馈"页面里全是内部标记"）
const MODE_LABEL = { full: "全量编译", candidate: "候选稿", skeleton: "骨架稿", apply: "提案合并" };
const MODEL_LABEL = { "deepseek-flash": "DeepSeek Flash", "deepseek-v4-pro": "DeepSeek Pro" };
const vLabel = (r) => r ? `第 ${String(r.seq || 0).padStart(3, "0")} 版 · ${MODE_LABEL[r.mode] || "编译"}` : "";
const modelLabel = (m) => MODEL_LABEL[m] || m || "—";

/** v1.54.0（D1/D2）：范围选择。大切片默认抽样 60；用户可显式选"全部"（慢/贵）。 */
function surveyScopeFor(slug) {
  const sel = document.getElementById("s-scope");
  if (!sel || sel.hidden || !sel.value) return "auto";
  return sel.value;
}

function storedScope(slug) {
  try { return localStorage.getItem(`zjnote.survey.scope.${slug}`) || ""; } catch (e) { return ""; }
}

function updateScopeUI(slug) {
  const sel = document.getElementById("s-scope");
  if (!sel) return;
  const sl = (st.slices || []).find((x) => x.slug === slug) || {};
  const n = Number(sl.papers_cnt || 0);
  const big = n > 60;
  sel.hidden = !big;
  if (!big) { sel.innerHTML = ""; sel.value = ""; return; }
  const saved = storedScope(slug);
  const v = (saved === "all" || saved === "sample") ? saved : "sample";
  sel.innerHTML = `<option value="sample">抽样 60 / 共 ${n} 篇</option>`
    + `<option value="all">全部 ${n} 篇（慢/贵）</option>`;
  sel.value = v;
}

/** 默认切片（D1）：上次使用 → 我的分类里篇数最多的 → 任一分类 → 首个切片；不再默认 828 篇 tax。 */
function pickDefaultSlice() {
  const list = st.slices || [];
  let last = "";
  try { last = localStorage.getItem("zjnote.survey.last") || ""; } catch (e) { last = ""; }
  if (last && list.some((x) => x.slug === last)) return last;
  const cols = list.filter((x) => x.kind === "col");
  const withDocs = cols.filter((x) => Number(x.papers_cnt || 0) > 0)
    .sort((a, b) => Number(b.papers_cnt || 0) - Number(a.papers_cnt || 0));
  if (withDocs.length) return withDocs[0].slug;
  if (cols.length) return cols[0].slug;
  return list[0] ? list[0].slug : "";
}

export async function show() { await loadSlices(); }

async function loadSlices() {
  const box = $("#s-slices");
  box.innerHTML = `<div class="empty"><span class="spinner"></span> 载入切片…</div>`;
  try {
    const d = await api.surveys();
    st.slices = d.slices || [];
    // v1.28.0（R27-⑦）：红黄绿点（纯读表接口，毫秒级；失败就当作"没有信号"，不影响列表）
    try {
      const ch = await api.surveyChurn();
      const map = {};
      (ch.slices || []).forEach((x) => { map[x.slug] = x; });
      st.churn = map;
    } catch (e) { st.churn = {}; }
    // v1.32.0：**切片数字要实时**。旧实现只在进入页面时取一次 churn/篇数，
    // 导入新文献后综述页仍显示旧篇数与绿点（用户实测）。这里 15 s 轮询一次（服务端纯读表）。
    try {
      if (!window.__surveyChurnTimer) {
        window.__surveyChurnTimer = setInterval(async () => {
          // 第四十四轮 D2：**不再整块重建切片列表**。
          // 事故现场（用户反馈②）："学科切片下拉打开几秒后自动收回"——
          // 旧实现每 15 s 轮询完就 `loadSlices()` 全量重写 `#s-slices` 的 innerHTML，
          // 打开的 `<details>` / 下拉被连带销毁。现在只**原地改数字徽标**；
          // 另外：页面隐藏、指针停在列表上、或有 `<details open>` 时**跳过本轮**。
          if (document.hidden) return;
          if (window.__surveyChurnBusy) return;          // 单飞锁：上一轮没回来就跳过
          const box = document.getElementById("s-slices");
          if (!box) return;
          if (box.matches(":hover") || box.querySelector("details[open]")) return;
          window.__surveyChurnBusy = true;
          try {
            const r2 = await api.surveyChurn();
            const m2 = {};
            for (const x of (r2.slices || [])) m2[x.slug] = x;
            st.churn = m2;
            box.querySelectorAll(".slice").forEach((el) => {
              const sl = m2[el.dataset.slug];
              if (!sl) return;
              const badge = el.querySelector("span.n");
              if (!badge) return;
              const n = Number(sl.papers_cnt ?? sl.papers ?? 0);
              const old = (badge.textContent || "").replace(/[^0-9]/g, "");
              if (old !== String(n)) badge.textContent = `${n}${sl.runs ? " ✓" : ""}`;
            });
          } catch (e) { /* 轮询失败不打扰用户 */ }
          finally { window.__surveyChurnBusy = false; }
        }, 15000);
      }
    } catch (e) { /* ignore */ }
    if (!st.slices.length) {
      box.innerHTML = `<div class="empty">还没有切片。<br>运行 <code>zjnote survey slices</code> 生成。</div>`;
      // v1.52.0（视觉 A-1）：无切片时主区/右栏不能整片空白；给居中空态与下一步引导。
      const body = document.getElementById("s-body");
      const info = document.getElementById("s-info");
      if (info) { info.innerHTML = ""; info.hidden = true; }
      if (body) {
        body.innerHTML = `<div class="empty" style="display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:52vh;text-align:center;gap:8px">
          <div style="font-size:17px;font-weight:600;color:var(--ink,#1f2937)">还没有综述切片</div>
          <div class="muted">先在「文献池」勾选论文并加入分类，或让系统按学科方向自动生成切片；<br>
          切片就绪后，这里可以生成大纲、编译版本、对比差异与增量提案。</div>
          <div class="muted small">命令行：<code>python3 -m zjnote survey slices</code></div>
        </div>`;
      }
      return;
    }
    // v1.19.0（R18-③，用户决策 2）：**只剩新逻辑两组**。
    // 旧的 dom/sub/theme/topic 切片已归档到 `survey_slices_archive`，其正文文件与清单进冻结信息，
    // 页面不再出现（用户原话："旧框架下的综述也都跟着从页面中删除"）。
    const _info0 = document.getElementById("s-info"); if (_info0) _info0.hidden = false;
    const _body0 = document.getElementById("s-body");
    if (_body0 && /还没有综述切片/.test(_body0.textContent || "")) _body0.innerHTML = "";
    const groups = [["col", "我的分类"], ["tax", "学科切片"]];
    // v1.18.0（R17-③ 视觉复核修复）：分组改成**可折叠**（`<details>`）。
    // 视觉专员两次判 FAIL 的真因：学科切片有 28 条，把下面 4 组旧切片顶出首屏（DOM 有、屏幕没有＝等于没有），
    // 而"展开全部"按钮又藏在折叠体里（默认折叠时根本不可见）。
    // 现在：**展开入口写进 `<summary>`**（`共 N 条 ▾`，常驻可见），组内**渲染全部条目**（不再截断），
    // 默认只展开"我的分类"，其余折叠——6 组标签一律在首屏。
    box.innerHTML = groups.map(([k, label]) => {
      const items = st.slices.filter((s) => s.kind === k);
      if (!items.length) {
        if (k !== "col") return "";
        return `<details class="slice-group" data-kind="col" open>
            <summary class="muted small"><span class="glabel">我的分类</span>
              <span class="gcount">共 0 条</span></summary>
            <div class="muted small" style="padding:4px 9px">还没有分类 —— 去「文献池」左栏
              点「＋」新建，勾选论文后「加入分类」</div></details>`;
      }
      const open = (k === "col");
      return `<details class="slice-group" data-kind="${k}"${open ? " open" : ""}>
          <summary class="muted small"><span class="glabel">${label}</span>
            <span class="gcount">共 ${items.length} 条 ▾</span></summary>` +
        items.map((s) => {
          // v1.28.0（R27-⑦）：**过期程度红/黄/绿点**（用户 2026-11-09 要求）。
          // 口径 = 当前论文集 vs 当前选用版本编译时的论文集（对称差/基线）；
          // 点只在"从没编译过"以外出现：绿 ≤5% / 黄 5–10% / 红 >10%。
          const c = st.churn[s.slug] || null;
          const lv = c ? c.level : "none";
          const pct = c && c.churn_pct != null ? Number(c.churn_pct) : null;
          const dotTitle = pct == null
            ? "还没有编译过版本，谈不上过期"
            : `当前 ${c.papers_cnt} 篇 · 版本基线 ${c.base_papers} 篇 · 变更 ${pct}%`
              + (lv === "red" ? "（强烈建议更新版本）" : lv === "yellow" ? "（建议更新版本）" : "（内容仍贴合）");
          const dot = (lv === "green" || lv === "yellow" || lv === "red")
            ? `<i class="cdot ${lv}" title="${esc(dotTitle)}"></i>` : "";
          // v1.32.0（第 31 轮）：用户要求"文献数值实时，并以 **未纳入数(红)/总数** 显示"。
          // 未纳入 = 当前论文集里**不在**当前选用版本基线中的篇数（`churn_new`，由服务端给出）。
          const _new = (c && c.churn_new != null) ? Number(c.churn_new) : null;
          // v1.33.0：**0 篇不标红**（红=未纳入多，0 标红会让"没有变化"看着像告警）；
          // 显示格式仍是用户锁定的 `未纳入数 / 总数`。
          const _cls = _new ? "churn-new" : "churn-new zero";
          const _cnt = _new == null
            ? `${s.papers_cnt}`
            : `<span class="${_cls}" title="有 ${_new} 篇新论文还没纳入当前版本">${_new}</span>`
              + `<span class="churn-sep">/</span>${s.papers_cnt}`;
          return `<div class="slice${s.slug === st.slug ? " on" : ""}" data-slug="${esc(s.slug)}"
            title="${esc(s.title)}">
            ${dot}${esc((s.title || s.slug).slice(0, 34))}<span class="n">${_cnt}${s.runs ? " ✓" : ""}</span>
          </div>`;
        }).join("") +
        `</details>`;
    }).join("");
    box.querySelectorAll(".slice").forEach((el) => { el.onclick = () => select(el.dataset.slug); });
    const flt = document.getElementById("s-filter");
    if (flt && !flt._bound) {
      flt._bound = true;
      flt.oninput = () => {
        const q = flt.value.trim().toLowerCase();
        box.querySelectorAll(".slice").forEach((el) => {
          el.style.display = (!q || (el.textContent || "").toLowerCase().includes(q)) ? "" : "none";
        });
      };
    }
    if (!st.slug) {
      const _pick = pickDefaultSlice();
      if (_pick) select(_pick);
    }
  } catch (e) {
    box.innerHTML = `<div class="empty is-error">加载失败：${esc(e.message)}</div>`;
  }
}

export async function select(slug, force = false) {
  // 第四十四轮 D2b：**同 slug 幂等**。旧实现每次点/每次轮询都重新拉 versions+churn，
  // 叠加时会把主线程压满（用户反馈③"生成大纲后整页卡死、滚轮也失效"）。
  if (!force && st.slug === slug && st.run) {
    document.querySelectorAll(".slice").forEach((el) => el.classList.toggle("on", el.dataset.slug === slug));
    return;
  }
  st.slug = slug;
  try { localStorage.setItem("zjnote.survey.last", slug); } catch (e) { /* ignore */ }
  updateScopeUI(slug);
  const _bx0 = document.getElementById("s-badges");
  if (_bx0) { _bx0.innerHTML = ""; _bx0.hidden = true; }
  document.querySelectorAll(".slice").forEach((el) => el.classList.toggle("on", el.dataset.slug === slug));
  $("#s-body").innerHTML = `<div class="empty"><span class="spinner"></span> 载入综述…</div>`;
  $("#s-diff").hidden = true;
  // v1.21.0（R20-③）：**切切片必须先清掉上一个大纲面板**。
  // 旧实现只在"新切片有大纲"时 renderOutline，没有就什么都不做 →
  // 用户在看 tax 切片时仍看到 col--moe 的「写作大纲 · MoE 推理与通信」（他报的就是这个）。
  clearOutline();
  try {
    // v1.53.10：**先查版本列表**。无版本时不再请求 `/survey`（旧实现必 404 → 浏览器控制台
    // 两条 "Failed to load resource 404"，L4 全链路门禁判失败；用户看到空态但控制台报红）。
    // 空态直接渲染；有版本再取正文（行为与文案保持原样）。
    await loadRuns();
    if (!(st.runs || []).length) {
      st.run = null;
      const _sl0 = (st.slices || []).find((x) => x.slug === slug) || {};
      const _nm0 = String(_sl0.title || "").trim();
      $("#s-body").innerHTML = `<div class="empty">这个切片还没有综述版本${_nm0 ? "：" + esc(_nm0) : ""}<br>
        <span class="small">先点「生成大纲」确认结构，再「按此大纲成文」；或直接点「生成新版本」用自动骨架（约 2–3 分钟，会先提示确认）。</span></div>`;
      await loadProposals();
      await refreshOutlineHint(slug);
      return;
    }
    const d = await api.survey(slug);
    st.run = d.run;
    renderBody(d.markdown, d.run, d.refs || [], d.unresolved || 0);
    await loadRuns();
    await loadProposals();
    // v1.28.0（R27-①）：**不再自动弹大纲**。
    // 旧实现在 `select()` 里无条件回读并渲染已存大纲，加上页面加载会默认选中第一个切片，
    // 于是"打开综述页 = 一个「写作大纲 · 计算机科学与技术」面板自己展开"（用户 2026-11-09 实测）。
    // 现在：有大纲只在工具条上给一个「上次大纲」入口，**面板必须由用户点击才出现**。
    await refreshOutlineHint(slug);
  } catch (e) {
    st.run = null;
    const _sl1 = (st.slices || []).find((x) => x.slug === slug) || {};
    const _nm1 = String(_sl1.title || "").trim();
    $("#s-body").innerHTML = `<div class="empty">这个切片还没有综述版本${_nm1 ? "：" + esc(_nm1) : ""}<br>
      <span class="small">${esc(e.message || "")}</span><br><span class="small">先点「生成大纲」确认结构，再「按此大纲成文」；或直接点「生成新版本」用自动骨架（约 2–3 分钟）。</span></div>`;
    st.runs = [];
    paintPicker();
  }
}

const SUB_LABEL = { anchor: "论证锚定", depth: "主线深度", coverage: "覆盖与取舍",
                    freshness: "时效与结构" };
const SUB_WEIGHT = { anchor: 30, depth: 25, coverage: 25, freshness: 20 };

/** v1.21.0（R20-②）：分数徽标 + 可展开的分项（用户要求"先说清打分依据"）。 */
function scoreBadge(m) {
  const hard = (m.hard_failures || []).length;
  const sc = m.score ?? "—";
  const cls = hard ? "style=\"color:#c53030\"" : "";
  return `<span ${cls} title="四维评分（论证锚定30/主线深度25/覆盖与取舍25/时效与结构20）">${sc} 分</span>`
    + (hard ? ` <span class="badge" style="background:#5a1f1f;color:#ffd9d9" title="${esc((m.hard_failures || []).join('；'))}">硬门槛 ${hard}</span>` : "");
}

function scoreDetail(m) {
  const sub = m.score_sub || {};
  if (!Object.keys(sub).length) return "";
  const rows = Object.keys(SUB_WEIGHT).map((k) => {
    const v = Number(sub[k] ?? 0);
    return `<tr><td>${SUB_LABEL[k]}</td><td>${(v * 100).toFixed(0)}%</td>`
      + `<td>${(v * SUB_WEIGHT[k]).toFixed(1)} / ${SUB_WEIGHT[k]}</td></tr>`;
  }).join("");
  const extra = [];
  if (m.anchor_ratio != null) extra.push(`带引用段落 ${(m.anchor_ratio * 100).toFixed(0)}%`);
  if (m.rep_full_ratio != null) extra.push(`代表条目完整 ${(m.rep_full_ratio * 100).toFixed(0)}%`);
  if (m.recent_share != null) extra.push(`近两年论文占比 ${(m.recent_share * 100).toFixed(0)}%`);
  // v1.23.0（R22-②）：**不再展示旧口径分数**（用户："没人关注旧口径分数，放着不明所以"）。
  // 数据仍保留在 metrics.legacy_score（后端可回看新旧口径差异），只是不进界面。
  // 按你的口径：删展示、留数据。
  return `<details class="scoredet"><summary>打分依据（点开看分项）</summary>`
    + `<table class="tbl"><tr><th>维度</th><th>得分率</th><th>贡献</th></tr>${rows}</table>`
    + `<div class="muted small">${esc(extra.join(" · "))}</div>`
    + ((m.hard_failures || []).length
        ? `<div class="ob-warn">硬门槛未过：${esc(m.hard_failures.join("；"))}</div>` : "")
    + `</details>`;
}

function renderBody(text, run, refs = [], unresolved = 0) {
  const m = run?.metrics || {};
  const _vshort = String(vLabel(run)).replace(/^第\s*0?(\d+)\s*版.*$/, "第$1版");
  const _anchPct = (m.unanchored_ratio ?? 0).toFixed ? (100 - m.unanchored_ratio * 100).toFixed(1) + "%" : "—";
  const _unanchPct = (m.unanchored_ratio ?? 0).toFixed ? (m.unanchored_ratio * 100).toFixed(1) + "%" : "—";
  const _full = `${vLabel(run)} · 引用 ${refs.length || m.citations || 0} · 已锚定 ${_anchPct}（未锚定 ${_unanchPct}）`
    + ` · 违规 ${m.out_of_whitelist ?? 0} · ${String(scoreBadge(m)).replace(/<[^>]+>/g, "")}`;
  $("#s-meta").innerHTML =
    `<b>${esc(_vshort)}</b> · 引 <b>${refs.length || m.citations || 0}</b>` +
    (unresolved ? ` <span class="unresolved-tag" title="这些引用键在库内找不到对应文献">未解析 ${unresolved}</span>` : "") +
    ` · 已锚定 ${_anchPct}` +
    ` · 违规 ${m.out_of_whitelist ?? 0} · ${scoreBadge(m)}`;
  $("#s-meta").classList.remove("is-error");
  $("#s-meta").setAttribute("title", _full);
  // v1.54.0：过期/范围/自动骨架直接放在版本信息旁（不再只藏在边栏或后端）。
  const _ch = (st.churn || {})[st.slug];
  const _info = run?.info || {};
  const _extra = [];
  if (_ch && _ch.churn_pct != null && Number(_ch.churn_pct) >= 5) {
    _extra.push(`<span class="unresolved-tag" style="background:#fff7e6;color:#92400e;border-color:#f5d08a" title="当前 ${_ch.papers_cnt} 篇 / 版本基线 ${_ch.base_papers} 篇；建议重新生成大纲并重编">基于 ${_ch.base_papers} 篇 · 当前 ${_ch.papers_cnt} 篇（已过期 ${Number(_ch.churn_pct).toFixed(0)}%）</span>`);
  }
  if (_info.scope && _info.scope.total) {
    _extra.push(`<span class="unresolved-tag" title="本次综述只覆盖所选范围；不是整切片">范围 ${_info.scope.count}/${_info.scope.total} 篇</span>`);
  }
  if (_info.outline_used === false) {
    _extra.push(`<span class="unresolved-tag" style="background:#fff7e6;color:#92400e;border-color:#f5d08a" title="本版未使用大纲，缺少子主题节；建议先生成有效大纲再成文">自动骨架 · 未使用大纲</span>`);
  }
  const _bx = document.getElementById("s-badges");
  if (_bx) {
    if (_extra.length) { _bx.innerHTML = _extra.join(" "); _bx.hidden = false; }
    else { _bx.innerHTML = ""; _bx.hidden = true; }
  }
  const _bd = $("#s-score-detail");
  if (_bd) _bd.innerHTML = scoreDetail(m);
  // F3：中文语境里的半角标点规范为全角（只改渲染，不动源文件）
  const cnPunct = (t) => String(t || "")
    .replace(/([\u4e00-\u9fff])\s*:\s*/g, "$1：")
    .replace(/([\u4e00-\u9fff])\s*;\s*/g, "$1；")
    .replace(/([\u4e00-\u9fff])\s*,\s*([\u4e00-\u9fff])/g, "$1，$2");
  const body = $("#s-body");
  body.innerHTML = md(cnPunct(String(text || "").replace(/（无标签）/g, "—")));
  if (refs.length) body.innerHTML += renderRefs(refs);
  body.querySelectorAll(".cite[data-k]").forEach((a) => {
    a.onclick = () => openCite(a.dataset.k);
  });
  body.querySelectorAll(".refnum[data-n]").forEach((a) => {
    a.onclick = () => {
      const t = body.querySelector(`#ref-${a.dataset.n}`);
      if (t) t.scrollIntoView({ behavior: "smooth", block: "center" });
    };
  });
  // 正文长才排两栏（阈值 6000 字）——短综述单栏铺满，长综述两栏不浪费宽度
  try {
    const art = document.getElementById("s-body");
    const textLen = art ? (art.textContent || "").length : 0;
    if (art && art.parentElement) {
      art.parentElement.classList.remove("cols2");   // 多栏方案已废弃（见 app.css 注释）
      void textLen;
    }
  } catch (e) { /* 忽略 */ }
  renderInfo(run, refs);
  // v1.10.0：三栏由 CSS grid 单一真源决定（≥1280 目录常驻，<1280 变抽屉）。
  // 这里只负责窄屏抽屉的开合 + 记住偏好，**不再按窗口宽度改写结构**（那会让同一页面有两套布局）。
  const infoBox = document.getElementById("s-info");
  const toggle = document.getElementById("s-info-toggle");
  if (toggle && infoBox) {
    const narrow = () => window.matchMedia("(max-width: 1279px)").matches;
    let pref = null;
    try { pref = localStorage.getItem("zjnote.survey.info"); } catch (e) {}
    const apply = (open) => {
      if (narrow()) {
        infoBox.classList.toggle("open", open);
        infoBox.hidden = false;
      } else {
        infoBox.classList.remove("open");
        infoBox.hidden = false;
      }
      toggle.textContent = open ? "收起目录" : "目录";
    };
    apply(pref === "on");
    toggle.onclick = () => {
      const now = !infoBox.classList.contains("open");
      apply(now);
      try { localStorage.setItem("zjnote.survey.info", now ? "on" : "off"); } catch (e) {}
    };
  }
  body.querySelectorAll(".refitem .jump").forEach((a) => {
    a.onclick = () => { if (a.dataset.doc) window.zjnote.openReader(a.dataset.doc, 1); };
  });
}

function _ensureQualityBar() {
  // v1.49 用户反馈：质量指标不应"飘"在正文上方；保留在工具条内（v1.48 原位置）。
  return;
}

function renderInfo(run, refs) {
  _ensureQualityBar();
  const box = document.getElementById("s-info");
  if (!box) return;
  const m = (run && run.metrics) || {};
  const heads = [...document.querySelectorAll("#s-body h2, #s-body h3")];
  heads.forEach((h, i) => { if (!h.id) h.id = `sec-${i}`; });
  const _seen = new Set();
  const _heads = heads.filter((h) => {
    const k = String(h.textContent || "").trim();
    if (!k || _seen.has(k)) return false;
    _seen.add(k);
    return true;
  });
  const _norm = (t) => String(t || "").replace(/^[一二三四五六七八九十]+、\s*/, "").trim();
  const _seenN = new Set();
  const _heads2 = _heads.filter((h) => {
    const k = _norm(h.textContent);
    if (_seenN.has(k)) return false;
    _seenN.add(k);
    return true;
  });
  const toc = _heads2.map((h) =>
    `<a class="${h.tagName === "H3" ? "lv3" : ""}" href="#${h.id}"
        onclick="event.preventDefault();document.getElementById('${h.id}').scrollIntoView({behavior:'smooth',block:'start'})"
     >${esc(h.textContent.slice(0, 28))}</a>`).join("");
  const firstDoc = (refs || []).find((r) => r.doc_id)?.doc_id || "";
  const _meta = document.getElementById("s-meta");
  if (_meta) {
    _meta.classList.toggle("is-warn", Number(m.unanchored_ratio || 0) > 0.05);
  }
  box.innerHTML = `
    <h5>目录</h5>
    <div class="toc">${toc || '<span class="muted">（本版无小节标题）</span>'}</div>
    <h5>高频引用</h5>
    <div class="toprefs">${(refs || []).slice(0, 8).map((r) => `
      <a class="tref" href="#ref-${r.n}" data-n="${r.n}" title="${esc(r.title || r.key || "")}">
        <span class="tn">[${r.n}]</span>${esc(((r.title || r.key || "").slice(0, 26)) || "—")}</a>`).join("")
      || '<span class="muted small">（本版无引用）</span>'}</div>
    <h5>快速入口</h5>
    ${firstDoc ? `<button class="small jump" id="s-goto-doc">在阅读器中打开代表作</button>` : ""}
    <button class="small ghost jump" id="s-goto-top">回到顶部</button>`;
  box.querySelectorAll(".tref").forEach((a) => {
    a.onclick = (ev) => {
      ev.preventDefault();
      const t = document.querySelector(`#ref-${a.dataset.n}`);
      if (t) t.scrollIntoView({ behavior: "smooth", block: "center" });
    };
  });
  const goDoc = box.querySelector("#s-goto-doc");
  if (goDoc && firstDoc) goDoc.onclick = () => window.zjnote.openReader(firstDoc, 1);
  const top = box.querySelector("#s-goto-top");
  if (top) top.onclick = () => document.querySelector("#s-body").scrollTo({ top: 0, behavior: "smooth" });
}

function renderRefs(refs) {
  const rows = refs.map((r) => {
    const authors = (r.authors || []).slice(0, 3).join(", ") + ((r.authors || []).length > 3 ? " 等" : "");
    const title = r.title || (r.unresolved ? "（库内无此文献）" : r.key);
    const venue = [r.venue, r.year].filter(Boolean).join(", ");
    const doi = r.doi ? ` <a href="https://doi.org/${esc(r.doi)}" target="_blank" rel="noopener">DOI</a>` : "";
    return `<li id="ref-${r.n}" class="refitem${r.unresolved ? " bad" : ""}">
      <span class="refnum">[${r.n}]</span>
      <span class="refbody">${authors ? esc(authors) + ". " : ""}<b>${esc(title)}</b>${venue ? ". " + esc(venue) : ""}${doi}
      ${r.doc_id ? `<a href="#" class="jump" data-doc="${esc(r.doc_id)}">阅读 ↗</a>` : ""}
      <span class="muted small">${esc(r.unresolved ? r.key : "")}</span></span>
    </li>`;
  }).join("");
  return `<h3 class="refhead">参考文献</h3><ol class="reflist">${rows}</ol>`;
}

async function openCite(key) {
  // 引用键 → 用检索找到对应论文再开阅读器（key 可能是 bibkey 或 domain/id）
  try {
    const d = await api.search(key, 3);
    const hit = (d.results || [])[0];
    if (!hit) return toast("未匹配到该引用对应的论文", false);
    window.zjnote.openReader(hit.doc_id, hit.page || 1);
  } catch (e) { toast("打开失败：" + e.message, false); }
}

// v1.22.0（R21-④）：版本选择器 = 自绘列表（原生 select 里放不了「置顶」按钮）。
// 保留最近 5 版 + 可手动置顶 4 版（置顶的永不被清理）；列表只列**真实存在**的版本。
const PIN_LIMIT = 4;

// v1.22.0（R21-④ 复验修复）：置顶图标原来是 emoji 图钉，但运行环境（无头 Chromium 容器）
// 可能**没有安装任何 emoji 字体**，结果渲染成白方块（tofu）。改为内联 SVG 图钉，不依赖字体。
const PIN_SVG = `<svg class="pin-ico" width="13" height="13" viewBox="0 0 24 24" aria-hidden="true">
  <path d="M16 9V4h1c.55 0 1-.45 1-1s-.45-1-1-1H7c-.55 0-1 .45-1 1s.45 1 1 1h1v5c0 1.66-1.34 3-3 3v2h5.97v7l1 1 1-1v-7H19v-2c-1.66 0-3-1.34-3-3z"/>
</svg>`;

function curLabel() {
  const r = st.run;
  if (!r) return st.runs.length ? "选择版本…" : "（暂无版本）";
  return `${vLabel(r)}${r.chosen ? " · 当前" : ""}${r.pinned ? " · 已置顶" : ""}`;
}

// 版本选择器的开合在**模块加载时**就绑好：否则"还没选切片"时按钮没有处理器，
// 既点不动、也会被死控件扫描（T6）判红。
{
  const btn = $("#s-runs");
  if (btn) {
    btn.onclick = (ev) => {
      ev.stopPropagation();
      const menu = $("#s-runs-menu");
      if (menu && menu.hidden) openPicker(); else closePicker();
    };
    btn.onkeydown = (ev) => {
      if (ev.key === "Escape") closePicker();
      if (ev.key === "ArrowDown") { ev.preventDefault(); openPicker(); }
    };
  }
}

function paintPicker() {
  const btn = $("#s-runs"), menu = $("#s-runs-menu");
  if (!btn || !menu) return;
  const cur = btn.querySelector(".vpick-cur");
  if (cur) cur.textContent = curLabel();
  const pinnedN = st.runs.filter((r) => r.pinned).length;
  menu.innerHTML = st.runs.map((r) => {
    const m = r.metrics || {};
    const when = (r.created_at || "").slice(5, 16).replace("T", " ");
    const sub = [m.score != null ? `质量 ${m.score} 分` : "", when].filter(Boolean).join(" · ");
    return `<div class="vpick-row${st.run && r.run_id === st.run.run_id ? " on" : ""}"
                 role="option" aria-selected="${st.run && r.run_id === st.run.run_id}" data-run="${esc(r.run_id)}">
      <div class="vr-main">
        <span class="vr-t">${esc(vLabel(r))}${r.chosen ? ' <span class="vr-star">★当前</span>' : ""}</span>
        <span class="vr-m">${esc(sub)}</span>
      </div>
      <button class="vr-pin${r.pinned ? " on" : ""}" data-pin="${esc(r.run_id)}"
              data-pinned="${r.pinned ? "1" : "0"}"
              aria-pressed="${!!r.pinned}" title="${r.pinned ? "取消置顶" : "置顶这一版（不会被自动清理）"}"
              aria-label="${r.pinned ? "取消置顶" : "置顶"}">${PIN_SVG}</button>
    </div>`;
  }).join("")
    + `<div class="vpick-act">
         <button id="vp-compare" ${st.runs.length < 2 ? "disabled" : ""}
                 title="当前版本与上一版的逐节差异">与上一版对比</button>
         <button id="vp-cleanup" title="保留最近 5 版 + 置顶，其余直接删除（不可恢复）">清理旧版本…</button>
       </div>`
    + `<div class="vpick-foot">保留最近 5 版 · 置顶 ${pinnedN}/${PIN_LIMIT}（置顶的永不被清理）</div>`;
  // R53 P5-12：版本下拉键盘化（↑↓/Enter/Space/Esc），行可聚焦
  const _rows = [...menu.querySelectorAll(".vpick-row")];
  _rows.forEach((row, i) => {
    if (!row.hasAttribute("tabindex")) row.setAttribute("tabindex", "0");
    row.onkeydown = (ev) => {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        const n = ev.key === "ArrowDown" ? _rows[i + 1] : _rows[i - 1];
        if (n) n.focus();
      } else if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        row.click();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closePicker();
        const b = $("#s-runs"); if (b) b.focus();
      }
    };
  });
  menu.querySelectorAll("[data-pin]").forEach((b) => {
    b.onclick = async (ev) => {
      ev.stopPropagation();          // 点图钉不要顺带切版本
      const on = b.dataset.pinned !== "1";
      const d = await api.surveyPin(b.dataset.pin, on);
      if (d && d.ok === false) return toast(d.error || "置顶失败", false);
      toast(on ? `已置顶（${d.count}/${d.limit}）` : "已取消置顶");
      await loadRuns();
    };
  });
  const cmpBtn = menu.querySelector("#vp-compare");
  if (cmpBtn) {
    cmpBtn.onclick = (ev) => { ev.stopPropagation(); closePicker(); runCompare(); };
  }
  const clnBtn = menu.querySelector("#vp-cleanup");
  if (clnBtn) {
    clnBtn.onclick = (ev) => { ev.stopPropagation(); closePicker(); runCleanup(); };
  }
  menu.querySelectorAll("[data-run]").forEach((row) => {
    row.onclick = async () => {
      closePicker();
      if (st.run && row.dataset.run === st.run.run_id) return;
      try {
        const d2 = await api.survey(st.slug, row.dataset.run);
        st.run = d2.run;
        renderBody(d2.markdown, d2.run, d2.refs || [], d2.unresolved || 0);
        paintPicker();
      } catch (e) { toast("切换版本失败：" + e.message, false); }
    };
  });
}

function openPicker() {
  const menu = $("#s-runs-menu"), btn = $("#s-runs");
  if (!menu) return;
  menu.hidden = false;
  btn.setAttribute("aria-expanded", "true");
  const on = menu.querySelector(".vpick-row.on");
  if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });
}

function closePicker() {
  const menu = $("#s-runs-menu"), btn = $("#s-runs");
  if (!menu) return;
  menu.hidden = true;
  btn.setAttribute("aria-expanded", "false");
}

/** v1.22.0（R21-⑤）：**提交期间禁用按钮**。
 * 这些都是"点一次就烧一次钱"的动作（大纲/候选/提案/编译），旧实现连点两次就并行起两个任务：
 * 白花钱、还会在同一秒生成两个几乎相同的版本，用户分不清该选哪个。
 */
async function busyRun(btn, label, fn) {
  if (!btn || btn.dataset.busy === "1") return;
  const old = btn.textContent;
  btn.dataset.busy = "1";
  btn.disabled = true;
  if (label) btn.textContent = label;
  try {
    return await fn();
  } finally {
    delete btn.dataset.busy;
    btn.disabled = false;
    if (label) btn.textContent = old;
  }
}

async function loadRuns() {
  const d = await api.surveyRuns(st.slug);
  st.runs = d.runs || [];
  st.pinLimit = d.pin_limit || PIN_LIMIT;
  const btn = $("#s-runs");
  if (btn) btn.disabled = !st.runs.length;
  paintPicker();
}

async function loadProposals() {
  const d = await api.surveyProposals(st.slug);
  // v1.53.10：**保留已接受（accepted）的提案**。旧实现只留 pending ⇒ 点「接受」后
  // 重新拉取时该条被滤掉，`fresh.some(decision==="accepted")` 永远为假 ⇒「应用已接受的提案」
  // 按钮永远禁用（v1.53.9 浏览器 E2E 抓到；用户侧表现为接受后无法从 UI 应用提案）。
  st.proposals = (d.proposals || []).filter((p) => p.decision === "pending" || p.decision === "accepted");
  const box = $("#s-proposals");
  if (!st.proposals.length) { box.innerHTML = ""; return; }
  // v1.23.0（R22-③）：**过期提案单独标出**。旧实现把所有 pending 都当"可接受"，
  // 而 apply 只认"基于当前版本"的提案 → 用户点接受再应用只会得到"没有已接受的提案"。
  const fresh = st.proposals.filter((p) => !p.stale);
  const stale = st.proposals.filter((p) => p.stale);
  box.innerHTML =
    (fresh.length
      ? `<div class="muted small" style="margin-bottom:6px">待裁决增量提案 ${fresh.length} 条（基于当前版本）</div>`
        + fresh.map(renderProposal).join("")
      : `<div class="muted small" style="margin-bottom:6px">当前版本没有待裁决提案</div>`)
    + (stale.length
      ? `<div class="muted small" style="margin:6px 0">另有 ${stale.length} 条提案是基于更早版本生成的（已过期，接受也不会生效）
          <button id="s-purge-stale" class="ghost small" style="margin-left:6px"
            title="删除过期提案（保留最近 1 条作审计）">清理过期提案</button>：`
        + `<a href="#" id="s-repropose" style="text-decoration:underline">按当前版本重新生成</a></div>`
        + stale.map((p) => renderProposal(p, true)).join("")
      : "")
    + `<div style="margin:6px 0 10px"><button class="primary small" id="s-apply"
         ${fresh.some((p) => p.decision === "accepted") ? "" : "disabled"}
         title="${fresh.length ? "把已接受的提案合并成新版本" : "没有基于当前版本的提案"}">应用已接受的提案 → 生成新版本</button></div>`;
  function renderProposal(p, isStale = false) {
    const base = (p.base_run_id || "").split("#").pop();
    return `<div class="prop${isStale ? " stale" : ""}">
        <div class="hd"><span class="badge dom">${esc(p.section_display || p.section)}</span>
          <span class="muted small">${esc(p.change_type)}${base ? ` · 基于 ${esc(base)}` : ""}</span>
          <span class="grow"></span>
          ${isStale ? '<span class="muted small">已过期</span>'
            : (p.decision === "accepted"
              ? '<span class="badge">已接受 · 待应用</span>'
              : `<button class="small" data-acc="${esc(p.entry_id)}">接受</button>
                 <button class="small ghost" data-rej="${esc(p.entry_id)}">拒绝</button>`)}
        </div>
        <pre>${esc((p.proposal?.diff || []).slice(0, 24).join("\n"))}</pre>
      </div>`;
  }
  box.querySelectorAll("[data-acc]").forEach((b) => {
    b.onclick = async () => { await api.surveyDecide(b.dataset.acc, "accepted"); toast("已接受"); loadProposals(); };
  });
  box.querySelectorAll("[data-rej]").forEach((b) => {
    b.onclick = async () => { await api.surveyDecide(b.dataset.rej, "rejected"); toast("已拒绝"); loadProposals(); };
  });
  const rp = $("#s-repropose");
  if (rp) rp.onclick = async (ev) => {
    ev.preventDefault();
    const b = $("#s-propose");
    if (b) b.click();
  };
  const ap = $("#s-apply");
  if (ap) ap.onclick = () => busyRun(ap, "应用中…", async () => {
    // v1.28.0（R27-⑧）：**防连点**。旧实现没有 busy 保护：连点两次会起两个 apply 任务，
    // 各写一个新版本（同一批提案被合并两遍），版本号无谓 +2。
    const { job_id } = await api.surveyApply(st.slug);
    toast("正在生成新版本…");
    const j = await waitJob(job_id);
    const r = j.result || {};
    if (r.error) return toast(r.error, false);
    toast(`已生成 ${r.run?.run_id || "新版本"}（接受 ${(r.accepted || []).length} 节）`);
    select(st.slug);
  });
}

$("#s-rescan").onclick = () => loadSlices();
const _scopeSel = $("#s-scope");
if (_scopeSel) _scopeSel.onchange = () => {
  const slug = st.slug || "";
  if (!slug) return;
  try { localStorage.setItem(`zjnote.survey.scope.${slug}`, _scopeSel.value); } catch (e) { /* ignore */ }
  if (_scopeSel.value === "all") toast("全量范围更大、更慢/更贵；大切片成文可能需要数分钟", false);
  clearOutline();
};

// ---------------------------------------------------------------- 两段式大纲（R17-③）
const outlineBox = () => document.getElementById("s-outline-box");

$("#s-outline").onclick = () => busyRun($("#s-outline"), "生成中…", async () => {
  if (!st.slug) return;
  if (window.__llmBlock && window.__llmBlock("survey_compile", "综述大纲/编译")) return;
  const box = outlineBox();
  box.hidden = false;
  const _scope = surveyScopeFor(st.slug);
  const _scopeTxt = _scope === "all" ? "全部（较慢/较贵）" : (_scope === "sample" ? "抽样 60 篇" : "自动范围");
  box.innerHTML = `<div class="empty"><span class="spinner"></span> 正在生成写作大纲（${esc(_scopeTxt)}；子主题 + 每篇归组）…</div>`;
  try {
    const { job_id } = await api.surveyOutline({ slug: st.slug, use_llm: true, scope: _scope });
    const j = await waitJob(job_id, (jj) => {
      const msg = jj.progress_msg || (Array.isArray(jj.progress) && jj.progress.length ? jj.progress[jj.progress.length - 1].msg : "")
        || "正在生成写作大纲…";
      box.innerHTML = `<div class="empty"><span class="spinner"></span> ${esc(msg)}</div>`;
    });
    const r = j.result || {};
    if (r.error || r.valid === false) {
      const ps = (r.problems || []).map((p) => (typeof p === "string" ? p : p.msg || "")).filter(Boolean);
      box.innerHTML = `<div class="empty is-error">${esc(r.error || "大纲未通过校验")}${ps.length ? "<br><span class='muted small'>" + esc(ps.slice(0, 3).join("；")) + "</span>" : ""}</div>`;
      return;
    }
    if ((r.repairs || []).length) toast(`大纲已自动修复 ${r.repairs.length} 处（未知/重复 key 等）`, false);
    if (r.fallback_used) toast("模型大纲未通过校验，已回退为按年份分组的确定性大纲（可编辑/重生成）", false);
    if (r.auto_retries && r.auto_retries.length) toast(`大纲自动重生成 ${r.auto_retries.length} 次后通过`, false);
    st.outlineCache = st.outlineCache || {};
    st.outlineCache[st.slug] = { slug: st.slug, outline: r.outline, valid: true,
                                  problems: [], scope: r.outline?.scope || null };
    renderOutline(r.outline || {}, true, r.problems || []);
  } catch (e) {
    box.innerHTML = `<div class="empty is-error">大纲生成失败：${esc(e.message)}</div>`;
  }
});

/** v1.28.0（R27-①）：工具条上的「上次大纲 · 查看」入口（面板不自动展开）。
 *  同时把大纲缓存到 `st.outlineCache[slug]`，供"校验未通过 → 禁用成文"判定用。 */
async function refreshOutlineHint(slug) {
  st.outlineCache = st.outlineCache || {};
  let o = null;
  try { o = await api.surveyOutlineGet(slug); } catch (e) { o = null; }
  st.outlineCache[slug] = o && o.outline ? o : null;
  // v1.28.0（R27-①b）：入口放进「更多」菜单，**不放工具条**。
  // 理由：v1.23.0 定过"工具条只留主路径 2 个（生成大纲 / 生成新版本）"，
  // 第一版把「上次大纲」加到工具条 → 立即被 V52 判红（可见控件 4 个）。
  // 用户的诉求是"别自动弹"，不是"多一个按钮"，所以放二级菜单最合适。
  const menu = document.getElementById("s-more-menu");
  if (!menu) return;
  let btn = document.getElementById("s-outline-view");
  const has = !!(o && o.outline);
  if (!has) { if (btn) btn.remove(); return; }
  if (!btn) {
    btn = document.createElement("button");
    btn.id = "s-outline-view";
    btn.className = "ghost small";
    btn.setAttribute("role", "menuitem");
    const anchorBtn = document.getElementById("s-propose");
    if (anchorBtn && anchorBtn.parentElement === menu) menu.insertBefore(btn, anchorBtn);
    else menu.appendChild(btn);
  }
  const when = String((o && o.created_at) || "").slice(5, 16).replace("T", " ");
  btn.textContent = `上次大纲${when ? " · " + when : ""}`;
  btn.title = (o && o.valid === false)
    ? "上次生成的大纲未通过校验（点了只查看，不能直接成文）"
    : "查看上次生成的大纲（不会自动展开）";
  btn.onclick = () => {
    const cur = (st.outlineCache || {})[st.slug];
    if (!cur || !cur.outline) return toast("没有可用的大纲", false);
    renderOutline(cur.outline, cur.valid, cur.problems || [],
                  { stale: !!cur.stale, reason: cur.stale_reason || "" });
  };
}

function clearOutline() {
  const box = outlineBox();
  if (!box) return;
  box.hidden = true;
  box.innerHTML = "";
}

/** 大纲编辑器（v1.34.0 / 第 33 轮·P2）。
 *
 * 用户原话（2026-11-14）：
 *   "用户似乎可参与度不是很高啊？用户该如何在大纲阶段进行调整和优化呢？
 *    （也不知道哪里能改，也不知道该怎么改，页面的可交互性很差，可DIY性几乎为0）"
 *
 * 旧实现只能"改组标题 + 勾选整组"，论文只显示 ckey（看不出是哪篇），
 * 校验失败只给一段中文（不知道是哪一组哪一篇）。现在：
 *   · 论文按**标题**显示（ckey 小字），可在组间移动 / 移出到"未分配"池；
 *   · 组可增（≤8）/删/上移/下移，标题内联编辑；
 *   · **实时校验**（与服务器同一套规则）→ 问题可点，点了滚到那一组并高亮；
 *   · 「保存」= `PUT /survey/outline`（落盘，`source=user`）；「重新载入」丢弃未保存改动；
 *   · 「按写作要求重生成」= `POST /survey/outline {prompt}`（**1 次模型调用**，按钮上写明）；
 *   · 「按此大纲成文」仍走 `compileWithOutline()`（`#ob-go` 的 disabled 语义给 V66 用）。
 * 全部编辑都在内存里完成（不逐次打服务器），只有"保存/重生成"才发请求。
 */
const OL_MAX_GROUPS = 8;

function _olPapersMap(ctx) {
  const m = new Map();
  // 防御：`papers` 不是数组（门禁假响应里它是数字）时当空处理
  for (const p of (Array.isArray(ctx && ctx.papers) ? ctx.papers : [])) m.set(p.ckey, p);
  return m;
}

function _olLocalValidate(ed, allowedSet) {
  // v1.54.0（D2/D3）：与服务器 validate_outline_detailed 同一套规则——
  // 未知 key / 重复 / 空组 / >8 组 / leads 不在本组。旧版少了"清单外 key"→ 显示"还有 0 处"。
  const probs = [];
  const seen = new Map();
  const groups = ed.groups || [];
  if (!groups.length) probs.push({ group: -1, msg: "大纲没有任何子主题" });
  if (groups.length > OL_MAX_GROUPS) probs.push({ group: -1, msg: `子主题 ${groups.length} 个（上限 ${OL_MAX_GROUPS}）` });
  const hasAllowed = allowedSet && typeof allowedSet.has === "function";
  groups.forEach((g, i) => {
    const title = (g.title || "").trim() || `第 ${i + 1} 组`;
    const keys = g.keys || [];
    if (!keys.length) probs.push({ group: i, msg: `子主题「${title}」没有任何论文` });
    for (const k of keys) {
      if (hasAllowed && !allowedSet.has(k)) {
        probs.push({ group: i, key: k, msg: `子主题「${title}」引用了清单外的 key：${k}` });
      }
      if (seen.has(k)) probs.push({ group: i, key: k, msg: `论文 ${k} 同时出现在「${seen.get(k)}」与「${title}」` });
      else seen.set(k, title);
    }
    for (const k of (g.leads || [])) {
      if (!keys.includes(k)) probs.push({ group: i, key: k, msg: `子主题「${title}」的代表论文 ${k} 不在本组清单内` });
    }
  });
  return probs;
}

async function renderOutline(out, valid, problems, meta) {
  const box = outlineBox();
  if (!box) return;
  box.hidden = false;
  const slug = st.slug || (out || {}).slug || "";
  const stale = !!(meta && meta.stale);
  const cur = (st.slices || []).find((x) => x.slug === slug) || {};
  const curTitle = String(cur.title || slug).replace(" · 学科切片综述", "").replace(" · 我的分类综述", "");

  // 占位阶段就把**按钮行**渲染出来（`#ob-go` 先 disabled）：
  // 实测 V66 在点开面板 0.6 s 内就要读到「按此大纲成文」，而上下文请求可能要几秒；
  // 占位里没有按钮 = 门禁判"没有成文按钮"（真机上表现为"点开面板先空一下"）。
  box.innerHTML = `<div class="ob-head"><b>写作大纲 · ${esc(curTitle)}</b>
      <span class="muted small"><span class="spinner small"></span> 载入论文清单…</span>
      <span class="grow"></span>
      <button id="ob-go" class="primary small"${(valid && !stale) ? "" : " disabled"}
        title="${(valid && !stale) ? "按此大纲成文" : "正在载入论文清单…"}">按此大纲成文</button>
      <button id="ob-close" class="ghost small">收起</button></div>`;
  const _phClose = box.querySelector("#ob-close");
  if (_phClose) _phClose.onclick = () => { box.hidden = true; box.innerHTML = ""; };
  const _phGo = box.querySelector("#ob-go");
  if (_phGo && valid && !stale) _phGo.onclick = () => compileWithOutline(out);
  let ctx = { papers: [], error: "" };
  try {
    ctx = await api.surveyOutlineContext(slug);
  } catch (e) {
    // 上下文拿不到（服务慢/出错）时**仍然把大纲显示出来**（只读编辑仍可用），
    // 否则用户会看到永远停在"载入论文清单…"——P2 第一版就是这样卡住的。
    ctx = { papers: [], error: String(e && e.message || e).slice(0, 120) };
  }
  const papers = _olPapersMap(ctx);
  const ed = {
    narrative: String((out || {}).narrative || ""),
    groups: ((out || {}).groups || []).map((g) => ({
      title: String(g.title || ""),
      keys: [...(g.keys || [])],
      leads: [...(g.leads || [])],
    })),
    scope: (out && out.scope && Array.isArray(out.scope.keys)) ? out.scope : null,
  };
  const orig = JSON.stringify(ed);

  // 允许集合（与服务器同一 scope）：paint 与按钮/问题定位 handler 共用；旧 bug 把 _allowedSet
  // 只定义在 paint 内 → 点击"按此大纲成文"时 goB 报 `_allowedSet is not defined`（错误态不可达）。
  const allowedSetForEdit = () => {
    const _a0 = Array.isArray(ctx && ctx.papers) ? ctx.papers : [];
    const _sc = (ed.scope && Array.isArray(ed.scope.keys) && ed.scope.keys.length) ? ed.scope : null;
    const _al = _sc ? _sc.keys
      : (Array.isArray(ctx && ctx.allowed) && ctx.allowed.length ? ctx.allowed : _a0.map((p) => p.ckey));
    return new Set(_al);
  };

  const paint = () => {
    // 防御：`/survey/outline/context` 被别的路由（如门禁的假响应）挡住时，`papers` 可能是数字/对象
    const _all0 = Array.isArray(ctx && ctx.papers) ? ctx.papers : [];
    const _scope = (ed.scope && Array.isArray(ed.scope.keys) && ed.scope.keys.length) ? ed.scope : null;
    const _allowed = _scope ? _scope.keys
      : (Array.isArray(ctx && ctx.allowed) && ctx.allowed.length ? ctx.allowed : _all0.map((p) => p.ckey));
    const _allowedSet = allowedSetForEdit();
    const _all = _allowed.map((k) => papers.get(k) || { ckey: k, title: k });
    const probs = _olLocalValidate(ed, _allowedSet);
    const serverProbs = (problems || []).map((p) => (typeof p === "string" ? p : (p && p.msg) || "")).filter(Boolean);
    const dirty = JSON.stringify(ed) !== orig;
    // 初次打开：服务端问题必须可见并可阻止成文；用户改动后以本地校验（与服务器同规则）为准。
    const shownProbs = probs.length ? probs : (dirty ? [] : serverProbs.map((m) => ({ group: -1, msg: m })));
    const block = stale || shownProbs.length > 0;
    const assigned = new Set();
    ed.groups.forEach((g) => (g.keys || []).forEach((k) => assigned.add(k)));
    const unassigned = _all.map((p) => p.ckey).filter((k) => !assigned.has(k));
    const label = (k) => {
      const p = papers.get(k);
      return p ? (p.title || k) : k;
    };
    const groupNames = ed.groups.map((g, i) => (g.title || "").trim() || `第 ${i + 1} 组`);
    const scopeLabel = _scope
      ? `范围 ${_scope.count}/${_scope.total} 篇（${_scope.mode === "all" ? "全切片" : "抽样/选定"}）`
      : `整切片 ${_all0.length} 篇`;
    box.innerHTML = `
      <div class="ob-head">
        <b>写作大纲 · ${esc(curTitle)}</b>
        <span class="muted small">${ed.groups.length} 个子主题 · ${assigned.size}/${_all.length} 篇已分配 · ${scopeLabel}
          ${ctx.source === "user" ? "· 上次是手工编辑版" : ""}</span>
        <span class="grow"></span>
        <button id="ob-save" class="small" title="保存到服务器（下次打开仍是这一版）">保存</button>
        <button id="ob-reload" class="ghost small" title="丢弃未保存改动，重新载入服务器上的版本">重新载入</button>
        <button id="ob-go" class="primary small"${block ? " disabled" : ""}
          title="${block ? "大纲还有未处理问题/已过期，已禁用成文" : "按此大纲成文"}">按此大纲成文</button>
        <button id="ob-skip" class="ghost small"${block ? " disabled" : ""}
          title="按当前编辑的大纲直接成文（不再单独保存）">按当前编辑成文</button>
        <button id="ob-close" class="ghost small">收起</button>
      </div>
      ${ctx.error ? `<div class="ob-warn">论文清单载入失败（${esc(ctx.error)}）：仍可改标题/分组与保存，但
        “论文标题”“未分配池”“移动文章”暂时不可用。可点「重新载入」重试。</div>` : ""}
      ${stale ? `<div class="ob-warn">这份大纲已不适用：${esc((meta && meta.reason) || "论文集合已变化")}。请重新点「生成大纲」。</div>` : ""}
      <div class="ob-warn" id="ob-probs"${shownProbs.length ? "" : " hidden"}>
        <b>还有 ${shownProbs.length} 处需要处理</b>（点一条可跳到对应子主题；修好后按钮才会启用）：
        <ul style="margin:4px 0 0 18px">${shownProbs.slice(0, 8).map((p, i) =>
          `<li><a href="#" data-olprob="${i}" style="color:#c53030">${esc(p.msg)}</a></li>`).join("")}</ul>
      </div>
      <div class="row small" style="display:flex;gap:6px;align-items:center;margin:6px 0">
        <b>按写作要求重生成</b>
        <input id="ob-prompt" style="flex:1;min-width:160px"
               placeholder="例如：把评测方法单独成组；按应用场景重新分组">
        <button class="small" id="ob-regen" title="会调用 1 次模型生成一份新大纲">按此要求重生成</button>
      </div>
      <div class="row small" style="display:flex;gap:6px;align-items:center;margin:6px 0">
        <b>未分配论文 · ${unassigned.length} 篇</b>
        <span class="muted small" title="未分配论文不纳入本次综述，不阻断成文；如需纳入可移到组内">（未分配可不纳入，不阻断成文）</span>
        <select id="ob-add-paper" style="flex:1;min-width:160px" ${unassigned.length ? "" : "disabled"}>
          ${unassigned.slice(0, 300).map((k) => `<option value="${esc(k)}">${esc(label(k))}</option>`).join("")}
        </select>
        <select id="ob-add-to" ${ed.groups.length ? "" : "disabled"}>
          ${groupNames.map((n, gi) => `<option value="${gi}">${esc(n)}</option>`).join("")}
        </select>
        <button class="small" id="ob-add-btn"${(unassigned.length && ed.groups.length) ? "" : " disabled"}>加入</button>
      </div>
      <div class="ob-narr" style="margin:8px 0">
        <b>叙事主线</b>
        <textarea class="ob-title" id="ob-narr" rows="4" style="width:100%;margin-top:4px" placeholder="一句话讲清这篇综述的主线（可改）">${esc(ed.narrative)}</textarea>
      </div>
      <div id="ob-groups">
        ${ed.groups.map((g, i) => `
          <div class="ob-group" data-i="${i}" id="ob-g${i}" style="border:1px solid var(--line);border-radius:8px;padding:8px;margin:6px 0">
            <div style="display:flex;gap:6px;align-items:center">
              <span class="muted small">${i + 1}.</span>
              <input class="ob-title" data-olt="${i}" value="${esc(g.title)}" placeholder="子主题标题（可改）"
                     style="flex:1;min-width:120px">
              <span class="muted small">${(g.keys || []).length} 篇</span>
              <button class="ghost small" data-olup="${i}" title="上移"${i === 0 ? " disabled" : ""}>↑</button>
              <button class="ghost small" data-oldown="${i}" title="下移"${i === ed.groups.length - 1 ? " disabled" : ""}>↓</button>
              <button class="danger small" data-oldel="${i}" title="删除这一组（论文回到未分配池）">删除</button>
            </div>
            <div style="margin:6px 0 0 14px">
              ${(g.keys || []).map((k, j) => `
                <div class="row small" style="display:flex;gap:8px;align-items:center;padding:2px 0">
                  <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"
                        title="${esc(k)}">${esc(label(k))} <span class="muted">${esc(k)}</span></span>
                  <select data-olmv="${i}:${j}" title="把这篇文章移到…">
                    <option value="">移到…</option>
                    ${groupNames.map((n, gi) => gi === i ? "" :
                      `<option value="g${gi}">${esc(n)}</option>`).join("")}
                    <option value="out">移出（回未分配池）</option>
                  </select>
                </div>`).join("") || `<div class="muted small">（这一组还没有论文：从下面的未分配池里加）</div>`}
            </div>
          </div>`).join("")}
      </div>
      <div class="row small" style="display:flex;gap:8px;align-items:center;margin:8px 0">
        <button class="ghost small" id="ob-addgroup"${ed.groups.length >= OL_MAX_GROUPS ? " disabled" : ""}>
          新增子主题</button>
        <span class="muted small">最多 ${OL_MAX_GROUPS} 组</span>
      </div>

`;
    bind();
    void probs;
  };

  const bind = () => {
    const save = () => ({ ...(out || {}), narrative: ed.narrative, groups: ed.groups });
    box.querySelectorAll("[data-olt]").forEach((el) => {
      el.oninput = () => { ed.groups[Number(el.dataset.olt)].title = el.value; };
    });
    const narr = box.querySelector("#ob-narr");
    if (narr) narr.oninput = () => { ed.narrative = narr.value; };
    box.querySelectorAll("[data-olup]").forEach((el) => {
      el.onclick = () => {
        const i = Number(el.dataset.olup);
        if (i <= 0) return;
        [ed.groups[i - 1], ed.groups[i]] = [ed.groups[i], ed.groups[i - 1]];
        paint();
      };
    });
    box.querySelectorAll("[data-oldown]").forEach((el) => {
      el.onclick = () => {
        const i = Number(el.dataset.oldown);
        if (i >= ed.groups.length - 1) return;
        [ed.groups[i + 1], ed.groups[i]] = [ed.groups[i], ed.groups[i + 1]];
        paint();
      };
    });
    box.querySelectorAll("[data-oldel]").forEach((el) => {
      el.onclick = () => {
        const i = Number(el.dataset.oldel);
        ed.groups.splice(i, 1);
        paint();
      };
    });
    box.querySelectorAll("[data-olmv]").forEach((el) => {
      el.onchange = () => {
        const [i, j] = el.dataset.olmv.split(":").map(Number);
        const v = el.value;
        if (!v) return;
        const key = ed.groups[i].keys[j];
        ed.groups[i].keys.splice(j, 1);
        ed.groups[i].leads = (ed.groups[i].leads || []).filter((k) => k !== key);
        if (v !== "out") {
          const gi = Number(String(v).replace("g", ""));
          ed.groups[gi].keys.push(key);
        }
        paint();
      };
    });
    const addG = box.querySelector("#ob-addgroup");
    if (addG) addG.onclick = () => {
      if (ed.groups.length >= OL_MAX_GROUPS) return;
      ed.groups.push({ title: `新子主题 ${ed.groups.length + 1}`, keys: [], leads: [] });
      paint();
    };
    const addBtn = box.querySelector("#ob-add-btn");
    if (addBtn) addBtn.onclick = () => {
      const k = box.querySelector("#ob-add-paper")?.value;
      const gi = Number(box.querySelector("#ob-add-to")?.value || 0);
      if (!k || !ed.groups[gi]) return;
      if (!ed.groups[gi].keys.includes(k)) ed.groups[gi].keys.push(k);
      paint();
    };
    const probe = box.querySelector("#ob-probs");
    if (probe && !probe.hidden) {
      probe.querySelectorAll("[data-olprob]").forEach((a) => {
        a.onclick = (ev) => {
          ev.preventDefault();
          const i = Number(a.dataset.olprob);
          const p = _olLocalValidate(ed, allowedSetForEdit())[i];
          const el = p && p.group >= 0 ? box.querySelector(`#ob-g${p.group}`) : null;
          if (el) {
            el.scrollIntoView({ block: "center", behavior: "smooth" });
            el.style.outline = "2px solid #c53030";
            setTimeout(() => { el.style.outline = ""; }, 1600);
          }
        };
      });
    }
    const saveBtn = box.querySelector("#ob-save");
    if (saveBtn) saveBtn.onclick = async () => {
      saveBtn.disabled = true;
      try {
        const r = await api.surveyOutlinePut({ slug, outline: save() });
        st.outlineCache = st.outlineCache || {};
        st.outlineCache[slug] = { slug, outline: r.outline, valid: r.valid,
                                  problems: (r.problems || []).map((p) => p.msg) };
        if (r.valid) {
          toast((r.repairs || []).length ? `大纲已保存（自动修复 ${r.repairs.length} 处）` : "大纲已保存（校验通过）");
          st.outlineCache[slug] = { slug, outline: r.outline, valid: true, problems: [],
                                    scope: r.outline?.scope || ed.scope || null };
          paint();
        } else {
          // 无效稿只归档、不覆盖上一份有效大纲；把服务端问题显示出来，别假装保存成功。
          toast(`未保存为当前大纲：还有 ${(r.problems || []).length} 处问题（已归档）`, false);
          const _ps = (r.problems || []).map((p) => (typeof p === "string" ? p : p.msg || "")).filter(Boolean);
          st.outlineCache[slug] = { slug, outline: r.outline || out, valid: false, problems: _ps,
                                    scope: r.outline?.scope || ed.scope || null };
          renderOutline(r.outline || out, false, _ps, meta);
        }
      } catch (e) { toast("保存失败：" + e.message, false); }
      finally { saveBtn.disabled = false; }
    };
    const reload = box.querySelector("#ob-reload");
    if (reload) reload.onclick = async () => {
      // v1.54.0：旧实现 `renderOutline(out, ...)` 用的是**打开面板时的旧 out** →
      // 保存后点「重新载入」反而把刚保存的内容回退成旧稿（用户侧实测）。这里向服务器重取当前大纲。
      reload.disabled = true;
      try {
        const o = await api.surveyOutlineGet(slug);
        const _o = (o && o.outline) || out;
        const _ps = ((o && o.problems) || problems || []).map((p) =>
          (typeof p === "string" ? p : (p.msg || ""))).filter(Boolean);
        st.outlineCache = st.outlineCache || {};
        st.outlineCache[slug] = { slug, outline: _o, valid: !!(o && o.valid),
                                  problems: _ps, scope: _o.scope || null };
        renderOutline(_o, !!(o && o.valid), (o && o.problems) || problems, meta);
        toast((o && o.valid) ? "已重新载入服务器上的大纲" : "已重新载入（当前大纲未通过校验）", !(o && o.valid) ? false : undefined);
      } catch (e) {
        toast("重新载入失败：" + e.message, false);
      } finally { reload.disabled = false; }
    };
    const regen = box.querySelector("#ob-regen");
    if (regen) regen.onclick = () => {
      const prompt = String(box.querySelector("#ob-prompt")?.value || "").trim();
      if (!confirm("会调用 1 次模型重生成大纲（当前未保存的改动会丢失）。继续？")) return;
      regenerateOutline(prompt);
    };
    const goB = box.querySelector("#ob-go");
    if (goB) goB.onclick = () => {
      const probs = _olLocalValidate(ed, allowedSetForEdit());
      if (probs.length) return toast("大纲未通过校验：请按提示修好再成文", false);
      if (stale) return toast("大纲已过期：论文集合变了，请重新生成大纲", false);
      compileWithOutline(save());
    };
    const skip = box.querySelector("#ob-skip");
    if (skip) skip.onclick = () => {
      const probs = _olLocalValidate(ed, allowedSetForEdit());
      if (probs.length) return toast("大纲未通过校验：请按提示修好再成文", false);
      if (stale) return toast("大纲已过期：论文集合变了，请重新生成大纲", false);
      compileWithOutline(save());
    };
    const close = box.querySelector("#ob-close");
    if (close) close.onclick = () => { box.hidden = true; };
    // 有未保存改动时提示（避免"改了半天没保存"）
    box._olDirty = () => JSON.stringify(ed) !== orig;
  };
  paint();
}

/** 「按写作要求重生成」：`POST /survey/outline {slug, prompt}`（1 次模型调用）。 */
async function regenerateOutline(prompt) {
  if (!st.slug) return;
  const box = outlineBox();
  const _scope = surveyScopeFor(st.slug);
  try {
    const r = await api.surveyOutline({ slug: st.slug, prompt, use_llm: true, scope: _scope });
    const jid = r.job_id;
    const j = await waitJob(jid);
    const res = j.result || {};
    if (res.error || j.error || res.valid === false) return toast(String(res.error || j.error || "大纲未通过校验").slice(0, 160), false);
    toast(`已按你的要求重生成（${(res.outline?.groups || []).length} 个子主题`
      + ((res.repairs || []).length ? `，自动修复 ${res.repairs.length} 处` : "") + "）");
    st.outlineCache = st.outlineCache || {};
    st.outlineCache[st.slug] = { slug: st.slug, outline: res.outline, valid: true,
                                 problems: [], scope: res.outline?.scope || null };
    await renderOutline(res.outline || {}, true, res.problems || [],
                        { stale: false, reason: "" });
    void box;
  } catch (e) { toast("重生成失败：" + e.message, false); }
}

/** V41 门禁探针（v1.18.0，R17-③）：综述页必须出现「我的分类（手动）」与「学科切片」两组，
 *  且旧的四组**仍在**（用户决策 2：旧切片全部保留、标注为旧）。 */
window.__surveyKindProbe = () => {
  const labels = [...document.querySelectorAll("#s-slices .muted.small")]
    .map((e) => (e.textContent || "").trim()).filter(Boolean);
  const slugs = [...document.querySelectorAll("#s-slices .slice")].map((e) => e.dataset.slug || "");
  return {
    groups: labels,
    slices: slugs.length,
    colSlices: slugs.filter((x) => x.startsWith("col--")).length,
    taxSlices: slugs.filter((x) => x.startsWith("tax__")).length,
    oldSlices: slugs.filter((x) => /^(dom|sub|theme|topic)--/.test(x)).length,
    outlineBtn: !!document.getElementById("s-outline"),
    outlineBox: !!document.getElementById("s-outline-box"),
    // V45（v1.19.0，R18-③）：综述页**只剩两组**，且旧切片一条都不在
    groupCount: document.querySelectorAll("#s-slices .slice-group").length,
    groupLabels: [...document.querySelectorAll("#s-slices .slice-group .glabel")]
      .map((e) => (e.textContent || "").trim()),
    legacyText: /（旧）|主题聚类|跨域主题|领域总览|领域细分/.test(document.body.innerText || ""),
  };
};

/** v1.28.0（R27-⑧）：**防连点**。旧实现没有 busy 保护：连点两次 = 两个编译任务并发跑，
 *  双倍花钱，还会在同一分钟写出版本 #N 与 #N+1（用户看到"两个几乎一样的版本"）。
 *  服务端同样会拒（大纲校验），但这里挡在最前面。 */
let _compileBusy = false;

function reopenOutline(cur) {
  if (!cur || !cur.outline) return;
  st.outlineCache = st.outlineCache || {};
  st.outlineCache[st.slug] = cur;
  renderOutline(cur.outline, cur.valid, cur.problems || [],
                { stale: !!cur.stale, reason: cur.stale_reason || "" });
}

function _metaNote(html, actionBtn) {
  const m = $("#s-meta");
  if (!m) return;
  m.classList.toggle("is-error", /失败|错误/.test(String(html || "")));
  m.innerHTML = html;
  const b = m.querySelector("#s-fix-outline");
  if (b) {
    b.onclick = actionBtn || (async () => {
      try {
        const o = await api.surveyOutlineGet(st.slug);
        if (o && o.outline) {
          st.outlineCache = st.outlineCache || {};
          st.outlineCache[st.slug] = o;
          renderOutline(o.outline, o.valid, o.problems || [],
                        { stale: !!o.stale, reason: o.stale_reason || "" });
        } else {
          toast("还没有大纲：请先点「生成大纲」", false);
        }
      } catch (e) { toast("打开大纲失败：" + (e.message || e), false); }
    });
  }
}

async function compileWithOutline(outline) {
  // v1.28.0（R27-⑧）：门禁探针；v1.54.0：预检错误/进度/可操作恢复。
  const _probe = (window.__compileProbe = window.__compileProbe || { calls: 0, blocked: 0 });
  if (!st.slug) return;
  if (_compileBusy) { _probe.blocked += 1; return toast("正在成文中，别重复点", false); }
  _probe.calls += 1;
  _compileBusy = true;
  const goBtns = ["ob-go", "ob-skip"].map((id) => document.getElementById(id)).filter(Boolean);
  goBtns.forEach((b) => { b.disabled = true; });
  _metaNote(`<span class="spinner"></span> 按大纲成文中…`);
  let opened = false;
  try {
    _probe.stage = "submitting";
    const r = await api.surveyCompile({ slug: st.slug, mode: "full", use_llm: true,
                                        outline });
    if (r && r.error) {
      const ps = (r.problems || []).map((p) => (typeof p === "string" ? p : (p && p.error) || "")).filter(Boolean);
      const msg = String(r.error);
      _metaNote(`<span style="color:#c53030">成文失败：${esc(msg.slice(0, 600))}</span>`
        + (ps.length ? `<div class="muted small" style="margin-top:2px">${esc(ps.slice(0, 3).join("；"))}</div>` : "")
        + ` <button id="s-fix-outline" class="small" style="margin-left:6px">打开大纲修复</button>`);
      toast(msg.slice(0, 160), false);
      return;
    }
    _probe.stage = "submitted";
    _probe.job = r.job_id;
    const j = await waitJob(r.job_id, (jj) => {
      const msg = jj.progress_msg || (Array.isArray(jj.progress) && jj.progress.length ? jj.progress[jj.progress.length - 1].msg : "")
        || "按大纲成文中…";
      _metaNote(`<span class="spinner"></span> ${esc(msg)} <span class="muted small">（关掉页面也会继续）</span>`);
    });
    const res = j.result || {};
    if (res.error || j.error) {
      const msg = String(res.error || j.error || "未知错误");
      _metaNote(`<span style="color:#c53030">成文失败：${esc(msg.slice(0, 600))}</span>`
        + ` <button id="s-fix-outline" class="small" style="margin-left:6px">打开大纲修复</button>`);
      return toast(msg.slice(0, 160), false);
    }
    toast(`已按大纲生成 ${res.run?.run_id}（引用 ${res.metrics?.citations ?? 0}，违规 ${res.metrics?.out_of_whitelist ?? 0}`
      + (res.outline_repairs ? `，自动修复 ${res.outline_repairs} 处大纲问题` : "") + "）");
    await select(st.slug);
  } catch (e) {
    const data = (e && e.data) || {};
    const ps = (data.problems || []).map((p) => (typeof p === "string" ? p : (p && p.error) || "")).filter(Boolean);
    const msg = String(e.message || e);
    _metaNote(`<span style="color:#c53030">成文失败：${esc(msg.slice(0, 600))}</span>`
      + (ps.length ? `<div class="muted small" style="margin-top:2px">${esc(ps.slice(0, 3).join("；"))}</div>` : "")
      + ` <button id="s-fix-outline" class="small" style="margin-left:6px">打开大纲修复</button>`);
    toast("成文失败：" + msg.slice(0, 160), false);
  } finally {
    _compileBusy = false;
    // 失败时不要无条件把按钮恢复为可点：重新读一次大纲校验状态再决定。
    try {
      const o = await api.surveyOutlineGet(st.slug);
      st.outlineCache = st.outlineCache || {};
      st.outlineCache[st.slug] = o && o.outline ? o : null;
    } catch (e) { /* ignore */ }
    goBtns.forEach((b) => { if (b) b.disabled = false; });
    void opened;
  }
}

$("#s-compile").onclick = async () => {
  if (!st.slug) return;
  if (window.__llmBlock && window.__llmBlock("survey_compile", "综述编译")) return;
  const btn = $("#s-compile");
  if (btn.disabled) return;
  btn.disabled = true;
  const old = btn.textContent;
  // v1.53.7：「生成新版本」与「按此大纲成文」统一契约——当前大纲有效且未过期 → 走 outline。
  // v1.54.0（D2/D3）：无效/过期大纲不再静默绕过（那会跑 4 分钟无子主题自动骨架）：
  //   默认打开大纲修复；用户明确确认后才允许"不使用大纲"生成自动骨架（结果标注"未使用大纲"）。
  const _curOl = (st.outlineCache || {})[st.slug];
  if (_curOl && _curOl.outline && _curOl.valid !== false && !_curOl.stale) {
    btn.disabled = false; btn.textContent = old;
    return compileWithOutline(_curOl.outline);
  }
  if (_curOl && _curOl.outline && (_curOl.valid === false || _curOl.stale)) {
    const why = _curOl.stale
      ? `大纲已过期：${(_curOl.stale_reason || "论文集合已变化")}`
      : `大纲未通过校验：${(((_curOl.problems || []).map((p) => (typeof p === "string" ? p : p.msg || ""))).filter(Boolean).slice(0, 2).join("；")) || "存在未处理问题"}`;
    const okAuto = confirm(`${why}

建议先点「生成大纲」或打开大纲修复。
是否仍然不使用大纲，直接生成"自动骨架版本"？（没有子主题节；大切片可能要数分钟）`);
    if (!okAuto) {
      btn.disabled = false; btn.textContent = old;
      reopenOutline(_curOl);
      return;
    }
    toast("本次不使用大纲，将生成自动骨架版本；建议之后生成有效大纲再按大纲成文", false);
  }
  btn.textContent = "编译中…";
  _metaNote(`<span class="spinner"></span> 编译中…（不使用大纲，将生成自动骨架版本；关掉页面也会继续）`);
  try {
    const { job_id } = await api.surveyCompile({ slug: st.slug, mode: "full", use_llm: true });
    const j = await waitJob(job_id, (jj) => {
      const msg = jj.progress_msg || (Array.isArray(jj.progress) && jj.progress.length ? jj.progress[jj.progress.length - 1].msg : "")
        || "编译中…";
      _metaNote(`<span class="spinner"></span> ${esc(msg)} <span class="muted small">（关掉页面也会继续）</span>`);
    });
    const r = j.result || {};
    if (r.error) return toast(r.error, false);
    const auto = (r.info && r.info.outline_used === false);
    toast(`已生成 ${r.run?.run_id}（引用 ${r.metrics?.citations ?? 0}，违规 ${r.metrics?.out_of_whitelist ?? 0}）`
      + (auto ? " · 自动骨架（未使用大纲）" : ""));
    select(st.slug);
  } catch (e) { toast("编译失败：" + e.message, false); }
  finally { btn.disabled = false; btn.textContent = old; }
};

$("#s-cand").onclick = () => busyRun($("#s-cand"), "生成中…", async () => {
  if (!st.slug) return;
  $("#s-meta").innerHTML = `<span class="spinner"></span> 生成 2 个候选…（约 40–120 秒）`;
  try {
    const { job_id } = await api.surveyCompile({ slug: st.slug, mode: "candidate", candidates: 2, use_llm: true });
    const j = await waitJob(job_id);
    const cands = (j.result || {}).candidates || [];
    if (!cands.length) return toast("候选生成失败", false);
    const rows = cands.map((c) => {
      const m = c.metrics || {};
      return `<tr><td>${esc(vLabel(c))}</td><td>${esc(modelLabel(c.model))}</td>
        <td>${m.citations ?? "—"}</td><td>${((m.unanchored_ratio ?? 0) * 100).toFixed(1)}%</td>
        <td>${m.out_of_whitelist ?? 0}</td><td>${m.score ?? "—"}</td>
        <td><button class="small" data-pick="${esc(c.run_id)}">选用这个</button></td></tr>`;
    }).join("");
    $("#s-diff").hidden = false;
    $("#s-diff").innerHTML = `<b>候选对比</b>
      <table class="tbl"><tr><th>版本</th><th>模型</th><th>引用</th><th>未锚定</th><th>违规</th><th>score</th><th></th></tr>
      ${rows}</table>`;
    $("#s-diff").querySelectorAll("[data-pick]").forEach((b) => {
      b.onclick = async () => {
        await api.surveyChoose(b.dataset.pick);
        toast("已选用");
        select(st.slug);
      };
    });
    await loadRuns();
  } catch (e) { toast("候选失败：" + e.message, false); }
});

$("#s-propose").onclick = () => busyRun($("#s-propose"), "提案中…", async () => {
  if (!st.slug) return;
  toast("正在生成增量提案…（约 20–60 秒）");
  try {
    const { job_id } = await api.surveyPropose(st.slug);
    const j = await waitJob(job_id);
    const r = j.result || {};
    if (r.error) return toast(r.error, false);
    toast(`新增文献 ${(r.new_papers || []).length} 篇，提案 ${(r.proposals || []).length} 条`);
    loadProposals();
  } catch (e) { toast("提案失败：" + e.message, false); }
});

// v1.22.0（R21-④）：清理过渡版本——保留最近 5 版 + 置顶 ≤4 版，其余**直接删除**（不留副本）。
// 这个按钮之前**没有处理函数**（点了没反应），本轮补上；删前必须让人看清要删几版。
// 第四十八轮 P1-6（扫描 C-03）：**先 dry-run 拿服务端影响清单，再二次确认，最后带 confirm 调**。
// 旧实现是前端自己算受害版本 + 一次 confirm 直接删——判据在服务端（pin/chosen/大纲/文件是否存在），
// 前端算的清单可能与实际删除不一致；而且不可恢复操作不该只有一层点击。
/** 清理过渡版本（工具条「更多」与版本下拉共用，v1.23.0 R22-③）。 */
async function runCleanup() {
  if (!st.slug) return toast("先选一个切片", false);
  const keep = 5;
  // ① dry-run：只问服务端"会删什么"，不动文件、不写库
  let plan;
  try {
    plan = await api.surveyCleanup(st.slug, keep, { dryRun: true });
  } catch (e) { return toast("清理预演失败：" + e.message, false); }
  if (plan && plan.ok === false) return toast(plan.error || "清理预演失败", false);
  const victims = (plan && plan.would_remove) || [];
  if (!victims.length) {
    return toast(`当前 ${(plan && plan.before) || st.runs.length} 版，无需清理`
      + `（保留最近 ${keep} 版 + 置顶/当前版本）`);
  }
  const fmtSize = (n) => {
    const b = Number(n) || 0;
    return b >= 1048576 ? (b / 1048576).toFixed(2) + " MB" : (b / 1024).toFixed(1) + " KB";
  };
  const lines = victims.map((v) => {
    const tags = [v.pinned ? "置顶" : "", v.chosen ? "当前选用" : ""].filter(Boolean);
    return `· ${v.run_id}${tags.length ? "（" + tags.join(" / ") + "）" : ""}`
      + ` · ${v.created_at || ""} · ${fmtSize(v.size_bytes)}`;
  });
  // ② 二次确认（含不可恢复提示 + 服务端清单）
  const ok = window.confirm(
    `将删除 ${victims.length} 个旧版本（保留最近 ${keep} 版 + 置顶/当前版本），`
    + `合计 ${fmtSize(plan.total_bytes)}：\n` + lines.join("\n")
    + "\n\n⚠️ 删除后正文与清单**直接从磁盘移除，不进回收站、不留副本，无法恢复**。继续？");
  if (!ok) return;
  // ③ 带 confirm 真删（服务端会在删除前写 data/audit/survey_deletions.jsonl）
  try {
    const d = await api.surveyCleanup(st.slug, keep, { confirm: true });
    if (d && d.ok === false) return toast(d.error || "清理失败", false);
    toast(`已删除 ${(d.removed || []).length} 个旧版本，保留 ${(d.kept || []).length} 个`
      + (d.failed && d.failed.length ? `（${d.failed.length} 个失败）` : ""));
    select(st.slug);
  } catch (e) { toast("清理失败：" + e.message, false); }
}

/** 对比最近两版（工具条「更多」与版本下拉共用）。 */
async function runCompare() {
  if (st.runs.length < 2) return toast("至少需要两个版本", false);
  const a = st.runs[1].run_id, b = st.runs[0].run_id;
  try {
    const d = await api.surveyDiff(a, b);
    const box = $("#s-diff");
    box.hidden = false;
    const secs = d.diff || [];
    const added = secs.reduce((n, x) => n + (x.added || 0), 0);
    const removed = secs.reduce((n, x) => n + (x.removed || 0), 0);
    const changed = secs.filter((x) => (x.added || 0) + (x.removed || 0) > 0);
    let onlyChanges = false;
    const render = () => {
      const rows = (onlyChanges ? changed : secs).map((sec) => {
        const body = (sec.diff || []).map((line) => {
          const cls = line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "";
          if (onlyChanges && !cls) return "";
          return `<div class="dl ${cls}">${esc(line)}</div>`;
        }).join("");
        return `<section class="dsec">
          <h4>${esc(sec.section)} <span class="muted small">+${sec.added || 0} −${sec.removed || 0}</span></h4>
          <div class="dcmp">${body || '<div class="muted small">（本节无变化）</div>'}</div>
        </section>`;
      }).join("");
      box.innerHTML = `
        <div class="dhead">
          <b>版本对比</b>
          <span class="chip">旧 ${esc(a)}</span><span class="chip">新 ${esc(b)}</span>
          <span class="muted small">新增 ${added} 行 · 删除 ${removed} 行 · 变动小节 ${changed.length}/${secs.length}</span>
          <span class="grow"></span>
          <label class="muted small"><input type="checkbox" id="d-only" ${onlyChanges ? "checked" : ""}> 仅看变化</label>
          <button class="small ghost" id="d-close">收起</button>
        </div>
        <div class="dlegend"><span class="dl add">＋ 新增</span><span class="dl del">－ 删除</span>
          <span class="muted small">（行级 diff，未改动行以灰色显示）</span></div>
        ${rows || '<div class="empty">两个版本没有差异</div>'}`;
      const only = box.querySelector("#d-only");
      if (only) only.onchange = () => { onlyChanges = only.checked; render(); };
      const close = box.querySelector("#d-close");
      if (close) close.onclick = () => { box.hidden = true; box.innerHTML = ""; };
    };
    render();
  } catch (e) { toast("对比失败：" + e.message, false); }
}

// 第四十四轮 D3：清理过期提案（保留最近 1 条审计）
document.addEventListener("click", async (ev) => {
  const b = ev.target && ev.target.closest && ev.target.closest("#s-purge-stale");
  if (!b || !st.slug) return;
  ev.preventDefault();
  b.disabled = true;
  try {
    const r = await api.surveyPurgeProposals(st.slug);
    toast(`已清理 ${r.removed || 0} 条过期提案`);
    await select(st.slug, true);
  } catch (e) { toast("清理失败：" + e.message, false); }
  finally { b.disabled = false; }
});

// ---------------------------------------------------------------- 工具条「更多 ▾」（v1.23.0，R22-③）
// 低频/实验动作收进下拉：按钮数量与上下文对齐，能力不丢。
function openMore() {
  let menu = $("#s-more-menu"), btn = $("#s-more");
  if (!menu || !btn) return;
  // 第四十四轮 D4：**菜单必须按按钮位置定位**。
  // 事故现场（用户反馈⑤）："更多"下拉完全被遮挡、看不到功能——
  // `.menu{position:fixed}` 但旧代码只 `hidden=false`，**从没设 top/left**，
  // 于是它按静态位置渲染（在工具栏下方被内容层盖住）。
  // 现在：①portal 到 body（避开任何祖先的 overflow 裁剪）；②按按钮 rect 定位；
  // ③下方空间不足就向上翻；④视口边缘夹紧；⑤滚动/缩放时自动收起。
  if (menu.parentElement !== document.body) document.body.appendChild(menu);
  menu.hidden = false;
  menu.style.zIndex = "300";
  const r = btn.getBoundingClientRect();
  const mw = Math.max(172, menu.offsetWidth || 172);
  const mh = Math.max(80, menu.offsetHeight || 160);
  let left = Math.min(window.innerWidth - mw - 8, Math.max(8, r.right - mw));
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 8 && r.top - mh - 6 > 8) top = r.top - mh - 6;   // 向上翻
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
  btn.setAttribute("aria-expanded", "true");
  window.__surveyMoreBound = window.__surveyMoreBound || (() => {
    const off = () => closeMore();
    window.addEventListener("scroll", off, true);
    window.addEventListener("resize", off);
    return true;
  })();
}
function closeMore() {
  const menu = $("#s-more-menu"), btn = $("#s-more");
  if (!menu || !btn) return;
  menu.hidden = true;
  btn.setAttribute("aria-expanded", "false");
}
{
  const btn = $("#s-more");
  if (btn) {
    btn.onclick = (ev) => {
      ev.stopPropagation();
      const menu = $("#s-more-menu");
      if (menu && menu.hidden) openMore(); else closeMore();
    };
  }
  document.addEventListener("click", (ev) => {
    const wrap = document.querySelector(".more-wrap");
    if (wrap && !wrap.contains(ev.target)) closeMore();
  });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeMore(); });
  // 菜单里的动作点完就收起（否则会挂在页面上挡内容）
  ["#s-propose", "#s-cand", "#s-info-toggle"].forEach((sel) => {
    const b = document.querySelector(sel);
    if (b) b.addEventListener("click", () => setTimeout(closeMore, 120));
  });
}

// v1.22.0（R21-④）：版本列表的通用关闭方式（点空白处、按 Esc）——列表不是模态，但必须能顺手关掉。
document.addEventListener("click", () => closePicker());
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closePicker(); });
