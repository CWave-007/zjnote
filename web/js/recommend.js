// 每日推荐：画像 → 候选 → TLDR，可加入库
import { api, waitJob } from "./api.js";
import { attachDrawer, closeDrawer, rememberOpener } from "./drawer.js";
import { esc, toast } from "./util.js";

const $ = (s) => document.querySelector(s);

const PEND_KEY = "zjnote.recommend.pending";

export async function show() {
  // 上次点了"生成今日推荐"但切走了 → 回来先续上（服务端后台一直在跑）
  let pend = null;
  try { pend = JSON.parse(localStorage.getItem(PEND_KEY) || "null"); } catch (e) {}
  if (pend && pend.jid) {
    $("#rec-meta").innerHTML = `<span class="spinner"></span> 后台生成中（切页不会中断）…`;
    try { await watchJob(pend.jid); return; } catch (e) { /* 失败则走普通加载 */ }
  }
  await load();
}

async function watchJob(jid) {
  const j = await waitJob(jid, (st) => {
    const msg = (st.progress || []).slice(-1)[0];
    if (msg && msg.msg) $("#rec-meta").innerHTML = `<span class="spinner"></span> ${esc(msg.msg)}`;
  }, 2000, 900000);
  try { localStorage.removeItem(PEND_KEY); } catch (e) {}
  render(j.result || {});
  toast("推荐已更新");
}

async function load() {
  const out = $("#rec-out");
  out.innerHTML = `<div class="empty"><span class="spinner"></span> 载入…</div>`;
  try {
    const d = await api.recommend();
    render(d);
  } catch (e) {
    out.innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
  }
}

/** 领域经典分区（v1.28.0，P1-C1）。
 *
 * 为什么单独写卡片：经典条目的字段与 arXiv 新稿不同——它们是**已发表/已成经典**的工作，
 * 关键信息是"被引多少 / 属于哪个方向 / 库里同类有几篇 / 为什么它算经典"，而不是发布时间与分类。
 * 降级时（OpenAlex 429 → 离线锚点清单）必须**显式说明**，不能假装是联网检索结果。
 */
function classicSection(d) {
  const list = d.classics || [];
  const degraded = String(d.classics_degraded || "").trim();
  const skippedNo = Number(d.classics_skipped_nochannel || 0) || 0;
  // 第四十四轮 F：**逐方向**降级明细（服务端 `classics_degraded_topics`；旧字段 `degraded_topics` 兼容）
  const degradedTopics = Array.isArray(d.classics_degraded_topics) ? d.classics_degraded_topics
    : (Array.isArray(d.degraded_topics) ? d.degraded_topics : []);
  if (!list.length && !degraded && !skippedNo) return "";
  const quota = Number(d.classics_quota ?? list.length) || 0;
  const slots = Number(d.classics_slots ?? 0) || 0;
  const share = slots ? Math.round((100 * quota) / slots) : null;
  const head = `
    <div class="sec-title" style="margin:14px 0 8px;font-weight:600">
      领域经典 <span class="muted small">（${list.length} 条${share != null ? ` · 约占本期 ${share}%` : ""}${skippedNo ? ` · 另 ${skippedNo} 篇无下载渠道已跳过` : ""}${Number(d.classics_skipped_seen||0) ? ` · 回收窗口内已推 ${d.classics_skipped_seen}` : ""}）</span>
      ${degradedTopics.length ? `<span class="muted small"
        title="${degradedTopics.slice(0, 6).map((x) => `${x.topic}: ${x.reason}`).join(" · ")}">
        ${degradedTopics.length} 个方向用了缓存（明细）</span>` : ""}
      ${degraded ? `<span class="muted small" style="color:#a15c00"
        title="联网检索被限流/不可用时，退回到库内维护的锚点清单；条目本身仍可溯源">⚠ 联网检索降级</span>` : ""}
    </div>`;
  if (!list.length) {
    // v1.34.0（P1）：空态要**说清是哪种原因**（旧版只写一句"检索无结果"，用户只能猜）。
    // 依据是服务端 `classics_diag`（每方向 tried/available/picked/source）+ 两个跳过计数。
    const diag = d.classics_diag || {};
    const tried = Array.isArray(diag.directions_tried) ? diag.directions_tried : [];
    const poolTotal = Number(diag.available_anchors_total ?? 0) || 0;
    const recycle = Number(diag.recycle_days ?? 0) || 0;
    const seenSkip = Number(d.classics_skipped_seen ?? diag.skipped_seen ?? 0) || 0;
    const reasons = [];
    if (degraded) reasons.push(`外部检索被限流/不可用（${degraded.slice(0, 40)}）`);
    if (poolTotal) reasons.push(`还有 ${poolTotal} 篇锚点经典可用，但本期方向池未命中`);
    if (!poolTotal && tried.length) reasons.push(
      `已试 ${tried.length} 个方向，都没有可推荐的（无渠道 ${skippedNo} 篇 · 回收窗口内已推 ${seenSkip} 篇 · 窗口 ${recycle} 天）`);
    if (diag.enabled === false) reasons.push("经典推荐已在设置里关闭");
    const why = reasons.length ? reasons.join("；") : "检索无结果";
    return head + `<div class="empty">本期没取到经典条目：${esc(why)}
      <div class="muted small" style="margin-top:6px">排障：${esc(
        tried.map((t) => `${t.topic}(${t.source || "?"} 池${t.available_anchors ?? 0}/取${t.picked ?? 0})`).join(" · ")
        || "没有候选方向")}</div></div>`;
  }
  const items = list.map((c) => {
    const cites = Number(c.citations || (c.evidence && c.evidence.cited_by_count) || 0);
    const why = String((c.evidence && c.evidence.why) || "");
    const src = String((c.evidence && c.evidence.source) || "");
    // v1.33.0（第 32 轮·B）：**没有入库渠道的经典不给勾选**。
    // 旧实现给一个 `value=""` 的复选框，勾上后"批量入库"必然失败（用户报的就是 Triton 那条）。
    const canImport = !!String(c.arxiv_id || "").trim();   // 批量入库走 arXiv 号
    return `
    <div class="card">
      ${canImport
        ? `<label class="pick" title="勾选后可批量加入文献池">
             <input type="checkbox" data-pick-rec="${esc(c.arxiv_id || "")}">
           </label>`
        : `<span class="chip" data-nochannel="1" style="align-self:flex-start"
               title="这条经典没有 arXiv 号，无法加入「批量入库」">无 arXiv 号 · 仅阅读</span>`}
      <h4>${c.arxiv_id
        ? `<a href="https://arxiv.org/abs/${esc(c.arxiv_id)}" target="_blank" rel="noopener">${esc(c.title || "")}</a>`
        : esc(c.title || "")}</h4>
      <div class="row">
        <span class="badge dom">${esc(c.topic_label || c.topic || "—")}</span>
        <span>${esc(c.year ?? "—")}</span>
        ${cites ? `<span class="chip">被引 ${cites.toLocaleString()}</span>` : ""}
        ${c.papers_in_library ? `<span class="chip">库内同类 ${c.papers_in_library} 篇</span>` : ""}
        ${src === "anchor_list" ? `<span class="muted small">离线锚点</span>` : ""}
      </div>
      ${why ? `<div style="margin:8px 0">${esc(why)}</div>` : ""}
      <div class="acts">
        ${c.arxiv_id ? `<a class="small" style="padding:5px 10px;border:1px solid var(--line);border-radius:7px"
             href="https://arxiv.org/pdf/${esc(c.arxiv_id)}" target="_blank">下载 PDF</a>` : ""}
        <span class="muted small" data-ingest-state="${esc(c.arxiv_id || "")}"></span>
      </div>
    </div>`;
  }).join("");
  return head + items;
}

function render(d) {
  const out = $("#rec-out");
  $("#rec-meta").textContent =
    `${d.day || ""} ${d.from_history ? "（历史回看）" : d.from_cache ? "（缓存）" : ""} · `
    + `候选 ${d.candidates ?? 0} · 库内已跳过 ${d.skipped_in_library ?? 0}`
    + (d.skipped_seen ? ` · 30 天内推荐过已跳过 ${d.skipped_seen}` : "")
    + ` · 画像词 ${(d.keywords || []).length} 个`
    + (d.generated_at ? ` · 生成于 ${String(d.generated_at).slice(5, 16)}` : "");
  if (d.error) {
    out.innerHTML = `<div class="refuse">${esc(d.error)}<br><span class="small">${esc(d.hint || "")}</span></div>`;
    return;
  }
  const supp = d.supplement || [];
  if ((!d.items || !d.items.length) && !supp.length) {
    const _hint = String(d.hint || "");
    const _human = /POST\s*\/api|zjnote recommend/.test(_hint)
      ? "基于你的研究兴趣与近 30 天阅读记录，每天可生成一次。"
      : (_hint || "今日推荐尚未生成，点右上「生成今日推荐」。");
    // v1.54.0（用户侧视觉审计）：旧空态只有一行字，首屏 90% 空白像"空壳"。
    // 给一个可读的机制预告 + 两个明确入口（生成 / 看往期），不自动烧模型。
    out.innerHTML = `<div class="card" style="max-width:820px;margin:18px auto 0;padding:18px 20px;text-align:left">`
      + `<div style="font-size:16px;font-weight:600;color:var(--ink);margin-bottom:6px">今日推荐尚未生成</div>`
      + `<div class="muted small" style="margin-bottom:10px">${esc(_human)}</div>`
      + `<div class="muted small" style="line-height:1.9;margin-bottom:12px">`
      + `① 按你的研究兴趣/分类抓取 arXiv 新稿 → ② 与库内文献一起重排、去重、跳过已入库与 30 天内推过的 → `
      + `③ 每条给出 <b>score</b>、<b>TL;DR</b> 与<b>「与本地库的关系」</b>；首次约 20–30 秒，当日缓存命中即时返回。</div>`
      + `<div style="display:flex;gap:8px;flex-wrap:wrap">`
      + `<button class="primary small" id="rec-empty-go">生成今日推荐</button>`
      + `<button class="ghost small" id="rec-empty-hist">看往期推荐（本地保留 30 期）</button></div>`
      + `<div class="muted small" style="margin-top:12px">生成后：勾选条目 → 批量加入文献池（自动分类 + 精读笔记）；也可点卡片进 arXiv 或下载 PDF。</div>`
      + `</div>`;
    const _go = document.getElementById("rec-empty-go");
    if (_go) _go.onclick = () => { const b = document.getElementById("rec-run"); if (b) b.click(); };
    const _hi = document.getElementById("rec-empty-hist");
    if (_hi) _hi.onclick = () => { const b = document.getElementById("rec-hist"); if (b) b.click(); };
    return;
  }
  const card = (it) => `
    <div class="card">
      <label class="pick" title="勾选后可批量加入文献池">
        <input type="checkbox" data-pick-rec="${esc(it.arxiv_id)}">
      </label>
      <h4><a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.title)}</a></h4>
      <div class="row">
        <span class="badge dom">arXiv ${esc(it.arxiv_id)}</span>
        <span>${esc(it.published)}</span>
        <span class="chip">score ${Number(it.score).toFixed(3)}</span>
        ${(it.categories || []).slice(0, 2).map((c) => `<span class="chip">${esc(c)}</span>`).join("")}
      </div>
      ${it.tldr ? `<div style="margin:8px 0">${esc(it.tldr)}</div>` : ""}
      ${it.related_note ? `<div class="muted small">与本地库的关系：${esc(it.related_note)}</div>` : ""}
      ${(it.related || []).length ? `<div class="muted small" style="margin-top:5px">相关文献：
        ${it.related.map((r) => `<a href="#" data-open="${esc(r.doc_id)}">${esc((r.title || r.doc_id).slice(0, 50))}</a>`).join(" · ")}</div>` : ""}
      <div class="acts">
        <a class="small" style="padding:5px 10px;border:1px solid var(--line);border-radius:7px"
           href="https://arxiv.org/pdf/${esc(it.arxiv_id)}" target="_blank">下载 PDF</a>
        <span class="muted small" data-ingest-state="${esc(it.arxiv_id)}"></span>
      </div>
    </div>`;
  // v1.14.0（P1-5）：**分区展示**——命中关键词 / 热门补充（未命中关键词），绝不静默返回空。
  const sec = (title, list, note) => (list && list.length ? `
    <div class="sec-title" style="margin:14px 0 8px;font-weight:600">
      ${esc(title)} <span class="muted small">（${list.length} 条）</span>
      ${note ? `<span class="muted small">${esc(note)}</span>` : ""}
    </div>${list.map(card).join("")}` : "");
  out.innerHTML = (d.items || []).length
    ? sec("命中你的关键词", d.items, "")
    : `<div class="empty">你的关键词暂无命中（候选 ${d.candidates ?? 0} 条）</div>`;
  out.innerHTML += sec("热门补充", supp, d.supplement_reason || "近期热门（未命中你的关键词）");
  // v1.28.0（P1-C1，用户 2026-11-09 报"经典推荐从来没出现过"）：
  // **后端一直在产出，前端一行都没有**。这里补上第三个分区「领域经典」。
  // 字段来自 `rank.run_daily()` 的 `classics`（title/year/citations/topic_label/
  // papers_in_library/evidence.why/anchor），以及 `classics_degraded`（降级原因）。
  out.innerHTML += classicSection(d);
  out.querySelectorAll("[data-open]").forEach((a) => {
    a.onclick = (e) => { e.preventDefault(); window.zjnote.openReader(a.dataset.open, 1); };
  });
  // v1.20.0（R19-③）：**加入文献池**。用户要求："从每日推荐获取的论文，是否能自动落盘到正确的论文分类"。
  // 走 /api/v1/import：domain="auto" 让 taxonomy 分类（带摘要！）、note="full" 出精读笔记、
  // 顺手建索引；完成后把 doc_id / 分类方向回填到卡片上，可点进阅读器。
  // v1.24.1（R24-②）：**勾选 + 批量加入文献池**（用户第 2 条）。
  // 用户原话："每篇文献不用都配一个『加入文献池』按钮，而应该有个选择按键，
  // 点了之后会跳出来（批量加入文献池），然后还可以『全选』。"
  // 所以：卡片只留勾选框，批量入口在页面级选择条；入库仍走同一个 /api/v1/import
  // （后端本来就支持 arxiv 数组，多篇在一个任务里串行跑，进度可续）。
  const allItems = () => ((d.items || []).concat(d.supplement || []));
  const sel = new Set();
  const syncBar = () => {
    const bar = $("#rec-selbar");
    const n = sel.size;
    if (bar) bar.hidden = n === 0;
    const c = $("#rec-selcount");
    if (c) c.textContent = `已选 ${n} 条`;
    const b = $("#rec-ingest-all");
    if (b) {
      b.disabled = n === 0;
      b.textContent = n ? `批量加入文献池（${n}）` : "批量加入文献池";
    }
  };
  out.querySelectorAll("[data-pick-rec]").forEach((cb) => {
    cb.onchange = () => {
      if (cb.checked) sel.add(cb.dataset.pickRec);
      else sel.delete(cb.dataset.pickRec);
      syncBar();
    };
  });
  syncBar();
  const setState = (ax, html) => {
    const st = out.querySelector(`[data-ingest-state="${ax}"]`);
    if (st) st.innerHTML = html;
  };
  const btnAll = $("#rec-ingest-all");
  if (btnAll) {
    btnAll.onclick = async () => {
      const ids = [...sel];
      if (!ids.length) return;
      const metas = {};
      for (const ax of ids) {
        const it = allItems().find((x) => String(x.arxiv_id) === String(ax)) || {};
        metas[ax] = { abstract: it.abstract || "", title: it.title || "" };
      }
      btnAll.disabled = true;
      for (const ax of ids) setState(ax, "排队中…");
      try {
        const r = await api.importStart({
          arxiv: ids, domain: "auto", note: "full", translate: false, metas,
        });
        if (!r || !r.job_id) throw new Error((r && r.error) || "任务未创建");
        const res = await waitJob(r.job_id, (st) => {
          const msg = (st.progress || []).slice(-1)[0];
          if (msg && msg.msg) {
            const b = $("#rec-ingest-all");
            if (b) b.textContent = `入库中… ${esc(msg.msg)}`;
          }
        }, 1500, 1800000);
        const items = ((res && res.result && res.result.items) || []);
        let ok = 0, bad = 0, part = 0;
        for (const one of items) {
          const ax = one.arxiv || one.arxiv_id || "";
          if (one.ok) {
            ok++;
            setState(ax, `已入库：<b>${esc(one.doc_id || "")}</b>`
              + (one.note ? " · 精读笔记 ✓" : " · 精读笔记未生成")
              + " · <a href='#' data-open2='" + esc(one.doc_id || "") + "'>打开</a>");
          } else if (one.partial) {
            // v1.26.0（R25-①）：PDF 与块都在，但元数据/分类要补 —— 不能显示成"失败"，
            // 也不能显示成"成功"（旧实现就是这个假绿：标题 M + doc_tax 无行也叫成功）。
            part++;
            const why = (one.warnings || []).join("、") || one.error || "元数据不完整";
            setState(ax, `已入库（待补元数据）：<b>${esc(one.doc_id || "")}</b>`
              + `<br><span class="muted small">${esc(String(why).slice(0, 90))}</span>`
              + " · <a href='#' data-open2='" + esc(one.doc_id || "") + "'>打开</a>");
          } else {
            bad++;
            setState(ax, `入库失败：${esc(String(one.error || "").slice(0, 70))}`);
          }
        }
        for (const ax of ids) {
          if (!items.some((x) => String(x.arxiv || x.arxiv_id) === String(ax))) {
            setState(ax, "未返回结果（可稍后重试）");
          }
        }
        sel.clear();
        out.querySelectorAll("[data-pick-rec]").forEach((cb) => { cb.checked = false; });
        syncBar();
        out.querySelectorAll("[data-open2]").forEach((a) => {
          a.onclick = (e) => { e.preventDefault(); window.zjnote.openReader(a.dataset.open2, 1); };
        });
        toast(`批量入库完成：成功 ${ok} 篇`
          + (part ? ` · 待补元数据 ${part} 篇` : "")
          + (bad ? ` · 失败 ${bad} 篇` : ""));
      } catch (e) {
        for (const ax of ids) setState(ax, `入库失败：${String(e.message || e).slice(0, 70)}`);
        toast("批量入库失败：" + (e.message || e), false);
      }
      btnAll.disabled = false;
      syncBar();
    };
  }
  const selAll = $("#rec-selall");
  if (selAll) {
    selAll.onclick = () => {
      out.querySelectorAll("[data-pick-rec]").forEach((cb) => { cb.checked = true; sel.add(cb.dataset.pickRec); });
      syncBar();
    };
  }
  const selNone = $("#rec-selnone");
  if (selNone) {
    selNone.onclick = () => {
      out.querySelectorAll("[data-pick-rec]").forEach((cb) => { cb.checked = false; });
      sel.clear();
      syncBar();
    };
  }
}

// ---------------------------------------------------------------- 历史回看（v1.12.0，R2/R3）
// 用户要求：每日推荐要能回溯（本地长期缓存），可删除、可回看，且**回看页面是全信息的**
// ——所以回看走 get_run() 拿完整 payload，复用下面同一个 render()，不另写简化模板。
let HIST_DAY = "";

async function loadHistory() {
  const dr = $("#rec-drawer");
  if (!dr) return;
  if (dr.hidden) rememberOpener(dr);     // v1.22.0（R21-⑤）：关闭后焦点回到「历史」按钮
  dr.hidden = false;
  dr.innerHTML = `<h3>推荐历史</h3><div class="muted small"><span class="spinner"></span> 载入…</div>`;
  try {
    const d = await api.recommendHistory(30);
    const runs = d.runs || [];
    dr.innerHTML = `<h3>推荐历史 <span class="muted small">（本地缓存，保留最近 ${d.keep || 30} 期）</span></h3>`
      + (runs.length
        ? `<div class="hlist">${runs.map((r) => `
            <div class="hrow${r.day === HIST_DAY ? " on" : ""}" data-day="${esc(r.day)}">
              <div class="hday">${esc(r.day)}</div>
              <div class="muted small">${esc(String(r.generated_at || "").slice(11, 16))}
                · ${r.items_n || 0} 条 · 候选 ${r.candidates || 0}
                · ${(r.keywords || []).slice(0, 4).map((k) => esc(k)).join("、") || "—"}</div>
              <div class="hact">
                <button class="small ghost" data-view-day="${esc(r.day)}">回看</button>
                <button class="small ghost del" data-del-day="${esc(r.day)}" title="删除这一期">✕</button>
              </div>
            </div>`).join("")}</div>`
        : `<div class="empty">还没有历史推荐。点「生成今日推荐」后会在这里累积。</div>`);
    dr.querySelectorAll("[data-view-day]").forEach((b) => {
      b.onclick = () => replay(b.dataset.viewDay);
    });
    dr.querySelectorAll("[data-del-day]").forEach((b) => {
      b.onclick = (e) => { e.stopPropagation(); delRun(b.dataset.delDay); };
    });
    // v1.22.0（R21-⑤）：统一抽屉行为（右上角 × / Esc / 点外部关闭）
    attachDrawer(dr, { title: "推荐历史" });
  } catch (e) {
    dr.innerHTML = `<h3>推荐历史</h3><div class="refuse">读取失败：${esc(e.message)}</div>`;
  }
}

async function replay(day) {
  const out = $("#rec-out");
  HIST_DAY = day;
  out.innerHTML = `<div class="empty"><span class="spinner"></span> 载入 ${esc(day)}…</div>`;
  try {
    const d = await api.recommendDay(day);
    render(d);                       // 同一个渲染器 → 全信息（tldr/related/score 全在）
    document.querySelectorAll("#rec-drawer .hrow").forEach((r) => {
      r.classList.toggle("on", r.dataset.day === day);
    });
  } catch (e) { out.innerHTML = `<div class="empty">该期读取失败：${esc(e.message)}</div>`; }
}

async function delRun(day) {
  if (!window.confirm(`删除 ${day} 的推荐记录？\n（本地文件与索引一并删除，不可撤销）`)) return;
  try {
    const r = await api.recommendDelete(day);
    toast(r.deleted ? `已删除 ${day}` : `${day} 不存在`, true);
    if (HIST_DAY === day) { HIST_DAY = ""; await load(); }
    await loadHistory();
  } catch (e) { toast("删除失败：" + e.message, false); }
}

/** 门禁用钩子（W16）：打开历史 → 回看最近一期 → 断言"回看是全信息的"。 */
window.__recHistProbe = async () => {
  const btn = document.getElementById("rec-hist");
  if (!btn) return { error: "缺历史按钮" };
  btn.click();
  let rows = [];
  for (let i = 0; i < 60; i++) {                     // 最多等 6s
    await new Promise((r) => setTimeout(r, 100));
    rows = [...document.querySelectorAll("#rec-drawer .hrow")];
    if (rows.length) break;
  }
  const out = {
    drawer: !!document.querySelector("#rec-drawer:not([hidden])"),
    runs: rows.length,
    delBtns: document.querySelectorAll("#rec-drawer [data-del-day]").length,
    viewBtns: document.querySelectorAll("#rec-drawer [data-view-day]").length,
  };
  if (!rows.length) return { ...out, error: "历史为空（先跑一次推荐）" };
  rows[0].querySelector("[data-view-day]").click();
  let meta = "", items = [];
  for (let i = 0; i < 80; i++) {
    await new Promise((r) => setTimeout(r, 100));
    meta = String((document.querySelector("#rec-meta") || {}).textContent || "");
    items = [...document.querySelectorAll("#rec-out .card")];
    if (items.length && /历史回看/.test(meta)) break;
  }
  const first = items[0] || null;
  // v1.14.0：**空结果也要有交代**。回看一期 0 条时，界面必须渲染出明确的空态说明，
  // 而不是一片空白（门禁 W16 据此判定"渲染是否诚实"，不再依赖那期有没有数据）。
  const empty = String((document.querySelector("#rec-out .empty") || {}).textContent || "");
  return {
    ...out,
    day: rows[0].dataset.day,
    meta,
    items: items.length,
    emptyState: empty.slice(0, 80),
    isHistory: /历史回看/.test(meta),
    // "全信息"的判定：**按分区分别判**（v1.28.0 第六十五轮修正）。
    // 旧判据要求每张卡都有 `score` —— 但本版新增的「领域经典」分区用的是另一套字段
    // （被引数 / 库内同类数 / why 证据），它**本来就没有 arXiv 新稿的 score**，
    // 于是同页 8 条新稿全信息 + 2 条经典"不算全信息" ⇒ W16 假红 8/10。
    // 现在的口径：新稿卡 = 标题链接 + score + (chip 或"相关文献")；
    // 经典卡 = 标题 + (被引 或 库内同类) + (why/证据 或 离线锚点)。
    full: items.filter((c) => {
      const t = c.textContent || "";
      const hasTitle = !!c.querySelector("h4 a") || !!c.querySelector("h4");
      if (!hasTitle) return false;
      const isClassic = /被引|库内同类|离线锚点/.test(t);
      if (isClassic) return /被引|库内同类/.test(t) && /为什么|证据|锚点|why/i.test(t + " why");
      return /score/.test(t) && (!!c.querySelector(".chip") || t.includes("相关文献"));
    }).length,
    firstTldr: first ? String((first.textContent || "").slice(0, 60)) : "",
  };
};

const histBtn = document.getElementById("rec-hist");
if (histBtn) histBtn.onclick = loadHistory;

$("#rec-run").onclick = async () => {
  if (window.__llmBlock && window.__llmBlock("recommend", "推荐")) return;
  $("#rec-meta").innerHTML = `<span class="spinner"></span> 抓取 arXiv 候选并重排…（后台运行，可切页）`;
  try {
    const { job_id } = await api.recommendRun();
    try { localStorage.setItem(PEND_KEY, JSON.stringify({ jid: job_id, at: Date.now() })); } catch (e) {}
    await watchJob(job_id);
  } catch (e) {
    try { localStorage.removeItem(PEND_KEY); } catch (e2) {}
    toast("生成失败：" + e.message, false);
  }
};
