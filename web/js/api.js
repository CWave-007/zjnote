// 极简 API 客户端：统一错误处理 + 查询串拼装
const BASE = "/api/v1";

async function req(path, { method = "GET", body, raw = false, timeoutMs = 30000, signal = null } = {}) {
  // BASE 只在 req 里拼一次：传进来的 path 一律是相对路径。
  // 曾出现"把 /api/v1/ask 整条丢给 req()"→ 打成 /api/v1/api/v1/ask → 404 的连环 bug（E35），这里直接炸掉。
  if (String(path).startsWith("/api/v1")) {
    throw new Error(`req() 收到已带 BASE 的路径：${path}（应传相对路径，如 "/ask"）`);
  }
  const opt = { method, headers: {} };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  // v1.15.0（R13-①）：GET 一律绕过浏览器缓存。版面/图区 sidecar 会随读时算法更新，
  // 而旧响应没有 Cache-Control，Chrome 会把 `/doc/layout` 的旧 JSON 留在磁盘缓存里
  // —— 实测重抽后仍渲染出旧块表（页首还挂着已删掉的页眉卡）。
  if (method === "GET") opt.cache = "no-store";
  // v1.30.0（P0a）：**必须有超时**。旧实现裸 `fetch`，一次挂住的请求会：
  //   ① 让调用方（`rail.js` 的 `st._figBusy` 在途锁）永远不释放 → "重建这一页"点一次后彻底失效；
  //   ② 让用户看到永远转圈的 spinner，没有任何可恢复路径。
  // 默认 30 s；图内文字那种要跑 VLM 的单独传 180 s（见 `figures()`）。
  // v1.46.x（P2-B）：翻译更长寿（冷页实测 37–67 s / 整页），默认 180 s，且**支持外部取消**
  // （`signal`：翻页/切文档时中止后台预取，不再让在途请求白跑）。
  // 旧实现翻译也走默认 30 s ⇒ 服务端还在翻、客户端已 abort，前端退避重试又发一遍整页
  // （服务端同步函数不会因客户端断开而停）⇒ 同一页被翻两遍、更慢。见 `.work/r48/analysis/p2-translate.md` §2.4。
  let _ac = null;
  let _tid = null;
  const _mkAbort = () => {
    if (_ac) return _ac;
    if (typeof AbortController !== "function") return null;
    _ac = new AbortController();
    opt.signal = _ac.signal;
    return _ac;
  };
  if (timeoutMs > 0 && typeof AbortController === "function") {
    const ac = _mkAbort();
    _tid = setTimeout(() => { try { ac.abort(); } catch (e) { /* ignore */ } }, timeoutMs);
  }
  let _extAbort = null;
  if (signal && typeof signal.addEventListener === "function") {
    const ac = _mkAbort();
    if (signal.aborted) {
      try { ac.abort(); } catch (e) { /* ignore */ }
    } else {
      _extAbort = () => { try { ac.abort(); } catch (e) { /* ignore */ } };
      try { signal.addEventListener("abort", _extAbort); } catch (e) { /* ignore */ }
    }
  }
  let r;
  try {
    r = await fetch(BASE + path, opt);
  } catch (e) {
    const aborted = e && (e.name === "AbortError" || /aborted/i.test(String(e.message || "")));
    if (aborted && signal && signal.aborted) {
      // 外部取消（翻页/切文档）：不是超时，给调用方一个可识别的错误，重试逻辑据此不重发。
      const err = new Error("请求已取消");
      err.canceled = true;
      err.status = 0;
      throw err;
    }
    if (aborted) {
      const err = new Error(`请求超时（${Math.round(timeoutMs / 1000)} s 未响应，服务端可能正忙）`);
      err.hint = "可稍后重试；若持续超时，看服务端日志或重启服务";
      err.status = 0;
      err.timeout = true;
      throw err;
    }
    throw e;
  } finally {
    if (_tid) clearTimeout(_tid);
    if (_extAbort) { try { signal.removeEventListener("abort", _extAbort); } catch (e) { /* ignore */ } }
  }
  if (raw) return r;
  let data = null;
  try { data = await r.json(); } catch (e) { data = { error: `HTTP ${r.status}` }; }
  if (!r.ok) {
    const e = new Error(data.error || `HTTP ${r.status}`);
    e.hint = data.hint || "";
    e.status = r.status;
    e.code = data.code || "";              // v1.52.0：llm_* 能力错误码，调用方据此不重试/给提示
    // v1.30.0（P4）：**把响应体挂到错误上**。批量翻译的"拒绝"是 409 + 完整计划
    // （估算 token / 上限 / 理由），只给一句 `HTTP 409` 的话前端没法显示"为什么不让跑"。
    e.data = data;
    throw e;
  }
  return data;
}

export const api = {
  health: () => req("/health"),
  doctor: () => req("/doctor"),
  papers: (q, page = 1, per = 40, domain = "", translated = "", tax = "", collection = "",
           sort = "added", order = "desc", docType = "", metaStatus = "", signal = null) =>
    req(`/papers?q=${encodeURIComponent(q || "")}&page=${page}&per=${per}`
        + `&domain=${encodeURIComponent(domain)}&translated=${encodeURIComponent(translated || "")}`
        + `&tax=${encodeURIComponent(tax || "")}&collection=${encodeURIComponent(collection || "")}`
        + `&sort=${encodeURIComponent(sort || "added")}&order=${encodeURIComponent(order || "desc")}`
        // v1.48.0（B2-04）：类型/元数据状态筛选（"待补" = metaStatus=pending）；不传=不筛
        + `&doc_type=${encodeURIComponent(docType || "")}`
        + `&meta_status=${encodeURIComponent(metaStatus || "")}`, { signal }),
  /** 改元数据（B2-04）：PATCH /paper/meta，白名单字段；dry_run 只回 before/after。 */
  paperMetaEdit: (payload) => req("/paper/meta", { method: "PATCH", body: payload }),
  // v1.18.0（R17-③）：学科分类 + 手动分类
  taxonomy: () => req("/taxonomy"),
  collections: (withDocs = false) => req(`/collections?with_docs=${withDocs ? "true" : "false"}`),
  collectionNew: (payload) => req("/collections", { method: "POST", body: payload }),
  collectionUpdate: (slug, payload) =>
    req(`/collections/${encodeURIComponent(slug)}`, { method: "PATCH", body: payload }),
  collectionDelete: (slug) =>
    req(`/collections/${encodeURIComponent(slug)}`, { method: "DELETE" }),
  collectionDocs: (slug, docIds, action = "add") =>
    req(`/collections/${encodeURIComponent(slug)}/docs`,
        { method: "POST", body: { doc_ids: docIds, action } }),
  setPaperTax: (docId, topic) =>
    req("/paper/tax", { method: "POST", body: { doc_id: docId, topic } }),
  paper: (docId) => req(`/paper?doc_id=${encodeURIComponent(docId)}`),
  // v1.33.0（第 32 轮·C）：**引用单独取**（比 /paper 轻：不带笔记/分类/正文），卡片下拉用它
  citations: (docId, style = "") =>
    req(`/doc/citations?doc_id=${encodeURIComponent(docId)}`
        + (style ? `&style=${encodeURIComponent(style)}` : "")),
  search: (q, limit = 12) => req(`/search?q=${encodeURIComponent(q)}&limit=${limit}`),
  // v1.53.9：任务提交类端点要给足超时——服务端入口有 `_cap_gate` 探活（慢来源可达 30–40s），
  // 旧默认 30s 会在真实 UI 上误报「请求超时」；真正耗时的编译/翻译由 waitJob 轮询。
  ask: (payload) => req("/ask", { method: "POST", body: payload, timeoutMs: 120000 }),
  /** 后台提问（返回 job_id）；answers 落库，切页不打断。v1.10.0：与 ask 同源，避免两套形态 */
  askAsync: (payload) => req("/ask", { method: "POST", body: payload, timeoutMs: 120000 }),
  layout: (docId, page) => req(`/doc/layout?doc_id=${encodeURIComponent(docId)}&page=${page}`),
  // v1.46.x（P2-B）：翻译是冷启动长请求（整页实测 37–67 s），超时默认放宽到 180 s；
  // `opts.signal` 供翻页/切文档时取消后台预取；`opts.firstN` 是给**预取**的"只翻首屏前 N 块"
  // 提示（服务端 P2-B 起支持：写半页 sidecar；旧服务端忽略该字段，行为不变）。
  translate: (docId, page, target = "zh", opts = {}) =>
    req("/doc/translate", { method: "POST", timeoutMs: opts.timeoutMs ?? 180000,
      signal: opts.signal || null,
      body: { doc_id: docId, page, target, first_n: Number(opts.firstN) || 0 } }),
  translateStrings: (docId, items) =>
    req("/doc/translate/strings", { method: "POST", body: { doc_id: docId, items } }),
  translationCached: (docId, page, target = "zh") =>
    req(`/doc/translation?doc_id=${encodeURIComponent(docId)}&page=${page}&target=${target}`),
  /** 按块增量翻译（P2-B）：`indices` 是**版面块下标**；服务端只翻这些块，把结果并进半页侧车。
   *  `opts.priority`（"high"|"normal"|"low"）只影响前端/服务端的排程意图，不改变翻译内容。 */
  translateBlocks: (docId, page, indices, target = "zh", opts = {}) =>
    req("/doc/translate/blocks", { method: "POST", timeoutMs: opts.timeoutMs ?? 180000,
      signal: opts.signal || null,
      body: { doc_id: docId, page, indices, target, priority: opts.priority || "normal" } }),
  /** 本文术语表后台建模进度（P2-B）：第一页翻译不再同步等术语表，前端可据此提示"术语表就绪"。 */
  docTermsStatus: (docId) =>
    req(`/doc/terms/status?doc_id=${encodeURIComponent(docId)}`, { timeoutMs: 8000 }),
  retranslateBlock: (docId, page, blockIndex, feedback = "", target = "zh", force = false) =>
    req("/doc/translate/block",
        { method: "POST", body: { doc_id: docId, page, block_index: blockIndex, feedback, target, force } }),
  glossary: (docId = "") => req(`/doc/glossary?doc_id=${encodeURIComponent(docId)}`),
  // v1.34.0（P3）：**本文术语表**（每篇建模，含中文与简要说明）与**领域术语表**（聚合）
  docTerms: (docId) => req(`/doc/terms?doc_id=${encodeURIComponent(docId)}`),
  docTermsBuild: (docId, thinking = "") =>
    req("/doc/terms", { method: "POST", body: { doc_id: docId, thinking } }),
  domainGlossary: (domain) => req(`/glossary/domain?domain=${encodeURIComponent(domain)}`),
  domainGlossaryBuild: (domain, force = false) =>
    req("/glossary/domain/build", { method: "POST", body: { domain, force } }),
  diag: (payload) => req("/debug/diag", { method: "POST", body: payload }),
  figures: (docId, page, target = "zh", force = false, translate = true) =>
    // 图内文字首次要跑 VLM（秒级到几十秒），单独放宽到 180 s；
    // 其余接口一律 30 s —— 没有超时就没有可恢复路径（v1.30.0 / P0a）。
    req(`/doc/figures?doc_id=${encodeURIComponent(docId)}&page=${page}&target=${target}`
        + `&force=${force}&translate=${translate ? "true" : "false"}`, { timeoutMs: 180000 }),
  // v1.30.0（P2b）：**只重建这一张卡**。整页重建的成本是单卡的 N 倍，而多数故障只影响一张卡
  // （用户原话："多打开几篇后图内翻译经常失败"——失败是按卡发生的，不该逼用户重跑整页）。
  figRebuild: (docId, page, figIdx, target = "zh") =>
    req("/doc/figure_rebuild", { method: "POST", timeoutMs: 240000,
      body: { doc_id: docId, page, fig_idx: figIdx, target } }),
  locate: (docId, page, cs, ce, quote = "") =>
    req(`/locate?doc_id=${encodeURIComponent(docId)}&page=${page}&cs=${cs}&ce=${ce}&quote=${encodeURIComponent(quote)}`),
  notes: (docId = "") => req(`/notes?doc_id=${encodeURIComponent(docId)}`),
  noteAdd: (payload) => req("/notes", { method: "POST", body: payload }),
  noteDel: (id) => req(`/notes/${id}`, { method: "DELETE" }),
  notesSync: (docId) => req("/notes/sync", { method: "POST", body: docId ? { doc_id: docId } : {} }),
  surveys: () => req("/surveys"),
  survey: (slug, runId = "") => req(`/survey?slug=${encodeURIComponent(slug)}${runId ? `&run_id=${encodeURIComponent(runId)}` : ""}`),
  surveyRuns: (slug) => req(`/survey/runs?slug=${encodeURIComponent(slug)}`),
  surveyChurn: () => req("/survey/churn"),
  /** v1.32.0：顶栏计数（3 个便宜 COUNT，服务端 3 s 记忆）——每 8 s 轮询用。 */
  statsLite: (fresh = false) => req(`/stats${fresh ? "?fresh=true" : ""}`, { timeoutMs: 8000 }),
  // v1.53.9：综述任务提交（入口 _cap_gate 探活可能 30–40s）→ 120s；任务本身由 waitJob 等。
  surveyCompile: (payload) => req("/survey/compile", { method: "POST", body: payload, timeoutMs: 120000 }),
  // v1.18.0（R17-③）：两段式综述——先大纲，确认后成文
  surveyOutline: (payload) => req("/survey/outline", { method: "POST", body: payload, timeoutMs: 120000 }),
  // v1.34.0（P2）：大纲编辑用的三个接口（上下文 / 保存 / 重新读取）
  surveyOutlineContext: (slug) => req(`/survey/outline/context?slug=${encodeURIComponent(slug)}`),
  surveyOutlinePut: (payload) => req("/survey/outline", { method: "PUT", body: payload }),
  surveyOutlineGet: (slug) => req(`/survey/outline?slug=${encodeURIComponent(slug)}`),
  surveyChoose: (runId) => req("/survey/choose", { method: "POST", body: { run_id: runId } }),
  surveyPin: (runId, pinned) => req("/survey/pin", { method: "POST", body: { run_id: runId, pinned } }),
  // 第四十八轮 P1-6：综述版本清理改成两段式——先 `dryRun` 拿服务端影响清单，
  // 用户二次确认后带 `confirm` 才真删（缺 confirm 服务端回 400 + 同一份清单）。
  surveyCleanup: (slug, keep = 5, { dryRun = false, confirm = false, archive = false } = {}) =>
    req("/survey/runs/cleanup", { method: "POST",
      body: { slug, keep, dry_run: !!dryRun, confirm: !!confirm, archive: !!archive } }),
  surveyDeleteRun: (runId, force = false) => req(`/survey/runs/${encodeURIComponent(runId)}?force=${force ? "true" : "false"}`, { method: "DELETE" }),
  // v1.24.0（R23-E）：文献删除（先看影响清单，再带着确认串删）
  // v1.30.0（P4）：批量翻译。`dryRun` 只回计划与预算估算（不建任务、不花钱）；
  // 估算不过 → 服务端回 HTTP 409（`req` 抛错，`err.status===409` + `err.plan` 带原始计划）。
  batchNotes: (payload) =>
    req("/batch/notes", { method: "POST", timeoutMs: 120000, body: payload }),
  batchTranslate: (docIds, { force = false, dryRun = false, target = "zh", maxPages = 0, mode = "full" } = {}) =>
    req("/batch/translate", { method: "POST", timeoutMs: 120000,
      body: { doc_ids: docIds, force: !!force, dry_run: !!dryRun,
              target, max_pages: maxPages, mode } }),
  paperDeleteImpact: (docId) => req(`/paper/delete-impact?doc_id=${encodeURIComponent(docId)}`),
  paperDelete: (docId, confirm) =>
    req(`/paper?doc_id=${encodeURIComponent(docId)}&confirm=${encodeURIComponent(confirm || "")}`,
        { method: "DELETE" }),
  surveyDiff: (a, b) => req(`/survey/diff?run_a=${encodeURIComponent(a)}&run_b=${encodeURIComponent(b)}`),
  surveyPropose: (slug) => req("/survey/propose", { method: "POST", body: { slug }, timeoutMs: 120000 }),
  surveyProposals: (slug) => req(`/survey/proposals?slug=${encodeURIComponent(slug)}`),
  surveyDecide: (entryId, decision, edited) =>
    req("/survey/decide", { method: "POST", body: { entry_id: entryId, decision, edited_text: edited } }),
  surveyPurgeProposals: (slug) =>
    req(`/survey/proposals?slug=${encodeURIComponent(slug)}&stale_only=true`, { method: "DELETE" }),
  surveyApply: (slug) => req("/survey/apply", { method: "POST", body: { slug }, timeoutMs: 120000 }),
  advice: () => req("/survey/advice"),
  adviceAnalyze: (slug) => req("/survey/advice/analyze", { method: "POST", body: { slug } }),
  adviceDismiss: (id) => req("/survey/advice/dismiss", { method: "POST", body: { advice_id: id } }),
  // v1.22.0（R21-③）：默认只取 20 行（100 行在窄栏里看不完，却要多读盘/多渲染）
  cache: (task = "", limit = 20) => req(`/cache?task=${encodeURIComponent(task)}&limit=${limit}`),
  cacheRm: (key) => req(`/cache/${key}`, { method: "DELETE" }),
  cachePurge: (payload) => req("/cache/purge", { method: "POST", body: payload }),
  // v1.24.0（R23-D）：`/cost` 的金额口径删除，改为 token 用量报表（`/usage`）。
  usage: () => req("/usage"),
  cost: () => req("/usage"),          // 旧名保留：老脚本/门禁仍能取到（返回的是 token 口径）
  providers: () => req("/providers"),
  // v1.52.0：AI 能力快照（不联网、不含 Key）；前端横幅/入口前置提示
  llmStatus: () => req("/llm/status"),
  providerCheck: (name) => req("/providers/check", { method: "POST", body: { name } }),
  // v1.26.0：只探"没记录 / 超 6h / 上次失败"的来源，设置页加载后自动调一次
  providerCheckStale: () => req("/providers/check", { method: "POST", body: { all: true, only_stale: true } }),
  // v1.26.0（S6）：从 Zotero 导入（CSL-JSON / BibTeX 文本）
  // v1.27.0（S4）：重复入库预检（只读，不落盘）
  importCheck: (body) => req("/import/check", { method: "POST", body }),
  importZotero: (body) => req("/import/zotero", { method: "POST", body }),
  importZoteroRollback: (body) => req("/import/zotero/rollback", { method: "POST", body }),
  importStart: (payload) => req("/import", { method: "POST", body: payload, timeoutMs: 180000 }),
  /** v1.31.0（第 30 轮 · C2）：**逐文件上传**，带真实进度回调。
   *  为什么不用 `req`/fetch：`fetch` 没有上传进度事件；25 篇 87 MB 的 base64 单请求还会
   *  在客户端 30 s 超时后 abort、而服务端已经建了任务（用户连点 6 次 → 6 个重复任务）。
   *  `onProgress(loaded, total)` 在每个 progress 事件里回调，前端据此画百分比。 */
  uploadPdf: (file, onProgress, timeoutMs = 180000) => new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${BASE}/import/upload`, true);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.timeout = timeoutMs;
    if (xhr.upload && typeof onProgress === "function") {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress(e.loaded, e.total);
      };
    }
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (e) { data = { error: `HTTP ${xhr.status}` }; }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(data);
      const err = new Error(data.error || `HTTP ${xhr.status}`);
      err.status = xhr.status; err.data = data;
      reject(err);
    };
    xhr.onerror = () => reject(new Error("上传失败（网络错误）"));
    xhr.ontimeout = () => reject(new Error(`上传超时（${Math.round(timeoutMs / 1000)} s）`));
    xhr.onabort = () => reject(new Error("上传已取消"));
    xhr.send(file);
  }),
  /** 撤销后台任务（排队中的立刻取消；运行中的在步骤/页边界停下）。 */
  jobCancel: (jid) => req(`/jobs/${encodeURIComponent(jid)}/cancel`, { method: "POST", body: {} }),
  // v1.49.x：任务控制四端点（暂停 / 继续 / 重试 / 忽略失败）。
  // 后端未实现时 req() 会抛出带 status=404 的错误，调用方（app.js `jobAction`）统一降级为
  // "暂不支持"提示——**不在这里吞异常**，否则调用方分不清"后端拒绝"和"网络挂了"。
  jobPause: (jid) => req(`/jobs/${encodeURIComponent(jid)}/pause`, { method: "POST", body: {} }),
  jobResume: (jid) => req(`/jobs/${encodeURIComponent(jid)}/resume`, { method: "POST", body: {} }),
  jobRetry: (jid) => req(`/jobs/${encodeURIComponent(jid)}/retry`, { method: "POST", body: {} }),
  jobAck: (jid) => req(`/jobs/${encodeURIComponent(jid)}/ack`, { method: "POST", body: {} }),
  settings: () => req("/settings"),
  settingsSave: (patch) => req("/settings", { method: "PUT", body: patch }),
  providerSave: (profile, body) => req(`/providers/${encodeURIComponent(profile)}`, { method: "PUT", body }),
  providerDelete: (profile) => req(`/providers/${encodeURIComponent(profile)}`, { method: "DELETE" }),
  providerCheckProfile: (profile, body) => req(`/providers/${encodeURIComponent(profile)}/check`, { method: "POST", body: body || {} }),
  recommend: () => req("/recommend"),
  recommendRun: () => req("/recommend/run", { method: "POST", body: {}, timeoutMs: 120000 }),
  // v1.12.0（R1/R2）：每日推荐历史（本地长期缓存，可回看可删除）
  recommendHistory: (limit = 30) => req(`/recommend/history?limit=${limit}`),
  recommendDay: (day) => req(`/recommend/history/${encodeURIComponent(day)}`),
  recommendDelete: (day) => req(`/recommend/history/${encodeURIComponent(day)}`,
    { method: "DELETE" }),
  job: (id) => req(`/jobs/${id}`),
  jobs: () => req("/jobs"),
  pdfUrl: (docId) => `${BASE}/pdf?doc_id=${encodeURIComponent(docId)}`,
  // v1.16.1（R15-⓪）：整页图带版本号（版面 lv + dpi）。不带 v 时服务端回 no-cache。
  pagePng: (docId, page, dpi = 130, v = "") =>
    `${BASE}/doc/page.png?doc_id=${encodeURIComponent(docId)}&page=${page}&dpi=${dpi}`
    + (v ? `&v=${encodeURIComponent(v)}` : ""),
};


export async function waitJob(id, onTick, interval = 1200, timeoutMs = 900000) {
  const t0 = Date.now();
  for (;;) {
    const j = await api.job(id);
    onTick && onTick(j);
    if (j.status === "done") return j;
    if (j.status === "error") throw new Error(j.error || "任务失败");
    // v1.28.0（R27-⑨）：**终态必须立刻结束等待**。
    // 旧实现不认识 `timeout`/`interrupted`/`cancelled`，任务被服务端判超时后，
    // 这里还会继续轮询到本地 600 s 才抛"任务超时"——用户看到的是"按钮一直转圈"。
    if (j.status === "timeout" || j.status === "interrupted" || j.status === "cancelled") {
      throw new Error(j.error || `任务已${j.status === "timeout" ? "超时" : "中断"}`);
    }
    // v1.49.x：**暂停也是"等下去没有意义"的状态**。
    // 旧实现在这里不认识 paused/pausing：任务被用户暂停后，调用方（问答页 / 推荐页 /
    // 综述编译）会一直轮询到本地 900 s 上限才报"任务超时"，界面表现为按钮转圈 15 分钟。
    // 现在立刻结束等待并给出可执行提示——用户在任务条点「继续」后重新发起即可。
    // `err.paused = true` 让调用方可以区分"暂停"与"真失败"（例如不弹红色错误条）。
    if (j.status === "paused" || j.status === "pausing") {
      const msg = j.status === "pausing"
        ? "任务正在暂停（可在任务条查看进度）"
        : "任务已暂停（可在任务条继续）";
      const err = new Error(msg);
      err.paused = true;
      err.status = j.status;
      err.jobId = id;
      throw err;
    }
    if (Date.now() - t0 > timeoutMs) throw new Error("任务超时（本地等待上限）");
    await new Promise((r) => setTimeout(r, interval));
  }
}
