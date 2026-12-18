// 阅读器 v2 · 译文条（对照形态）与通读排版
// 对齐策略：卡片纵向锚定在源块 rect.y0 上；与上一张卡片冲突时顺次下移（最小位移），
// 因此"位置大致对应 + 永不重叠"，比强行绝对对齐更可读。
import { esc, toast, copyText } from "../util.js";
import { api } from "../api.js";
import { st, visibleBlocks, pageTranslation } from "./model.js";
import { makePicker } from "./match.js";

/** 渲染对照译文条：**段为卡片、句为行**。
 *  - 卡片纵向锚定到段落 rect.y0，冲突顺次下移；
 *  - 卡内按句成对（灰原文 + 黑译文），可切「按段」只看整段译文；
 *  - 源文若被 PDF 文本层破坏（词交错/超长粘连）→ 标「文本层异常」并默认折叠，避免把坏英文当正文。 */
const BAD_SRC = /(\b[\w]{4,})\1|\b\w{26,}\b/;   // 词重复/超长粘连 → 文本层异常

const cleanSrc = (t) => String(t || "").replace(/\(cid:\d+\)/g, "").replace(/\s+/g, " ").trim();
const srcBad = (text) => BAD_SRC.test(String(text || ""));

/** 段级成对：**一段一张卡、一行一对**（v1.9.0 起取消句级翻译/句级配对）。
 *  整段原文（灰、可折行）+ 整段译文（黑）—— 上下文不丢，读者不必逐句拼。 */
/** 行首编号标题（run-in heading）识别："2.6 Two negative results." / "3.1 Method." 这类
 *  被并进正文段的节标题 —— 提取出来单独渲染成标题行（视觉专员 B1：四维度零差异 ⇒ 层级不存在）。 */
// 只认**带子编号**的节号（2.6 / 3.1.2），且标题在 60 字内以 , . : ; 收尾 —— 减少误切正文
const RUNIN_RE = /^\s*(\d+(?:\.\d+)+)[\s\u3000]+([^,.;:：，。；]{3,60})[,.;:：，。；]\s*/;

function splitRunin(text) {
  const t = String(text || "");
  const m = t.match(RUNIN_RE);
  if (!m) return null;
  const label = m[1], title = m[2].trim();
  if (!/[A-Za-z\u4e00-\u9fff]/.test(title)) return null;
  return { label, title, rest: t.slice(m[0].length) };
}

function paraPair(b, merged) {
  const t = String((merged && merged.target) || "").trim()
    || ((merged && merged.sentences) || []).map((x) => (x.target || "").trim()).filter(Boolean).join(" ");
  const src = cleanSrc((merged && merged.source) || b.text);
  const bad = srcBad(src);
  // 行首编号标题：正文里被并入的 "2.6 Xxx." → 单独一行标题（字号/字重/颜色/强调条全部加强）
  let head = "", body = t;
  const ri = splitRunin(t);
  if (ri) {
    head = `<div class="runin"><span class="rn">${esc(ri.label)}</span>` +
           `<span class="rt">${esc(ri.title)}</span></div>`;
    body = ri.rest;
  }
  // M2（v1.11.0 视觉复核）：正文里的 `[16]`/`[2025]` 这类**引用编号**不能和正文同色裸奔。
  // 先转义，再把纯数字引用包成上标徽标（只允许数字，避免 XSS）。
  const tgtHtml = t
    ? esc(body).replace(/\[(\d{1,3})\]/g, '<sup class="refn">[$1]</sup>')
    : `<span class="muted small">${(merged && merged.skip_reason === "meta") ? "原文保留（作者/邮箱行）" : "（未译）"}</span>`;
  return `<div class="pair" data-sent="0" data-from="0" data-to="${src.length}">
      <span class="src">${esc(src)}${bad || b.text_broken
        ? `<span class="tag tag-bad" title="PDF 文本层异常：单词之间缺空格/字符位置重叠，原文与译文都可能不准">${
          b.text_broken ? "文本层异常·缺空格" : "文本层异常"}</span>` : ""}</span>
      <div class="tgt">${head}${tgtHtml}</div>
    </div>`;
}


/** 图表单元卡（v1.10.0，W12）：真 <table> + 顶部"关键信息"三行，不再用 <pre> 当表格。
 *  A 档翻译范围：caption（走 caption 块）+ 表头（列名）；单元格与数值保持原文。 */

/** 表头可信度：噪声率高（短碎片/无字母/大量重复）或提取置信度低 ⇒ 不画表格。 */
/** 首行是否真的像表头：若首行多数单元格含数字/单位/百分比，多半是**数据行**（表头在上一块里）。
 *  这种情形不画 thead（避免把数据当表头），但仍画表格体——列结构信息比"假表头"更有用。 */
function headerLooksLikeData(header) {
  const cells = (header || []).filter((c) => String(c || "").trim());
  if (!cells.length) return false;
  // 只有"**纯数值**"（整格就是数字/小数/百分比/单位数字）≥2 个才算数据行；
  // 含数字的**标签**（如 `Low Memory Util(<50%)`）仍是表头（v1.11.0 视觉复核：过严会丢掉表头）。
  const pureNum = cells.filter((c) => /^[<>=~]?\s*-?\d+([.,]\d+)?\s*%?$/.test(String(c).trim())).length;
  return pureNum >= 2;
}

function isTrustworthyTable(tbl) {
  const header = (tbl.header || []).filter((c) => String(c || "").trim());
  if (header.length < 2) return false;
  if (Number(tbl.iou || 0) > 0 && Number(tbl.iou) < 0.35) return false;
  const cells = header.map((c) => String(c).trim());
  const short = cells.filter((c) => c.length <= 4).length;
  const noAlpha = cells.filter((c) => !/[A-Za-z\u4e00-\u9fff]{2,}/.test(c)).length;
  const dup = cells.length - new Set(cells.map((c) => c.toLowerCase())).size;
  const noise = (short + noAlpha + dup) / cells.length;
  return noise < 0.6;              // 噪声率 ≥60% 视为伪表头
}

function renderTableCard(b, tbl) {
  let rows = tbl.rows || [];
  const header = tbl.header || rows[0] || [];
  let cols = tbl.cols || header.length || 1;
  let simple = !!tbl.simple || cols < 2;
  // T1（v1.11.0 视觉复核 a5/b2/b4）：无框表常被 pdfplumber 塞成"一格一行"，
  // 渲染出来就是一串空格分隔的数字流（不可读）。这里尝试**按空白切列**重建：
  // 若切完 ≥2 列且列数稳定（众数），就用它；否则**不画表格**，退回原文块。
  if (simple) {
    const split = rows.map((r) => String((r || []).join(" ")).trim().split(/\s{2,}|\s+/));
    const counts = {};
    split.forEach((r) => { counts[r.length] = (counts[r.length] || 0) + 1; });
    const best = Object.entries(counts).sort((a, b) => b[1] - a[1])[0];
    const mode = best ? Number(best[0]) : 1;
    if (mode >= 2 && mode <= 10) {
      rows = split.map((r) => {
        const out2 = [...r];
        while (out2.length < mode) out2.push("");
        return out2.slice(0, mode);
      });
      cols = mode;
      simple = false;
      tbl = { ...tbl, header: rows[0], cols: mode, simple: false };
    } else {
      return `<pre class="raw-table">${esc(String(b.raw || b.text || ""))}</pre>`;
    }
  }
  const key = [
    `共 ${rows.length} 行 × ${cols} 列`,
    header.length ? `表头：${header.filter(Boolean).slice(0, 4).join(" / ")}` : "无表头",
    (b.caption || b.caption_zh || "").trim() ? `图注：${String(b.caption || b.caption_zh).slice(0, 40)}` : "与上方题注对应",
    // v1.12.0：源 PDF 在折行处把单词拆开且上半截丢失（`Thrust reduc-` / `tion algorithms`），
    // 我们只拼接、不补字（补字就是编造），因此**明写**这条不可靠，别让读者以为是原文。
    tbl.layer_bad ? "⚠ 单元格文本层错乱：个别词在 PDF 折行处被拆断，已原样拼接" : "",
  ].filter(Boolean);
  // 列宽按**内容长度**分配（table-layout:fixed 默认等分会把文字列挤成"一字一行"）。
  // 权重 = 该列最长单元格长度，下限 8%，上限 55%。
  // 列宽提示（v1.12.0 视觉复核 FAIL 修复）：
  // ① 权重按**显示宽度**估（CJK 记 2、其他记 1），旧代码按 `length` 数——中文列被严重低估；
  // ② 下限从 12% 降到 4%：7 列时 12% 的下限把 7×12=84% 的预算提前吃光，各列被压成等宽，
  //    于是 "Thrust" / "parallel" 这类词被硬断在单词内部（视觉专员判阻断）；
  // ③ 宽度只作为 hint（表格仍是 `table-layout:auto`）：浏览器在 hint 之上按"不断词"再扩列。
  const dispW = (v) => {
    let n = 0;
    for (const ch of String(v || "")) n += /[\u2e80-\u9fff\uff00-\uffef]/.test(ch) ? 2 : 1;
    return n;
  };
  const colWeight = [];
  for (let i = 0; i < Math.max(cols, 1); i++) {
    let mx = dispW(header[i]);                    // 表头必须计入：否则 "Language" 被挤成竖排
    for (const r of rows) mx = Math.max(mx, dispW((r || [])[i]));
    colWeight.push(Math.min(56, Math.max(6, mx)));
  }
  // ④ v1.12.0 第二次修正：**不再注入 colgroup**。`table-layout:auto` 下浏览器会按
  // min-content 给每列兜底宽度（长单词绝不会被劈开），显式 `<col>` 百分宽反而会把
  // "Thrust / reduction" 这类长词挤进窄列（视觉专员在 2609.30914 p4 的 3 列表上又抓到一次）。
  // 宽度提示只保留在 CSS（`width:100%` + `overflow-wrap:break-word`），列宽交给内容。
  const cg = "";
  const noHead = headerLooksLikeData(header);
  const head = (simple || noHead) ? "" : `<thead><tr>${header.map((c, i) =>
    `<th data-col="${i}">${esc(c || "")}${(tbl.header_zh && tbl.header_zh[i])
      ? `<span class="th-zh">${esc(tbl.header_zh[i])}</span>` : ""}</th>`).join("")}</tr></thead>`;
  const body = simple
    ? `<tbody>${rows.map((r) => `<tr><td>${esc((r || []).join(" "))}</td></tr>`).join("")}</tbody>`
    : `<tbody>${rows.slice(noHead ? 0 : 1).map((r) => {
        const cells = [...(r || [])];
        while (cells.length < cols) cells.push("");
        return `<tr>${cells.slice(0, cols).map((c) => `<td>${esc(c || "")}</td>`).join("")}</tr>`;
      }).join("")}</tbody>`;
  return `<div class="tbl-wrap" data-cols="${cols}" data-rows="${rows.length}">
      <div class="tbl-key">${key.map((k) =>
        `<div class="k${k.startsWith("⚠") ? " warn" : ""}">${esc(k)}</div>`).join("")}</div>
      <table class="tbl-card" data-block="${esc(b.block_id || "")}">${cg}${head}${body}</table>
    </div>`;
}

/** 图单元卡（v1.12.0，F2/F3）：**先给图，再给图内文字**。
 *  - 图来自 `data/figures/<doc>/p<page>_<i>.png`（服务端裁好的持久文件，稳定 URL）；
 *  - 图内文字走 `/api/v1/doc/figures` 的 VLM 结果，以热区浮层呈现（原图不动，悬停出中文）；
 *  - 识别不出来就明说「图内文字未识别」，不假装（用户要的是"读图"，不是"看起来读图"）。 */
/** 图卡来源的**人话**标签（v1.25.0，R24-③）。
 *  换代后多了两类卡：`cap_score`（题注救回）与 `free_region`（无题注图）。
 *  直接把 kind 打到界面上，用户看到的是 `caption_anchor:junk` / `free_region` 这种内部词。 */
/** v1.26.0（S3）：**图内文字的错误态要扛住重绘**。
 *  旧实现只把错误写进 `.figstate`（DOM），rail 一重绘（译文回来、切页回来）就回到 figbar 文案，
 *  用户看到的是"报错一闪而过 / 点了没反应"。这里按 `fig_idx` 记住最后一次错误，重绘后回显。
 *  `window.__figErr` 供门禁读取（与本文件其它 `__fig*` 探针同惯例）。 */
const _figErr = new Map();
try { window.__figErr = _figErr; } catch (e) { /* 忽略 */ }
// P1-3a（A1）：`_figErr` 的键必须带 page —— 原本键只有页内 fig_idx（每篇每页都从 0/1 起），
// 同文档翻页后上一页同 idx 卡的「图内文字失败」提示会渲染到本页同 idx 卡（跨页串数据）。
// 键统一走 `_figErrKey(idx)` = `${st.page}:${idx}`，翻页即天然隔离，无需在翻页时清空。
const _figErrKey = (idx) => `${st.page}:${idx}`;
const _figErrSet = (idx, html) => { try { _figErr.set(_figErrKey(idx), String(html)); } catch (e) {} };
const _figErrClear = (idx) => { try { _figErr.delete(_figErrKey(idx)); } catch (e) {} };

const KIND_LABEL = {
  free_region: "无题注图", cap_score: "题注锚定", replace_score: "图区已修正",
};
const kindLabel = (k) => {
  const s0 = String(k || "");
  if (KIND_LABEL[s0]) return KIND_LABEL[s0];
  if (s0.startsWith("caption_anchor:")) return "锚定:" + s0.slice(15);
  return s0;
};

function figBox(b) {
  const f = b.fig || {};
  if (!f.img) {
    return `<div class="figbox miss"><div class="fignote">图未生成（重跑布局可生成）${
      f.img_error ? `：${esc(String(f.img_error).slice(0, 80))}` : ""}</div></div>`;
  }
  // v1.16.1（R15-⓪）：图片 URL 带**内容指纹**。裁图会被原地重写（同名文件新内容），
  // 不带指纹时浏览器会按 max-age=7d 继续用旧图 → 出现"旧图配新题注"（用户看到两张 fig2）。
  const src = `/api/v1/doc/figure_img?doc_id=${encodeURIComponent(st.docId)}`
    + `&page=${st.page}&idx=${f.idx ?? 0}`
    + (f.img_sha ? `&v=${encodeURIComponent(f.img_sha)}` : "");
  const full = f.span === "full" ? " full" : "";
  // v1.22.0（R21-⑤）：把 `fig_idx` 显式写进 DOM，门禁/排障可以**按 fig_idx 定位那张卡**
  // （旧实现只能按"第几张卡"猜，卡片顺序一变断言就打偏；用户报障时也只需给 r100/r101）。
  return `<div class="figbox${full}" data-figbox="${esc(b.block_id || "")}" data-img="${esc(f.img)}"
       data-fig-kind="${esc(String(f.kind || ""))}"
       data-fig-idx="${esc(String(f.idx ?? 0))}"${f.caption_auto ? ' data-cap-auto="1"' : ""}>
      <div class="figimg">
        <img loading="lazy" src="${src}" alt="${esc((b.text || "").slice(0, 40) || "图")}" />
        <div class="fighot" hidden></div>
      </div>
      ${f.caption_auto ? `<div class="figcap-auto" title="本页没有可用题注，这是从图区附近自动找回的题注文本（不是绑定结果）">
        <span class="tag">题注（自动提取）</span>${esc(String(f.caption_auto).slice(0, 220))}</div>` : ""}
      <div class="muted small" style="padding:0 2px 2px"
           title="图卡绑定的图区（页面归一化坐标）+ 裁图内容指纹">图区 x ${Math.round((f.x0 || 0) * 100)}–${Math.round((f.x1 || 0) * 100)}% ·
        y ${Math.round((f.y0 || 0) * 100)}–${Math.round((f.y1 || 0) * 100)}% ·
        r${esc(String(f.idx ?? 0))} · ${esc(String(f.img_sha || "—"))}</div>
      <div class="figbar">
        <button class="small ghost" data-act="figtext">图内文字</button>
        <span class="muted small figstate" title="${esc((f.admit && ("来源 " + f.admit.path + " · 分 " + f.admit.score)) || "")}">${f.span === "full" ? "跨栏大图" : "单栏图"} · ${esc(kindLabel(f.kind))}</span>
        ${f.order_warn ? `<span class="badge" style="background:#5a3f1f;color:#ffe9c0"
             title="${esc(f.order_warn)}">顺序异常</span>` : ""}
      </div>
    </div>`;
}

/** 图区 IoU：/doc/figures 的 region 顺序按面积排，与题注顺序无关，只能靠几何配对。
 *
 * ⚠️ **公式与 `zjnote/reading/geom.py::iou()` 同源，不要单独演化**（第四十八轮 P1-4 / 扫描 B8·C8）：
 * 后端唯一实现是 `geom.iou`（dict/4 元组、EPS=1e-12、union = A+B-inter、inter/union），
 * 本函数是它的 JS 副本（同样的 min/max 相减顺序、同样的 `ua` 定义）。前后端各算一遍的阈值
 * （crop_rect 0.95 / 卡片配对 0.5 / 去重 0.55）必须共用同一度量，否则 borderline 会
 * 一边过一边不过（历史 v1.21.0 / v1.44.4）。`1e-12` 是旧的 `ua > 0` 的等价下限：
 * 归一化页面的矩形面积远大于它（实测最小 8.7e-3），对真实数据是恒等（200 对真实矩形逐位对拍 max|Δ|=0）。
 * 改后端公式时必须同步改这里；反之亦然。
 */
function _iou(a, b) {
  const ix = Math.min(a.x1, b.x1) - Math.max(a.x0, b.x0);
  const iy = Math.min(a.y1, b.y1) - Math.max(a.y0, b.y0);
  if (ix <= 0 || iy <= 0) return 0;
  const inter = ix * iy;
  const ua = (a.x1 - a.x0) * (a.y1 - a.y0) + (b.x1 - b.x0) * (b.y1 - b.y0) - inter;
  return ua > 1e-12 ? inter / ua : 0;
}

const _figCache = new Map();       // "page:raw|tr" -> Promise<regions>
const _figZh = new Map();          // page -> 已翻译 payload（v1.19.0 R18-②：避免 raw 覆盖 translated 导致来回重绘）

/** v1.38.0（P1 ②）：**换文档必须清空这三个缓存**。
 *
 * 症状（用户 2026-11-19）："论文 A 的图 4 明明翻好了，看几篇别的再回来却要重建+重翻译，
 * 中间也没有版本迭代，译好的应该已经固化了才对"。
 * 真因在这里：`_figZh` / `_figCache` / `_zhTry` 的 key **只有页码、没有 docId**。
 * 论文 A 的 p9 缓存后，切到论文 B 的 p9 会命中 A 的数据 —— 那份 payload 的 `crop_rect`
 * 与 B 的图卡对不上，前端于是显示"图区已更新 · 点此重算"（`rail.js` 的 IoU<0.95 分支），
 * 用户读成"译好的又丢了"。后端侧车一直是好的（实测 AgentSSL p8：`stage=translated`、
 * 59 条全译、`IoU(sidecar, fig)=1.0000`），坏的是前端这份**跨文档的脏缓存**。
 */
export function clearFigureCaches() {
  _figZh.clear();
  _figCache.clear();
  _zhTry.clear();
  // 第四十八轮 P2-C：后台预取的**定时器与"已预取"标记**也必须清 ——
  // 定时器不清会在切文档后 800ms 触发一次对**新文档**的预取（带着旧代次的判断虽然会拦，
  // 但"取消"要显式做，不靠巧合）；标记不清会让同一页在新文档里永远不再预取。
  try { cancelFigPrefetch(); } catch (e) { /* ignore */ }
  try { _figPrefetch.seen.clear(); } catch (e) { /* ignore */ }
  // v1.39.0（第三十九轮 B34/B35 热修）：**这两个也必须清**。
  //  · `_figErr` 的键是 **fig_idx**（图卡序号，每篇都从 0/1 开始）—— 不清的话，
  //    切到另一篇的同序号图卡会把**上一篇的错误提示**渲染出来（"图内文字失败：…"）；
  //  · `st.tblZh` 的键是 **block_id**（页内块序号，同样跨文档重号）—— 不清的话
  //    表头译文会**串篇**（A 的表头中文显示在 B 的表上）。
  //  两者与上面三个缓存是同一类根因（"键里只有页内序号、没有文档身份"），之前只清了前三个。
  try { _figErr.clear(); } catch (e) { /* 忽略 */ }
  try { if (st) st.tblZh = {}; } catch (e) { /* 忽略 */ }
}

function figureRegions({ force = false, translate = true } = {}) {
  const p = st.page;
  const key = `${p}:${translate ? "tr" : "raw"}`;
  // v1.19.0（R18-②）：**只在成功时缓存**。旧实现把 catch 后的 {error} 也塞进缓存 →
  // 第一次网络抖动之后，本页再点都立刻返回同一个错误（用户"有几次点图内文字会失败"的真因）。
  // 且**识别与翻译分开缓存**：先拿"只识别"（毫秒级本地/短调用）铺热区，再后台补译文。
  if (force) {
    _figCache.delete(`${p}:tr`); _figCache.delete(`${p}:raw`); _figZh.delete(p);
    _zhTry.delete(p);        // P4：强制重建 ⇒ 补译计数也重来，否则"再试一次"会立刻被判 done
  }
  if (!_figCache.has(key)) {
    const pr = api.figures(st.docId, p, st.target || "zh", force, translate)
      .then((d) => {
        if (!d || d.error) { _figCache.delete(key); return d || { error: "空响应" }; }
        return d;
      })
      .catch((e) => { _figCache.delete(key); return { error: String((e && e.message) || e) }; });
    _figCache.set(key, pr);
  }
  return _figCache.get(key);
}

/** 空闲预取当前页图内文字（R18-②；第四十八轮 P2-C 重做）。
 *
 * 现场：用户"图内文字的实时加载还是偏慢"——点开一页图，1 个图区冷页 47 s、4 个图区 75 s
 * （`.work/r48/perf/targets-before.json`，真 LLM）。根因是**等用户点了才开始识别**。
 *
 * 第四十八轮起改成：
 *   ① **渲染后空闲 800 ms** 才发（不跟首帧抢带宽/CPU；旧实现用 requestIdleCallback(2500)，
 *      既不可配也没有 800ms 的明确口径）；
 *   ② 请求 **`translate=false`（只识别）**：服务端这条路径**不建 LLM 客户端**、不调模型，
 *      成本≈本地 OCR（实测 1.3–4.8 s/页），换来"点按钮时首帧热区已经在缓存里"；
 *      译文仍由 `showFigText` 的第二段请求补（两段式不变）。
 *   ③ **去重**：`${docGen}:${page}` 只预取一次；已有 `p:raw` 缓存或已译 payload 就不发；
 *   ④ **切文档/翻页即取消**：定时器里再验一次 `st.docGen / st.page`，不等 async 回来靠过滤。
 *   ⑤ **默认开、可关**：`st.figPrefetch === false` 关闭（设置页/常量都可以写这个键）。
 *
 * ⚠️ 为什么可以放心用"只识别"温首帧：这条路径（服务端 `llm is None`）的识别只能退到本地 OCR，
 * 质量低于 VLM，所以服务端**预览不落盘**（`api/app.py::doc_figures` 显式传
 * `analyze_page(persist=False)`，与 P6-1 一致：写盘与否只由调用方参数决定）——
 * 预取只把"热区预览"返回给前端缓存，不写用户库、也不会被后续请求当权威结果复用
 * （万一遇到旧版本留下的 `source="ocr-only"` 侧车，带 LLM 的请求也会重跑 VLM）。
 */
// >>> FIG_PREFETCH_BLOCK（tests/test_round48_fig_perf.py 按这对标记抽到 node 里跑）>>>
const FIG_PREFETCH_DELAY = 800;
const _figPrefetch = { timer: 0, seen: new Set() };

function _figPrefetchKey() {
  return `${st.docGen || 0}:${st.page}`;
}

export function cancelFigPrefetch() {
  if (_figPrefetch.timer) {
    try { clearTimeout(_figPrefetch.timer); } catch (e) { /* ignore */ }
    _figPrefetch.timer = 0;
  }
}

/** 探针（门禁/排障）：预取开关、等待中的定时器、已预取的 `${docGen}:${page}` 键。 */
export function figPrefetchState() {
  return {
    enabled: st.figPrefetch !== false,
    delayMs: FIG_PREFETCH_DELAY,
    pending: !!_figPrefetch.timer,
    seen: Array.from(_figPrefetch.seen).slice(-20),
    cacheKeys: Array.from(_figCache.keys()),
  };
}

function prefetchFigText() {
  if (st.figPrefetch === false) return;          // 设置可关
  if (!st.docId || !st.page) return;
  const gen = st.docGen;
  const page = st.page;
  const key = _figPrefetchKey();
  if (_figPrefetch.seen.has(key)) return;        // 同一代 + 同一页只预取一次
  // 客户端已有本页数据（只识别缓存 / 已译 payload）⇒ 不需要再发请求
  if (_figCache.has(`${page}:raw`) || _figZh.has(page)) {
    _figPrefetch.seen.add(key);
    return;
  }
  cancelFigPrefetch();                           // 新的一页/一次重绘：旧定时器作废
  _figPrefetch.timer = setTimeout(() => {
    _figPrefetch.timer = 0;
    // 切文档 / 翻页 / 重绘到别的页 ⇒ 取消（这一条是"取消"的真正执行点）
    if (st.docGen !== gen || st.page !== page) return;
    if (!st.docId) return;
    _figPrefetch.seen.add(key);
    if (_figPrefetch.seen.size > 200) _figPrefetch.seen.clear();   // 防长会话里无限增长
    // translate=false：服务端只识别不调模型（便宜），把首帧热区提前备好
    figureRegions({ translate: false }).catch(() => { /* 预取失败不影响点击路径 */ });
  }, FIG_PREFETCH_DELAY);
}
// <<< FIG_PREFETCH_BLOCK <<<

const _zhTry = new Map();        // page -> {n, done}：本页补译尝试状态（P4）
const ZH_TRIES = 3;
const ZH_DELAYS = [600, 1500, 3000];

/** 有界补译（P4，v1.29.0）。
 *
 * 旧实现（v1.19.0 起）只发一次 `translate:true`，`.catch(() => {})` 把失败吞掉；
 * 而且 `_figZh.has(page)` 一旦命中就再也不试 —— 用户必须"退出再进"才能看到译文。
 * 现在：最多 3 次退避重试 + 状态行显示 `译文补全中 i/3` + 全部失败给原因和手动入口。
 *
 * ⚠️ 每次重试前**必须** `_figCache.delete("page:tr")`：`figureRegions()` 缓存的是 **promise**，
 * 不清掉就会把同一个"没有中文"的旧响应拿回来——重试变成空转（这一条是本轮最容易踩的坑）。
 */
function _ensureZh(btn, state, baseLine) {
  const p = st.page;
  // P1-3a（A2）：补译是秒级后台请求（600/1500/3000 ms 退避），回来时文档可能已切换；
  // 若继续 `_figZh.set(p, d2)` 会把 A 文档译文写进 B 文档同页码缓存。
  const _docAt = st.docGen;
  const cur = _zhTry.get(p) || { n: 0, done: false };
  if (cur.done) return Promise.resolve(false);
  _zhTry.set(p, cur);
  const step = async (i) => {
    if (cur.done || i >= ZH_TRIES) return false;
    if (i > 0) await new Promise((r) => setTimeout(r, ZH_DELAYS[i] || 3000));
    cur.n = i + 1;
    if (state && state.isConnected) {
      state.innerHTML = `${esc(baseLine)} <span class="muted">· 译文补全中 ${cur.n}/${ZH_TRIES}…</span>`;
    }
    _figCache.delete(`${p}:tr`);
    let d2 = null;
    try { d2 = await figureRegions({ translate: true }); }
    catch (e) { d2 = { error: String((e && e.message) || e) }; }
    if (_docAt !== st.docGen) return false;   // P1-3a（A2）：文档已切换 → 丢弃 in-flight 补译响应
    const zh = !!(d2 && !d2.error && (d2.regions || []).some((r) => (r.texts || [])
      .some((t) => /[\u4e00-\u9fff]/.test(String(t.target || "")))));
    if (zh) {
      cur.done = true;
      _figZh.set(p, d2);                 // ★ 先存：重绘时直接用，不会再退回 raw
      try { showFigText(btn); } catch (e) { /* ignore */ }
      return true;
    }
    if (i + 1 >= ZH_TRIES) {
      cur.done = true;
      const why = (d2 && d2.error) ? String(d2.error).slice(0, 80) : "服务端仍返回未翻译";
      if (state && state.isConnected) {
        state.innerHTML = `${esc(baseLine)} · <span style="color:#a15c00">补译失败：</span>`
          + `<span class="muted">${esc(why)}</span> · `
          + `<a href="#" id="figzhretry" style="text-decoration:underline">再试一次</a>`;
        const a = state.querySelector("#figzhretry");
        if (a) a.onclick = (ev) => {
          ev.preventDefault();
          _zhTry.delete(p);              // 手动重来：计数清零（上限依旧 3 次）
          _ensureZh(btn, state, baseLine);
        };
      }
      return false;
    }
    return step(i + 1);
  };
  return step(0);
}

/** 点「图内文字」→ 拉 VLM 结果 → 铺热区（悬停出中文） */
/** v1.30.0（P2b）：**单卡重建** —— 只重跑这一张卡的图内文字。
 *
 * 为什么需要：旧方案只有"重建这一页"。整页重建的成本是这张卡的 N 倍，而**失败是按卡发生的**
 * （用户原话："多打开几篇后，图内翻译就会经常失败"——坏的往往只有一张图）。
 * 后端 `POST /doc/figure_rebuild` 只重跑该 `fig_idx` 的 region（1 次 OCR + 该区翻译），
 * 其余区域一字不动，并把结果并回侧车；这里负责"点完真的看到结果"：
 * ① busy 锁（连点不重复发）；② 带 `st._force` 重取图内文字（不吃客户端缓存）；
 * ③ 成功后清掉本页 `p:tr` / 图区缓存与这张卡的错误记忆，再走一遍正常渲染。
 * 不做 `__zjnoteRailRerender`：单卡重建不改版面（`crop_rect` 由版面 rect 重算，天然对齐），
 * 版面没变就不该整页重绘——重绘会把用户已展开的其他卡片收回去。
 */
const _figRebuildCard = (box, btn, st2, b, link) => {
  const idx = Number((b.fig && b.fig.idx) ?? 0);
  if (!link || link.dataset.busy === "1") return;
  link.dataset.busy = "1"; link.style.pointerEvents = "none";
  const label = link.textContent;
  link.textContent = "重建这张图中…（约 10–30 秒）";
  const done = (okText, bad) => {
    delete link.dataset.busy; link.style.pointerEvents = "";
    link.textContent = label;
    if (bad) toast(bad, false);
    else if (okText) toast(okText, true);
    btn.disabled = false;
    showFigText(btn);
  };
  api.figRebuild(st2.docId, st2.page, idx, st2.target || "zh").then((r) => {
    if (r && r.error) {
      // 版面已变（`binding_missing`）→ 单卡重建无从下手，退回"重建这一页"的既有路径
      if (r.binding_missing) st2._force = true;
      return done("", `重建失败：${String(r.error).slice(0, 90)}`);
    }
    _figCache.delete(st2.page);
    _figZh.delete(st2.page);
    _figErrClear(idx);
    st2._force = true;                       // 重建改了侧车 → 必须绕开客户端缓存
    st2._figStale = 0;
    return done(`这张图已重建 · 可铺 ${r.texts_renderable || 0}/${r.texts_total || 0} 处 · ${r.stage || ""}`);
  }).catch((e) => {
    done("", `重建失败：${String((e && e.message) || e).slice(0, 90)}`);
  });
};

/** v1.30.0（P3）：**图内浮层** —— "已译但铺不出热区"的那几段，直接摊在图上。
 *
 * 用户的抱怨是"另 2 段已译 · 查看"看起来跟图**没关系**（它在卡片下方的折叠列表里），
 * 而他要的是"不能在图上显示吗？"。这里就把它搬到图上：图右上角一枚徽标（`译 N`），
 * 点开是一块**落在图片区域内**的浮层，逐条列 原文 / 译文，可复制、可关。
 *
 * 纪律（不可越界）：这些条目**没有图上坐标**（`snap=unlocated` 或框退化），
 * 所以徽标**只表明"还有 N 段译文在这儿"，绝不在图上画框、不指位置**——画了就是编坐标。
 * 浮层里明说"无图上坐标"，用户不会误以为它指向某处；真要定位得等坐标侧修复（引线锚定本轮不做）。
 */
const _figHiddenUI = (box, hidden, state) => {
  // 每次渲染重建（卡片会被整批重绘，旧节点必须先清，否则会叠出两份）
  box.querySelectorAll(".figzbadge,.figzpanel").forEach((el) => el.remove());
  if (!hidden || !hidden.length) return;
  const host = box.querySelector(".figimg");
  if (!host) return;
  const items = hidden.slice(0, 40);
  const badge = document.createElement("button");
  badge.type = "button";
  badge.className = "figzbadge";
  badge.title = `另有 ${hidden.length} 段已译文字没有图上坐标，无法铺成热区；点开在图上看`;
  badge.textContent = `译 ${hidden.length}`;
  host.appendChild(badge);

  const panel = document.createElement("div");
  panel.className = "figzpanel";
  panel.hidden = true;
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "无图上坐标的已译文字");
  panel.innerHTML = `<div class="figzhead">
      <span class="figztitle">另 ${hidden.length} 段已译 · <span class="muted">无图上坐标，未画框</span></span>
      <span class="figzacts">
        <a href="#" class="figzcopy">复制</a><a href="#" class="figzclose">关闭</a>
      </span>
    </div>
    <ol>${items.map((t) =>
      `<li><span class="src">${esc(String(t.source || "").slice(0, 200))}</span>`
      + `<span class="tgt">${esc(String(t.target || "").slice(0, 240))}</span></li>`).join("")}</ol>
    ${hidden.length > items.length ? `<div class="figzmore muted">还有 ${hidden.length - items.length} 条未列出（复制可取全）</div>` : ""}`;
  host.appendChild(panel);

  const toggle = (open) => {
    panel.hidden = !open;
    badge.classList.toggle("on", !!open);
    if (open) {
      // 浮层永远落在图片区域内：容器不够高时只压缩自己（滚动），不越出卡片
      panel.style.maxHeight = `${Math.max(120, Math.round(host.clientHeight * 0.72))}px`;
    }
  };
  badge.onclick = (e) => { e.preventDefault(); e.stopPropagation(); toggle(panel.hidden); };
  const close = panel.querySelector(".figzclose");
  if (close) close.onclick = (e) => { e.preventDefault(); e.stopPropagation(); toggle(false); };
  const cp = panel.querySelector(".figzcopy");
  if (cp) cp.onclick = (e) => {
    e.preventDefault(); e.stopPropagation();
    const txt = hidden.map((t, i) => `${i + 1}. ${String(t.source || "")}\n   ${String(t.target || "")}`).join("\n");
    copyText(txt).then((ok) => toast(ok ? `已复制 ${hidden.length} 段` : "复制不可用", !!ok))
      .catch(() => toast("复制不可用", false));
  };
  // 状态行也给一个入口（同一个浮层，不另造一套列表）
  if (state && state.isConnected) {
    state.innerHTML = `${esc(state.textContent || "")} · `
      + `<a href="#" class="figzopen" style="text-decoration:underline">另 ${hidden.length} 段已译</a>`;
    const open = state.querySelector(".figzopen");
    if (open) open.onclick = (e) => { e.preventDefault(); toggle(true); };
  }
  return panel;
};

async function showFigText(btn) {
  const box = btn.closest(".figbox");
  if (!box) return;
  const card = box.closest(".par");
  // P1-3a（A2）：捕获换文档代数。`showFigText` 里有多个 await（figureRegions 的 VLM/翻译是秒级），
  // await 回来后文档可能已切换 —— 此时 in-flight 响应若继续写 `_figZh`，会把 A 文档的图内文字
  // 写进 B 文档同页码缓存（跨文档串数据，仅靠几何 IoU 兜底不可靠）。
  // 与 index.js 译文路径一致：await 后 `if (_docAt !== st.docGen) return;` 丢弃过期响应。
  const _docAt = st.docGen;
  // v1.27.0（S3）：**连点守卫**。用户实测"连点两下重建"，因为"重建这一页"这个链接
  // 在调用前会把 btn 置回 enabled，所以两下会并发发两次 `force=true` 的 /doc/figures，
  // 服务端同一页被分析两遍 → 侧车互相覆盖（热区数在两次结果之间漂移）。
  // 这里按"页 + 卡"加在途锁：第二次点击直接忽略；链接本身也立即禁用。
  const _k = `${st.page}:${card ? card.dataset.blockId : ""}`;
  st._figBusy = st._figBusy || new Map();      // v1.30.0（P0a）：Set → Map，存"开始时间"
  const _busyAt = st._figBusy.get(_k);
  if (_busyAt) {
    // **僵尸锁兜底**：`finally` 只在函数正常返回/抛错时执行。一旦请求永远不返回
    //（旧 `api.js` 没有超时），这把锁就永久占住 —— 用户看到的正是"重建这一页点一次后彻底失效"。
    // 现在：>200 s 视为僵尸、强制接管；否则照旧忽略连点。
    if (Date.now() - _busyAt < 200000) return;
    st._figBusy.delete(_k);
  }
  st._figBusy.set(_k, Date.now());
  // 按 **block_id** 反查块（`data-block` 是「去掉 junk 之后」的渲染序号，
  // 直接当 visibleBlocks() 下标用会错位 —— 这正是 P2 要根治的那类下标映射坑）
  const bid = card ? card.dataset.blockId : "";
  const state = box.querySelector(".figstate");
  const layer = box.querySelector(".fighot");
  // v1.25.0：**点得太早**时块还没进 `st.layout`（DOM 先于数据就绪）→ 旧实现直接 return，
  // 用户看到的就是"点了没反应、状态还是原样"（门禁 V43/V49 冷页实测 40 s 无热区）。
  // 现在最多等 3×300 ms，并给出"准备中…"的可读状态。
  let b = bid ? visibleBlocks().find((x) => x.block_id === bid) : null;
  if (!b || !(b.fig)) {
    if (state) state.innerHTML = `<span class="spinner small"></span> 准备中…`;
    await new Promise((r) => setTimeout(r, 300));
    b = bid ? visibleBlocks().find((x) => x.block_id === bid) : null;
  }
  if (!b || !b.fig || !layer) {
    if (state) state.textContent = "页面数据还没就绪（稍后再点一次）";
    return;
  }
  btn.disabled = true;
  // v1.21.0（R20-①）：用户明确说"5–20 秒我能等，但不能没有理由地失败/重试还失败"。
  // 所以这里必须有**持续可见的进度**（计时器），失败必须带**具体原因**，重试必须真的重来。
  const _t0 = Date.now();
  const _fmt = () => `${Math.round((Date.now() - _t0) / 1000)}s`;
  state.innerHTML = `<span class="spinner small"></span> 识别图内文字…首次约 5–20 秒 `
    + `<span class="muted" data-elapsed>0s</span>`;
  clearInterval(st._figTimer);
  st._figTimer = setInterval(() => {
    const el = state.querySelector("[data-elapsed]");
    if (el) el.textContent = _fmt(); else clearInterval(st._figTimer);
  }, 500);
  try {
    // v1.38.0（F1）：**过期的图内文字缓存自动失效，而不是让用户"点此重算"**。
    // 用户症状：明明翻过的图，隔几篇回来要重建+重翻译（中间没有任何版本迭代，译好的本该固化）。
    // 根因是 `_figZh` 的 key 只有页码（见 `clearFigureCaches` 的注释）；换文档时虽然已经清过，
    // 但"版面重算过、侧车 crop_rect 因此变了"也会造成同样的不一致。
    // 这里在**用缓存之前**先比对一次：缓存的 crop_rect 与当前图卡 IoU<0.95 ⇒ 丢掉重取。
    // 只丢一次、不递归、不额外加请求 —— 本来就要发的那次 `/doc/figures` 会拿到最新侧车。
    // 判据：缓存里**有没有任何一个 region** 与当前图卡对得上。一个都没有 ⇒ 这份缓存
    // 不是这张图的（跨文档残留 / 版面重算后坐标变了）⇒ 丢弃重取。
    // 用"任一匹配才保留"而不是"第一个必须匹配"：一页可能有多张图，缓存里也多个 region，
    // 拿第一个去比会误删。误删的代价只是多一次本来可省请求，不会出错。
    const _cached0 = _figZh.get(st.page);
    if (_cached0 && b.fig && (_cached0.regions || []).length) {
      const _okAny = (_cached0.regions || []).some((r) => {
        const cr = r.crop_rect || r.rect;
        return cr && _iou(cr, b.fig) >= 0.95;
      });
      if (!_okAny) {
        _figZh.delete(st.page);
        _figCache.delete(`${st.page}:tr`);
        _figCache.delete(`${st.page}:raw`);
      }
    }
    // 先拿"只识别"结果（快）→ 立即铺热区；译文在后台补，到了再重绘一次
    const d = _figZh.get(st.page) || await figureRegions({ translate: false, force: !!st._force });
    if (_docAt !== st.docGen) return;   // P1-3a（A2）：文档已切换 → 丢弃本次 in-flight 响应
    st._force = false;
    if (d.error) throw new Error(d.error);
    let regs = (d.regions || []).filter((r) => r.rect);
    // v1.26.0（S3）：新类卡（无题注图/题注救回）的图内文字是**按需识别**的——
    // 服务端先给区域但 `pending=true`（不 OCR）。首次点开时带 force 重取一次，
    // 用户就不会再看到"这张图暂时没有对应的图区（版面绑定缺失）"。
    if (regs.length && regs.every((r) => !(r.texts || []).length) && (d.stage || "") === "recognized") {
      const d2 = await figureRegions({ translate: false, force: true });
      if (_docAt !== st.docGen) return;   // P1-3a（A2）：文档已切换 → 丢弃
      if (d2 && !d2.error && (d2.regions || []).some((r) => (r.texts || []).length)) {
        regs = (d2.regions || []).filter((r) => r.rect);
        _figZh.set(st.page, d2);          // P1-3a（A2）：写缓存前已判 docGen；原 `st._figZh` 是笔误（undefined 会抛错吞掉缓存）
      }
    }
    // ---------------------------------------------------------------------
    // v1.22.0（R21-①）：**服务端显式映射，前端不再猜区域**。
    // 旧实现 `argmax IoU(region.rect, fig)` 让"三套区域真相"隐式对齐，任何一处变化都会错配
    // （症状在"未识别 / 点此重算 / 热区落到别的图上"之间漂移）。现在服务端给出
    // `manifest[fig_idx] → region_id`，这里只查表。
    // 兼容：老 payload 没有 manifest 时退回 IoU，并在控制台留痕（便于发现漏升级）。
    const man = Array.isArray(d.manifest) ? d.manifest : null;
    const wantIdx = Number((b.fig && b.fig.idx) ?? 0);   // v1.22.0：本作用域只有 b（块），图卡元数据在 b.fig
    const ent = man ? man.find((m) => Number(m.fig_idx) === wantIdx) : null;
    let best = null, bs = 0;
    if (ent && ent.region_id) {
      best = regs.find((r) => String(r.region_id) === String(ent.region_id)) || null;
      bs = best ? 1 : 0;
    } else if (!man) {
      console.warn("[figtext] 服务端未返回 manifest（旧 sidecar？），退回 IoU 猜测", st.docId, st.page);
      for (const r of regs) {
        const sc = _iou(r.rect, b.fig);
        if (sc > bs) { best = r; bs = sc; }
      }
    }
    // 诊断信息挂在这张卡上（全局 __figMatch 会被后点的卡片覆盖，排障时不可靠）
    box.__figDbg = { doc: st.docId, page: st.page, fig_idx: wantIdx,
                     manifest: ent || null, binding_missing: !!d.binding_missing,
                     regions: regs.length, best: best ? best.region_id : null,
                     from_manifest: !!ent };

    // ① 版面里有图卡，但服务端说"没有对应图区"（绑定缺失）→ 明确讲清，给重建按钮
    if (d.binding_missing && (!ent || !ent.region_id)) {
      layer.innerHTML = "";
      layer.hidden = true;
      // v1.30.0（P2）：把**原因**说出来。旧实现只有一句"版面绑定缺失"，
      // 用户分不清"这页没有图卡"和"有卡但没映射到图区"，只能反复点重建。
      const _why = { no_cards: "这页没有可用的图卡",
                     cards_without_region: "这页有图卡，但都没映射到图区" }[d.binding_why || ""]
        || "版面绑定缺失";
      state.innerHTML = `<span style="color:#a15c00">这张图暂时没有对应的图区</span>`
        + `<span class="muted">（${esc(_why)}）</span> · `
        + `<a href="#" id="figrebuild" style="text-decoration:underline">重建这一页</a>`;
      const rb = box.querySelector("#figrebuild");
      if (rb) rb.onclick = (e) => {
        e.preventDefault();
        if (rb.dataset.busy === "1") return;        // v1.27.0：连点不再发第二次请求
        rb.dataset.busy = "1"; rb.style.pointerEvents = "none";
        st._force = true; btn.disabled = false;
        Promise.resolve(showFigText(btn)).finally(() => {
          delete rb.dataset.busy; rb.style.pointerEvents = "";
        });
      };
      window.__figMatch = { regs: regs.length, binding_missing: true };
      return;
    }
    // ② manifest 说这张卡没有 region（例如这张图不是图区而是装饰块）→ 同样讲清
    if (ent && !ent.region_id) {
      layer.innerHTML = "";
      layer.hidden = true;
      // v1.30.0（P2b）：这张卡在**版面里有 rect、侧车里没有 region** —— 单卡重建正好对症
      // （只重跑这一张，不惊动同页其它图）；整页重建保留为次选。
      state.innerHTML = `<span class="muted">该图没有可识别的图区</span> · `
        + `<a href="#" id="figrebuild1" style="text-decoration:underline">重建这张图</a>`
        + ` · <a href="#" id="figrebuild" style="text-decoration:underline">重建这一页</a>`;
      const rb1 = box.querySelector("#figrebuild1");
      if (rb1) rb1.onclick = (e) => { e.preventDefault(); _figRebuildCard(box, btn, st, b, rb1); };
      const rb2 = box.querySelector("#figrebuild");
      if (rb2) rb2.onclick = (e) => {
        e.preventDefault();
        if (rb2.dataset.busy === "1") return;
        rb2.dataset.busy = "1"; rb2.style.pointerEvents = "none";
        st._force = true; btn.disabled = false;
        Promise.resolve(showFigText(btn)).finally(() => {
          delete rb2.dataset.busy; rb2.style.pointerEvents = "";
        });
      };
      window.__figMatch = { regs: regs.length, best: null, no_region: true };
      return;
    }
    // 只留有字母的标签：坐标轴刻度（"5"/"0.91"/"1000"）铺热区只是噪声，
    // 悬停也只会回一个同样的数字 —— 这类条目留在 sidecar 里，但不进热区。
    const all = (best && best.texts) || [];
    // v1.29.0（P3）：**不再按宽度砍热区**。宽度不是缺陷特征——
    // 实测三篇+跨栏样本里宽 >0.15 页的条目 105 条，96 条是单行标签/子图标题（高度 p90 仅 0.0197 页），
    // 例如 `Thin Wrapper Layer (Data-Type Translation)`（0.282 页）本身就是译好的真内容。
    // 真正该跳过的是①**并起来的框**（后端按"框内词间洞 >2% 页宽"标 `merged`，实测 9 条全中）；
    // ②**又宽又高的整块框**（宽 >0.28 且高 >4.5% 页高）——铺成热区会盖住一片。
    // ⚠️ 高度不能单独当判据：旋转轴标题是"高而窄"（宽 0.012、高 0.057），砍了就是丢坐标轴。
    const _notLabel = (t) => {
      // v1.37.0 续修：**OCR 字母汤不铺热区**。后端在落盘前给这类条目打 `garbage`
      // （判定：模型原样退回 + 全部 ≥4 字母 token 都没在库内 PDF 正文出现过；
      //  全库只命中 13 条，且这 13 条都没有译文）。口径以 `figures.renderable()` 为准。
      if (t && (t.garbage === true || t.kind === "garbage")) return true;
      if (t && t.merged === true) return true;
      // v1.30.0（第 13 轮）：**空白框不画**。后端 `renderable()` 早就有这条（`box_empty` = 框底下
      // 没有墨迹，画出来只是个空热区），前端一直没跟 —— 实测 `ml.efficiency/2609.30998` p3：
      // 后端可铺 81、界面铺出 85，差的 4 条正是 `box_empty`（W66 对账因此判红）。
      // 口径以 `figures.renderable()` 为唯一真相，前端跟着它走。
      if (t && t.box_empty === true) return true;
      const b = t && (t.box_page || t.box);
      if (!(Array.isArray(b) && b.length === 4)) return true;
      const w = Number(b[2]) - Number(b[0]), h = Number(b[3]) - Number(b[1]);
      if (!(w > 0 && h > 0)) return true;
      return w > 0.28 && h > 0.045;
    };
    const _isWidePage = (t) => {
      const b = t && (t.box_page || t.box);
      return Array.isArray(b) && b.length === 4 && (Number(b[2]) - Number(b[0])) > 0.28;
    };
    const texts = all.filter((t) => /[A-Za-z]/.test(String(t.source || "")) && !_notLabel(t));
    // v1.14.0（P2）：**用前校验坐标契约**。sidecar 里的 crop_rect 必须与版面图区一致，
    // 否则热区会整体错位到另一块图上（"悬停 A 出 B"）。不一致就不铺，给一键重算入口。
    const crop = (best && (best.crop_rect || best.rect)) || (ent && ent.rect) || null;
    if (best && crop) {
      const io = _iou(crop, b.fig);
      if (io < 0.95) {
        layer.innerHTML = "";
        layer.hidden = true;
        state.innerHTML = `图区已更新 · <a href="#" id="figrecalc" style="text-decoration:underline">点此重算</a>`;
        const rc = box.querySelector("#figrecalc");
        if (rc) rc.onclick = async (e) => {
          e.preventDefault();
          // v1.30.0（P0b）：**重算必须把"版面"和"图内文字"一起刷**。
          // 旧实现只重取了图内文字（`api.figures(force=true)`），前端手里的 `b.fig` 还是旧的
          // —— 重建回来的 `crop_rect` 自然仍与它对不上，于是点两次就掉进"两次比对都不一致"死路。
          rc.textContent = "重算中…";
          let why = "";
          try {
            await api.figures(st.docId, st.page, st.target || "zh", true);
            // 再让阅读器**重取版面并重绘**：让前端手里的 `b.fig` 与侧车的 `crop_rect` 同源。
            // （`/doc/layout` 没有 force 参数、也没有进程内缓存，重取即最新；用已有的
            //  `__zjnoteRailRerender` 钩子，不新造一套渲染路径。）
            try {
              if (typeof window.__zjnoteRailRerender === "function") {
                await window.__zjnoteRailRerender();
              }
            } catch (err) { why = String((err && err.message) || err); }
          } catch (err) { why = String((err && err.message) || err); }
          _figCache.delete(st.page);
          _figZh.delete(st.page);
          if (why) toast(`重算未完全成功：${why.slice(0, 80)}`, false);
          st._figStale = 0;                     // 手动重算成功即清零计数，不再累加到死路
          btn.disabled = false;
          showFigText(btn);
        };
        st._figStale = (st._figStale || 0) + 1;
        if (st._figStale >= 2) {
          // 连续两次仍不一致：不再给"点此重算"（用户原话"多次点击重算依旧没看到重算"）
          // v1.30.0（P2b）：**不再只给"复制诊断信息"**。连续两次不一致说明侧车里的 `crop_rect`
          // 已经不是这张卡的坐标了 —— 单卡重建会按版面 rect 重算裁剪，正好把两者拉回同源，
          // 且只动这一张卡（不再"重算整页 → 其它图跟着抖"）。
          state.innerHTML = `<span style="color:#c53030">图区与版面两次比对都不一致</span> · `
            + `<a href="#" id="figrebuild1" style="text-decoration:underline">重建这张图</a>`
            + ` · <a href="#" id="figdiag" style="text-decoration:underline">复制诊断信息</a>`;
          const rb1 = box.querySelector("#figrebuild1");
          if (rb1) rb1.onclick = (ev) => { ev.preventDefault(); _figRebuildCard(box, btn, st, b, rb1); };
          const dg = box.querySelector("#figdiag");
          if (dg) dg.onclick = (ev) => {
            ev.preventDefault();
            const info = `doc=${st.docId} page=${st.page} fig_idx=${(b.fig && b.fig.idx) ?? 0} `
              + `fig=${JSON.stringify(b.fig)} crop=${JSON.stringify(crop)} iou=${io.toFixed(3)} `
              + `manifest=${JSON.stringify(ent || null)} build=${window.__zjnoteBuild || ""}`;
            // v1.23.0（R22-①）：**诊断信息永不把页面搞崩**。
            // 旧实现裸调 navigator.clipboard + 一个没导入的 `toast`（全局同名 `<div id="toast">`
            // 让它变成 "toast is not a function"）→ 直接把全局报错栏点亮。
            // 现在：copyText 三级降级；复制失败就把内容贴到状态行（用户能手动选中复制）。
            copyText(info).then((ok) => {
              if (ok) toast("诊断信息已复制", true);
              else {
                const line = dg.closest(".figbox").querySelector(".figstate");
                if (line) {
                  line.innerHTML = `<span class="muted small">复制不可用，请手动选中：</span>`
                    + `<code style="user-select:all;word-break:break-all">${esc(info.slice(0, 300))}</code>`;
                }
              }
            }).catch(() => { /* copyText 自身已兜底，这里再兜一层 */ });
          };
          window.__figMatch = { regs: regs.length, best: best.region_id, stale: true,
                                escalated: true, iou: Number(io.toFixed(3)) };
          return;
        }
        window.__figMatch = { regs: regs.length, best: best.region_id, iou: Number(io.toFixed(3)),
                              stale: true, texts: all.length, kept: 0 };
        return;
      }
    }
    window.__figMatch = { regs: regs.length, best: best ? best.region_id : null,
                          iou: Number(bs.toFixed(3)), stale: false,
                          cropIoU: crop ? Number(_iou(crop, b.fig).toFixed(3)) : null,
                          texts: all.length, kept: texts.length };
    // v1.17.0（R16-①）：热区**只画框**，提示交给图卡内的单一浮层 `#fhtip`。
    // v1.19.0（R18-①）：**叠放顺序与容器降级**。
    //   实测 PipeDRAM p3：大框（整行/整段）后注入、z-index 全是 auto → 把小框压住，小字的框既点不到、
    //   视觉上也被背景盖住。现在：① 按面积**降序**注入（大框先画，小框后画在上）；
    //   ② 每框显式 z-index（面积越大越低）；③ "完全包含且文字长得多"的大框降级为
    //   `fh-container`（虚线、pointer-events:none，只作可视线索），保证小框永远可点。
    const F = { x0: b.fig.x0, y0: b.fig.y0, x1: b.fig.x1, y1: b.fig.y1 };
    const fw = Math.max(1e-6, F.x1 - F.x0), fh = Math.max(1e-6, F.y1 - F.y0);
    const items = [];
    for (const t of texts) {
      const snap = String(t.snap || "");
      if (snap === "unlocated") continue;      // 没定位到 → 宁可不画，也不乱指
      const bp = t.box_page || t.box || [0, 0, 0, 0];
      if (!(bp[2] > bp[0] && bp[3] > bp[1])) continue;
      const left = (bp[0] - F.x0) / fw, top = (bp[1] - F.y0) / fh;
      const w = (bp[2] - bp[0]) / fw, h = (bp[3] - bp[1]) / fh;
      items.push({ t, left, top, w, h, area: w * h, snap,
                   src: String(t.source || ""), tgt: String(t.target || ""),
                   fit: String(t.box_fit || ""), wide: _isWidePage(t) });
    }
    // ① 大面积在前（后画的在上）
    items.sort((a, z) => z.area - a.area);
    // ③ 容器判定（v1.20.0，R19-①）：**以后端标记为准**。
    //    后端 `_mark_container_sentence` 只在"几何包含且被包含文字不是自己子串"时标 container=true；
    //    整句（B 是 A 的子串）永远是 sentence，**不许降级**——旧几何规则会把整句框变成
    //    `pointer-events:none` 的虚线容器，压在底层，用户"长句框在最下层，看不到"。
    //    兼容老 sidecar（无标记）时退回几何规则，但要求文字至少是对方的 2 倍长且不是子串。
    const isContainer = new Array(items.length).fill(false);
    for (let i = 0; i < items.length; i++) {
      if (typeof items[i].t.container === "boolean") {
        isContainer[i] = items[i].t.container === true;
        continue;
      }
      for (let j = 0; j < items.length; j++) {
        if (i === j) continue;
        const A = items[i], B = items[j];
        if (A.src.length < 2 * Math.max(1, B.src.length)) continue;
        if (B.src && A.src.indexOf(B.src) >= 0) continue;   // B 是 A 的一部分 → A 是整句
        const ix = Math.max(0, Math.min(A.left + A.w, B.left + B.w) - Math.max(A.left, B.left));
        const iy = Math.max(0, Math.min(A.top + A.h, B.top + B.h) - Math.max(A.top, B.top));
        if (ix * iy <= 0) continue;
        const inter = ix * iy, small = Math.max(1e-9, Math.min(A.area, B.area));
        if (inter / small >= 0.97) isContainer[i] = true;
      }
    }
    const pct = (v) => `${(Math.max(-0.02, Math.min(1.02, v)) * 100).toFixed(2)}%`;
    layer.innerHTML = items.map((it, i) => {
      const precise = ["words", "ocr", "pixels", "ocr-zoom"].includes(it.snap);
      const est = !precise;
      const cls = `fh${est ? " est" : ""}${isContainer[i] ? " fh-container" : ""}`;
      // 面积越大 z-index 越低；同类里后画的自然在上
      const z = 900 - Math.round(it.area * 800) - (isContainer[i] ? 100 : 0);
      return `<span class="${cls}" style="left:${pct(it.left)};top:${pct(it.top)};width:${pct(it.w)};height:${pct(it.h)};z-index:${z}"
          data-src="${esc(it.src)}" data-tgt="${esc(it.tgt)}" data-snap="${esc(it.snap)}"${it.fit ? ` data-fit="${esc(it.fit)}"` : ""}${it.wide ? ' data-wide="1"' : ""}${it.t && it.t.kind ? ` data-kind="${esc(it.t.kind)}"` : ""}></span>`;
    }).join("");
    window.__figHot = { total: items.length, containers: isContainer.filter(Boolean).length,
                        maxW: items.reduce((m, x) => Math.max(m, x.w), 0),
                        fits: items.reduce((acc, x) => { acc[x.fit || "exact"] = (acc[x.fit || "exact"] || 0) + 1; return acc; }, {}) };
    layer.hidden = !texts.length;
    st._figStale = 0;
    st._figFail = 0;
    _figErrClear((b.fig && b.fig.idx) ?? 0);      // 成功 → 清掉历史错误（重绘后不再回显）
    box.classList.add("has-figtext");
    bindFigTip(box, layer);
    // v1.29.0（P5 修正）：**统计口径 = 真正画出来的那些**（`items`），不是 `texts`。
    // 旧实现用 `texts.length` 报"图内文字 N 处"，而 `texts` 里还留着 `unlocated` 的条目
    // （它们在下面画框时被 `continue` 掉）—— 实测 QIEO p4 头部报 24 处、实际只画了 23 个，
    // 更要命的是那条 unlocated 的文字（`Compiled once per hardware target; …`）
    // 被当成"已画"而从「另 N 段已译」里漏掉了（用户依旧看不到它）。
    const painted = items.map((it) => it.t);
    const PREC = ["words", "ocr", "pixels", "ocr-zoom"];
    const nPrec = painted.filter((t) => PREC.includes(String(t.snap || ""))).length;
    const nUn = all.filter((t) => String(t.snap || "") === "unlocated").length;
    // v1.29.0（P1）：状态行**口径拆分**。
    // 后端 `figures.classify_text_kind()` 给每条打了 `kind`：`prose` = 该翻，
    // 其余（term/symbol/code/math）= 保留原文（`mat 0`、`B63`、`y [m]`、`import numpy as np`）。
    // 旧实现只报"已译 N"，把"本来不该翻"和"该翻未翻"混成一个数——实测 PipeDRAM p3 fig0
    // 是 42 处 / 已译 11，用户读成"丢了 31 条"，逐条核对后那 31 条**没有一条该翻**。
    const _zh = (t) => /[\u4e00-\u9fff]/.test(String(t.target || ""));
    const nZh = painted.filter(_zh).length;
    const _noZh = painted.filter((t) => !_zh(t));
    // 只有**每一条**都带 `kind` 才敢拆（旧侧车没有这个字段时宁可只报"已译 N"，也不假装知道）
    const _kinded = _noZh.length > 0 && _noZh.every((t) => typeof t.kind === "string" && t.kind);
    const _missing = _kinded ? _noZh.filter((t) => t.kind === "prose") : [];
    const _kept = _kinded ? _noZh.filter((t) => t.kind !== "prose") : _noZh;
    // 机器可读口径（门禁用，不解析中文文案）：W12n / G1 直接读这个。
    // ⚠️ 必须**挂在卡片元素上**：一页两张图卡时，全局变量只会保留"最后渲染的那张"，
    // 而探针量的是"热区最多的那张"——两者不是同一张卡（实测 PipeDRAM p3：
    // state 写 55 处、status 却是另一张卡的 42，门禁会拿两把尺子量两张卡）。
    // v1.29.0（P5）：**已译却铺不出热区的段落要给出口**。
    // 实测 QIEO p4 有一条 `Compiled once per hardware target; all language bindings link
    // against the same shared library.`——`snap=unlocated`（坐标没定位出来），译文就躺在侧车里，
    // 界面上却完全看不到。这里把它们汇总成「另 N 段已译 · 查看」（只读、可复制）。
    const _paintedSet = new Set(painted);
    const _hidden = all.filter((t) => !_paintedSet.has(t)
      && /[\u4e00-\u9fff]/.test(String(t.target || "")));
    const _stat = { total: painted.length, withZh: nZh,
                    kept: _kinded ? _kept.length : null,
                    missing: _kinded ? _missing.length : null,
                    hiddenZh: _hidden.length,
                    kinded: !!_kinded };
    window.__figStatus = _stat;
    try { box.__figStatus = _stat; } catch (e) { /* ignore */ }
    // v1.29.0（P15）：`__figMatch` 也是**全局**的（多卡时只剩最后渲染那张）。G1 要按卡对账，
    // 所以也挂一份到卡片上；探针优先读卡片自己的（与 `__figStatus` 同一处理）。
    try { box.__figMatch = window.__figMatch || null; } catch (e) { /* ignore */ }
    const totalN = all.length;
    if (!items.length) {
      // v1.22.0（R21-①）：**"未识别"不许是死路**。分两种情形讲清原因，并且都给可用控件：
      //   ① 图区有文字但全是刻度/符号（后端同一口径算出 renderable=0）；
      //   ② 图区压根没识别出文字。
      // v1.30.0（P2b）：先给**单卡**（便宜、只动这张），整页作为次选。
      const zeroRebuild = `<a href="#" id="figzero1" style="text-decoration:underline">重建这张图</a>`
        + ` 或 <a href="#" id="figzero" style="text-decoration:underline">重建这一页</a>`;
      const _zeroHtml = totalN
        ? `<span class="muted">图区里没有可画成热区的文字</span>（共 ${totalN} 条，均为刻度/符号）· ${zeroRebuild}`
          + ` · <a href="#" id="figdiag" style="text-decoration:underline">复制诊断信息</a>`
        : `<span style="color:#a15c00">这一页没有识别出图内文字</span> · ${zeroRebuild}`
          + ` · <a href="#" id="figdiag" style="text-decoration:underline">复制诊断信息</a>`;
      state.innerHTML = _zeroHtml;
      // v1.26.0（S3）：记进 `_figErr`，让"未识别"这个结果**扛住重绘**（否则用户再回来就看不到原因）
      _figErrSet((b.fig && b.fig.idx) ?? 0, _zeroHtml);
      const z1 = box.querySelector("#figzero1");
      if (z1) z1.onclick = (ev) => { ev.preventDefault(); _figRebuildCard(box, btn, st, b, z1); };
      const z = box.querySelector("#figzero");
      if (z) z.onclick = (ev) => { ev.preventDefault(); st._force = true; btn.disabled = false; showFigText(btn); };
      layer.innerHTML = "";
      layer.hidden = true;
      window.__figMatch = { regs: regs.length, best: best ? best.region_id : null,
                            texts: totalN, kept: 0, empty: true };
      return;
    }
    // v1.29.0（P1）：四段式。`已译 / 保留原文 / 待补译` 三者互斥且相加 = 画得出热区的条数；
    // `待补译` 只在该翻没翻时出现（旧侧车无 `kind` 时退化成"已译 + 未译"两段，不虚构分类）。
    const baseLine = `图内文字 ${painted.length} 处 · 精确 ${nPrec} · 估算 ${Math.max(0, painted.length - nPrec)}`
      + (nUn ? ` · 未定位 ${nUn}` : "")
      + ` · 已译 ${nZh}`
      + (_kinded ? ` · 保留原文 ${_kept.length}` : (painted.length - nZh ? ` · 未译 ${painted.length - nZh}` : ""))
      + (_missing.length ? ` · 待补译 ${_missing.length}` : "")
      + " · 悬停看中文";
    state.textContent = baseLine;
    // v1.30.0（P3）：**图内浮层**（替换 v1.29.0 的卡片下方折叠列表）。
    // 旧实现把"另 N 段已译"放在 `.figbar` 之后，视觉上像一坨与图无关的附录
    // （用户原话"看起来跟图没关系，不能在图上显示吗？"）。现在徽标+浮层都落在 `.figimg` 内，
    // 但**只在图上标"还有 N 段译文在这儿"，不画任何框**——这些条目本来就没有坐标。
    try { _figHiddenUI(box, _hidden, state); } catch (e) { /* 浮层不许把图卡搞崩 */ }
    // v1.29.0（P4）：**有界重试**。旧实现只发一次，失败或"仍无中文"就永久放弃
    // （`_figZh` 一旦写入就跳过这段），用户必须"退出再进"——那时服务端早已把侧车写成
    // `translated`，于是"突然就有译文了"（用户报的正是这个）。现在：
    // ① 最多 3 次（600/1500/3000 ms 退避）；② 状态行显示 `译文补全中 i/3`；
    // ③ 每次都**清掉客户端 `p:tr` 缓存**再请求——服务端对 `recognized` 侧车本来就会同步翻译，
    //    不清缓存的话重试是空转（拿回同一个旧 promise）；④ 三次都失败给原因 + 手动入口。
    if (nZh === 0 && painted.length && (_missing.length > 0 || !_kinded)) {
      _ensureZh(btn, state, baseLine);
    }
  } catch (e) {
    clearInterval(st._figTimer);
    // v1.21.0：失败要给**原因**（HTTP 状态 + 服务端 error 原文），并且重试是"真的重来"：
    // 清掉本页缓存 + 带 force 让服务端丢掉 sidecar 重建。连续两次失败后只给诊断，不再给同一个按钮
    // （用户原话："我没办法接受重新加载继续失败"）。
    _figCache.delete(st.page);
    _figZh.delete(st.page);
    st._figFail = (st._figFail || 0) + 1;
    const why = String(e.message || e).slice(0, 120);
    const diag = `doc=${st.docId} page=${st.page} 用时${_fmt()}`;
    if (st._figFail >= 2) {
      _figErrSet((b.fig && b.fig.idx) ?? 0, `<span style="color:#c53030">图内文字两次失败：${esc(why)}</span>`
        + ` · <a href="#" id="figdiag" style="text-decoration:underline">复制诊断信息</a>`);
      state.innerHTML = `<span style="color:#c53030">图内文字两次失败：</span>`
        + `<span class="muted">${esc(why)}</span><br>`
        + `<span class="muted small">${esc(diag)}</span> · `
        + `<a href="#" id="figforce" style="text-decoration:underline">强制重建这一页</a>`;
    } else {
      _figErrSet((b.fig && b.fig.idx) ?? 0, `<span style="color:#c53030">图内文字失败：${esc(why)}</span>`
        + ` · <a href="#" id="figdiag" style="text-decoration:underline">复制诊断信息</a>`);
      state.innerHTML = `<span style="color:#c53030">图内文字失败：</span>`
        + `<span class="muted">${esc(why)}</span> · `
        + `<a href="#" id="figretry" style="text-decoration:underline">重试（会重新识别）</a>`
        + ` · <a href="#" id="figdiag" style="text-decoration:underline">复制诊断信息</a>`;
    }
    const rt = box.querySelector("#figretry") || box.querySelector("#figforce");
    if (rt) rt.onclick = (ev) => {
      ev.preventDefault();
      btn.disabled = false;
      st._force = true;
      showFigText(btn);
    };
  } finally {
    btn.disabled = false;
    if (st._figBusy) st._figBusy.delete(_k);     // v1.27.0（S3）：释放"页+卡"在途锁
  }
}

/** v1.16.1（R15）门禁探针：图卡图片与热区提示的**实测**状态。
 *  - `img`: 每张图卡的 src 是否带内容指纹 `v=`、是否真的加载出来（naturalWidth>0）、
 *           src 里的 v 是否等于 layout 里 fig.img_sha（防止"旧图配新题注"）
 *  - `fh` : 热区 span 是否还带原生 title（会导致"悬停跳出两个框"）
 */

/** v1.17.0（R16-①）：图内文字的**单一浮层**。
 *  在 `.figimg` 内放一个 `#fhtip`，鼠标进入某个热区时按热区位置摆放：
 *  - `width:max-content` + min/max 宽度 → 长译文按短句换行，不会 1 字一行；
 *  - 下方空间不够就翻到上方；左右超出图卡就夹边；
 *  - 只用一个 DOM 节点，悬停切换不打嗝，也不会被 `.figimg` 的裁剪切掉。
 */
function bindFigTip(box, layer) {
  const host = box.querySelector(".figimg");
  if (!host) return;
  let tip = host.querySelector(".fhtip");
  if (!tip) {
    tip = document.createElement("div");
    tip.className = "fhtip";
    tip.hidden = true;
    host.appendChild(tip);
  }
  const show = (el) => {
    const text = el.getAttribute("data-tgt") || "（未译）";
    tip.textContent = text;
    tip.hidden = false;
    const hb = host.getBoundingClientRect();
    const eb = el.getBoundingClientRect();
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    const pad = 6;
    let left = eb.left - hb.left + eb.width / 2 - tw / 2;
    left = Math.max(pad, Math.min(left, hb.width - tw - pad));
    let top = eb.bottom - hb.top + 4;
    if (top + th > hb.height - pad) {          // 下方放不下 → 上翻
      top = eb.top - hb.top - th - 4;
    }
    top = Math.max(pad, Math.min(top, Math.max(pad, hb.height - th - pad)));
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  };
  const hide = () => { tip.hidden = true; };
  if (!layer._tipBound) {
    layer._tipBound = true;
    layer.addEventListener("mouseover", (e) => {
      const el = e.target && e.target.closest && e.target.closest(".fh");
      if (el) show(el); else hide();
    });
    layer.addEventListener("mouseleave", hide);
    layer.addEventListener("scroll", hide, { passive: true });
  }
}

/** v1.16.1（R15-④）门禁探针：按钮条是否在卡片内、与译文区之间有多大的"断层"。
 *  根因：源文在 `.pair:hover` 时展开、离开 pair 立刻收起，卡片高度回缩 → 按钮上移点不到。
 *  这里量：acts 是否属于同一张卡、pair 底边到 acts 顶边的距离（应 ≤24px 且 ≥0）。
 */
window.__hoverProbe = () => {
  const cards = [...document.querySelectorAll("#r-rail .par")];
  if (!cards.length) return { error: "没有卡片" };
  let gap = null, inside = true, n = 0;
  for (const card of cards.slice(0, 6)) {
    const pair = card.querySelector(".pair");
    const acts = card.querySelector(".acts");
    if (!pair || !acts) continue;
    n += 1;
    if (!card.contains(acts)) inside = false;
    const pb = pair.getBoundingClientRect();
    const ab = acts.getBoundingClientRect();
    const g = Math.round(ab.top - pb.bottom);
    gap = (gap === null) ? g : Math.min(gap, g);
  }
  return { cards: n, acts_inside: inside, gap_px: gap };
};

window.__figProbe = async () => {
  await new Promise((r) => setTimeout(r, 1200));      // 给 lazy 图片一点时间
  // 热区没展开时主动点一次（`&figtext=1` 的自动点击与探针有时序竞争，门禁要稳定）
  // v1.25.0：**逐张卡试**，直到真的铺出热区。
  // 为什么不能只点第一张：换代后卡片顺序里可能先出现"题注救回/无题注"这类新卡
  // （它们按设计没有图内文字），只点第一张会让探针读到 0 处热区（ui 门 W12f 实测如此）。
  try {
    if (!document.querySelector("#r-rail .fighot .fh")) {
      const NEW_KINDS = ["free_region", "cap_score", "replace_score"];
      const boxes = [...document.querySelectorAll('#r-rail .figbox')]
        .filter((b) => !NEW_KINDS.includes(b.dataset.figKind || ""));
      for (const box of boxes) {
        if (document.querySelector("#r-rail .fighot .fh")) break;
        const btn = box.querySelector('[data-act="figtext"]');
        if (!btn || btn.disabled) continue;
        btn.click();
        for (let i = 0; i < 12 && !box.querySelector(".fighot .fh"); i++) {
          await new Promise((r) => setTimeout(r, 250));
        }
      }
    }
  } catch (e) { /* 忽略 */ }
  const out = { imgs: [], fh: null };
  const blocks = (st.layout && st.layout.blocks) || [];
  const byId = new Map(blocks.map((b) => [b.block_id, b]));
  for (const card of document.querySelectorAll("#r-rail .par")) {
    const img = card.querySelector(".figimg img");
    if (!img) continue;
    const bid = card.dataset.blockId || "";
    const fig = ((byId.get(bid) || {}).fig) || {};
    const src = img.getAttribute("src") || "";
    const mv = /[?&]v=([^&]+)/.exec(src);
    out.imgs.push({ block: bid, hasV: !!mv, v: mv ? decodeURIComponent(mv[1]) : "",
                    expect: String(fig.img_sha || ""), w: img.naturalWidth || 0,
                    h: img.naturalHeight || 0, complete: !!img.complete });
  }
  const layer = document.querySelector("#r-rail .fighot:not([hidden]) .fh");
  if (layer) {
    const cs = getComputedStyle(layer, "::after");
    out.fh = { spans: document.querySelectorAll("#r-rail .fighot .fh").length,
               withTitle: document.querySelectorAll("#r-rail .fighot .fh[title]").length,
               afterContent: String(cs.content || "").slice(0, 40),
               dataTgt: layer.getAttribute("data-tgt") || "" };
  }
  return out;
};

function paragraphBody(b, merged, _mode) {
  const role = b.role || "body";
  // 第四十五轮（⑥/A-4）：`figure_text`（图内文字）与 `formula`（公式）都不是正文句子，
  // 不做译文渲染，只用等宽/弱化样式原样展示，并明确标注"不译"——
  // 这样用户不会再看到"图内标签被当正文翻译"或"公式被当成没有编号的图卡"。
  // v1.52.0（视觉/逻辑深挖）：`unit=figure + fig` 的图卡必须渲染图卡 +「图内文字」按钮，
  // 即使版面把该块 role 判成 figure_text（DeepSeek-V3 p1 的基准图即如此）——
  // 旧实现先命中 figure_text 分支直接返回纯文本，整张图卡/热区入口消失，侧车译了也用不上。
  if ((role === "figure_text" || role === "formula") && !(b.unit === "figure" && b.fig)) {
    // 返回**HTML 字符串**（与本函数其余分支一致：`<pre class="raw-code">…`）
    const label = role === "formula" ? "公式（不译）" : "图内文字（不译）";
    const raw = String(b.raw || b.text || "").trim();
    return `<div class="notr" data-role="${esc(role)}"><span class="muted small">${label}</span>`
      + `<pre class="raw-code">${esc(raw)}</pre></div>`;
  }
  // 表格/代码清单：不是句子，翻译出来是假文本 → 原样等宽展示（版面层已判定角色）
  if (role === "table") {
    const tbl = b.tbl || null;
    // v1.11.0（跨论文复核 m3）：无框表常被 pdfplumber 切成"伪表头"（如 KVcache R1 R443 乱序碎片），
    // 这种表画成 <table> 会误导读者。守门：表头噪声率高 或 匹配置信度低 ⇒ 退回原文块。
    if (tbl && !isTrustworthyTable(tbl)) tbl.noTable = true;
    // 只有页码/空壳的"表"不要出卡（视觉专员实测过一张只显示 "4" 的卡）
    const bodyText = String(b.raw || b.text || "").trim();
    if (tbl && !tbl.noTable && (tbl.rows || []).length >= 2
        && bodyText.replace(/\s/g, "").length >= 8) {
      return renderTableCard(b, tbl);
    }
    const raw = String(b.raw || b.text || "").replace(/\(cid:\d+\)/g, "");
    return `<pre class="raw-table">${esc(raw)}</pre>`;
  }
  if (role === "code") {
    // 代码清单保留原始换行（b.raw 来自版面行），否则整段被压成一行
    const raw = String(b.raw || b.text || "").replace(/\(cid:\d+\)/g, "");
    return `<pre class="raw-code">${esc(raw)}</pre>`;
  }
  const pair = paraPair(b, merged);
  if (b.unit === "figure" && b.fig) return figBox(b) + pair;
  return pair;
}



/** P1（v1.12.0）：位置刻度**唯一且单调**——旧实现 Math.round(y0*100) 会让 0.675 与 0.681 都显示 68%，
 *  用户看到"两段同一位置"就以为映射错乱。现在千分位显示，同 y（同千分位）按出现顺序 +0.3% 递补。
 *  **只用于展示**；跳转映射一律走 block_id（见 focusBlock）。 */
const _posSeen = new Map();
function posLabel(b) {
  const y0 = Number((b.rect || {}).y0 || 0);
  const key = y0.toFixed(3);
  const n = _posSeen.get(key) || 0;
  _posSeen.set(key, n + 1);
  const val = Math.min(99.9, y0 * 100 + n * 0.3);
  return `${val.toFixed(1)}%`;
}

function parHtml(b, i, merged, mode, shown) {
  const tr = merged || {};
  const role = b.role || "body";
  const tag = tr.skip_reason === "meta" ? `<span class="tag">机构/作者行·保留原文</span>`
    : tr.skip_reason === "garbled" ? `<span class="tag">文字层损坏</span>`
    : tr.skip_reason === "formula" ? `<span class="tag">公式/符号</span>`
    : tr.skip_reason === "code" ? `<span class="tag">代码清单·不译</span>`
    : tr.skip_reason === "table" ? `<span class="tag">表格·不译</span>`
    : tr.error ? `<span class="tag" style="color:#c53030">失败</span>`
    : tr.override ? `<span class="tag">已人工修订</span>`
    : tr.source_kind === "block_fallback" ? `<span class="tag">块级兜底</span>` : "";
  const cls = ["par"];
  if (role !== "body") cls.push(role);
  if (b.unit === "figure") cls.push("figure");      // 图单元（v1.10.0，④）
  if (b.junk) cls.push("junk");
  if (b.cont_in) cls.push("cont-in");
  const cont = b.cont_in
    ? `<span class="tag tag-cont" title="本段与上一页末段是同一段（跨页续接）">续上页</span>` : "";
  const figBadge = (b.unit === "figure")
    ? `<span class="tag tag-fig" title="该题注已与页面中的图区绑定：点卡片可在原文里定位">图</span>` : "";
  const figAttr = (b.unit === "figure") ? ` data-fig="1"` : "";
  return `<div class="${cls.join(" ")}"${figAttr}
      data-block="${i}" data-block-id="${esc(b.block_id || "b" + i)}">
    <div class="par-head"><span class="idx">${(typeof shown === "number" ? shown : i) + 1}</span>${figBadge}${cont}${tag}</div>
    <span class="posmark" title="在原文中的纵向位置（仅参考，不参与跳转映射）">${posLabel(b)}</span>
    ${paragraphBody(b, merged, mode)}
    <div class="acts">
      <button class="small ghost" data-act="retrans">重译</button>
      <button class="small ghost" data-act="note">笔记</button>
      <button class="small ghost" data-act="ask">提问</button>
      <button class="small ghost" data-act="copy">复制</button>
    </div>
  </div>`;
}


/** 表头译文（v1.10.0，W12b / A 档）：把中文列名注入到英文表头下面。
 *  只发一次请求/块，结果缓存到 `st.tblZh`（同页重绘不重复调用；后端还有 prompt 级缓存）。 */

/** 把中文列名注入到当前 DOM 的表头下（等 fetch 期间译文栏可能已重绘，必须按 live DOM 查） */
function injectHeaderZh(blockId, zh) {
  if (!Array.isArray(zh) || !zh.length) return;
  const live = document.querySelectorAll(`#r-rail table.tbl-card[data-block="${blockId}"] thead th`);
  [...live].forEach((th, i) => {
    if (!zh[i] || th.querySelector(".th-zh")) return;
    const sp = document.createElement("span");
    sp.className = "th-zh";
    sp.textContent = zh[i];
    th.appendChild(sp);
  });
}

export async function hydrateTableHeaders(railEl) {
  const tables = [...railEl.querySelectorAll("table.tbl-card")];
  if (!tables.length || !st.docId) return;
  // v1.53.0：无 Key 时不打表头翻译（旧实现每张表发一次 POST → 24×409），缓存表头照常显示。
  if (window.__llmTaskReady && window.__llmTaskReady.translate === false) return;
  // P1-3a（A2）：translateStrings 是 in-flight 请求，await 回来文档可能已切换 —— 换文档守卫。
  const _docAt = st.docGen;
  st.tblZh = st.tblZh || {};
  for (const tb of tables) {
    const blockId = tb.dataset.block || "";
    if (!blockId) continue;
    // P1-3a（A3）：键必须带 page —— block_id 是页内序号（每页从 b0 起），同文档翻页后重号。
    // 原本以裸 blockId 为键会让本页表头译文串到上一页/下一页同名块（B35 只清了跨文档，没清跨页）。
    const key = `${st.page}:${blockId}`;
    if (st.tblZh[key]) {                        // 已译过：直接按缓存注入（重绘后不会丢）
      injectHeaderZh(blockId, st.tblZh[key]);
      continue;
    }
    const ths = [...tb.querySelectorAll("thead th")];
    if (ths.length < 2) continue;                 // 退化表（单列）没有列名可译
    const header = ths.map((th) => {
      const zh = th.querySelector(".th-zh");
      return (zh ? th.textContent.replace(zh.textContent, "") : th.textContent).trim();
    });
    if (header.filter(Boolean).length < 2) continue;
    try {
      const d = await api.translateStrings(st.docId, header);
      if (_docAt !== st.docGen) return;           // P1-3a（A2）：文档已切换 → 丢弃，勿写进新文档 tblZh
      const zh = (d && d.zh) || [];
      st.tblZh[key] = zh;
      injectHeaderZh(blockId, zh);
    } catch (e) { /* 翻译失败不影响表格阅读 */ }
  }
}

export function renderRail(railEl, pageBox, mode = "sentence") {
  const layout = st.layout;
  const tr = pageTranslation();
  const pageH = pageBox ? pageBox.getBoundingClientRect().height : 900;
  railEl.innerHTML = "";
  _posSeen.clear();           // 每次重绘重置递补计数
  // 每次重绘后回到顶部：否则沿用上一页的 scrollTop，新页面首卡会被截在视口外
  railEl.scrollTop = 0;
  const inner = document.createElement("div");
  inner.className = "rail-inner";
  railEl.appendChild(inner);

  if (!layout || !layout.blocks || !layout.blocks.length) {
    railEl.innerHTML = `<div class="empty-rail">该页没有可抽取的文本层（可能是扫描页）。<br>
      可以切到「覆盖 / 通读」，或直接看原始 PDF。</div>`;
    return [];
  }
  const all = visibleBlocks(layout);
  // junk 卡在 CSS 里 display:none，若按原下标编号会出现 1/2/3/5 这种跳号（视觉验收 R6）
  // v1.13.0（视觉验收修复）：`role=junk` 的块（图内标签/水印残片）**不参与渲染**。
  // 它们本来就被 CSS `.par.junk{display:none}` 藏掉，却仍然占用卡片编号，
  // 于是页面出现"编号跳到 6 就没了 / 中间一张空白卡"（视觉专员实测 p4）。
  const blocks = all.filter((b) => !b.junk && String(b.role || "") !== "junk");
  if (!blocks.length) {
    railEl.innerHTML = `<div class="empty-rail">本栏没有正文块（可能是整栏图）。<br>
      试试另一栏，或把版面切成「自动 / 单栏」。</div>`;
    return [];
  }
  const trBlocks = (tr && tr.blocks) || [];
  const pick = makePicker(trBlocks);
  const frag = document.createDocumentFragment();
  const meta = [];
  let shown = 0;                       // 可见卡片序号（T4：按渲染顺序编号）
  for (let i = 0; i < blocks.length; i++) {
    const b = blocks[i];
    const merged = pick(blocks, i, b);
    const holder = document.createElement("div");
    holder.innerHTML = parHtml(b, i, merged, mode, shown);
    const card = holder.firstElementChild;
    if (!merged && st.autoTranslate) {
      const first = card.querySelector(".tgt");
      if (first) first.innerHTML = `<div class="skel" style="width:88%"></div><div class="skel" style="width:52%"></div>`;
    }
    frag.appendChild(card);
    shown += 1;
    meta.push({ card, y0: (b.rect || {}).y0 || 0 });
  }
  inner.appendChild(frag);

  // v1.9.0：改为**流式排布**（不再绝对定位）。理由：绝对定位让卡间距随源页 y0 跳变
  // （一处 20px、一处 200px，视觉子代理实测判 FAIL），首卡还会贴顶被裁。
  // 现在统一 14px 间距、按阅读顺序排列，位置线索只保留左上角 "位置刻度" 百分比。
  for (const { card, y0 } of meta) {
    card.classList.remove("pushed");
    const mark = card.querySelector(".posmark");
    if (mark) mark.title = `在原文中的纵向位置约 ${Math.round(y0 * 100)}%`;
  }
  hydrateTableHeaders(railEl);
  // v1.26.0（S3）：重绘后把"最后一条图内文字错误"回显到对应卡片（扛住重绘）
  try {
    railEl.querySelectorAll(".figbox").forEach((box) => {
      const idx = String(box.dataset.figIdx ?? "");
      if (!idx || !_figErr.has(_figErrKey(idx))) return;
      const stEl = box.querySelector(".figstate");
      if (stEl) stEl.innerHTML = _figErr.get(_figErrKey(idx));
    });
  } catch (e) { /* 忽略 */ }
  bindFigText(railEl);          // v1.12.0（F3）：图卡「图内文字」按钮（重绘后必须重绑）
  // v1.19.0（R18-②）：有图卡就空闲预取图内文字 sidecar（点按钮时多为 cache hit，避免"点了没反应"）
  try { if (railEl.querySelector('.figbox')) prefetchFigText(); } catch (e) { /* ignore */ }
  return meta.map((m) => m.card);
}

/** 通读：把已翻译页面排成连续文章（按 页 → 栏 → 段 顺序，段内句子合并成一段） */
/** 门禁用钩子（W12f，v1.12.0）：点第一张图卡的「图内文字」，等热区铺出来并回报。
 *  VLM 首次分析是秒级到几十秒（之后读 sidecar 缓存），所以这里给足 45s 并**如实回报超时**。 */
window.__figTextProbe = async (timeoutMs = 8000) => {
  // 第四十四轮 A5d **回滚记录**：曾在这里加"等卡片出现（最多 20 s）"，结果探针快照被
  // 推迟到 `--virtual-time-budget` 之外 ⇒ **V12 七页连红**（"该页没有可见块"）。
  // 探针的虚拟时间预算是整页时钟，任何"等待"都会吃掉别的检查的预算，所以这里不等待。
  // v1.25.0：**按卡找热区**。换代后卡片列表里可能先出现"题注救回/无题注"卡
  // （按设计没有图内文字），只点第一张会量到 0 处（ui 门 W12f 实测）。
  // 这里逐张"非新类"卡点开，量到热区就停；全都没有才返回 0 与最后一次的状态。
  const NEW_KINDS = ["free_region", "cap_score", "replace_score"];
  const boxes = [...document.querySelectorAll('#r-rail .figbox')]
    .filter((b) => !NEW_KINDS.includes(b.dataset.figKind || ""));
  const cands = (boxes.length ? boxes : [...document.querySelectorAll('#r-rail .figbox')])
    .map((b) => b.querySelector('[data-act="figtext"]'))
    .filter((b) => b && !b.disabled);
  if (!cands.length) return { error: "没有图卡按钮" };
  const per = Math.max(1200, Math.floor(timeoutMs / Math.max(1, cands.length)));
  const t0 = Date.now();          // 函数级起始时间（返回体里要用；v1.25.0 首版把它写进了循环内 → W12f "t0 is not defined"）
  let btn = cands[0], box = btn.closest(".figbox"), hs = [], lastState = "";
  const diag = { hasHandler: typeof btn.onclick === "function", act: btn.dataset.act,
                 inCard: !!btn.closest(".par"), bid: (btn.closest(".par") || {}).dataset
                   ? btn.closest(".par").dataset.blockId : null, tried: 0 };
  // v1.27.0：**遍历所有卡，取热区最多的那张**。旧实现"第一张有热区就停"——
  // 实测 QIEO p6 的 DOM 顺序是"题注救回卡(r100，4 个标签)"在前、"图表卡(r0，18 个标签)"在后，
  // 于是 W12f 只量到 4 处并判红（该图其实有 18 处）。这里记录每张卡的数量、取最大。
  let bestHs = [], bestBox = null, bestState = "";
  for (const c of cands) {
    diag.tried = (diag.tried || 0) + 1;
    btn = c; box = c.closest(".figbox");
    try { c.click(); } catch (e) { diag.clickError = String((e && e.message) || e); }
    const tStart = Date.now();
    hs = [];
    while (Date.now() - tStart < per) {
      await new Promise((r) => setTimeout(r, 250));
      hs = [...(box ? box.querySelectorAll(".fighot .fh") : [])];
      if (hs.length) break;
      const stt = box && box.querySelector(".figstate");
      lastState = stt ? String(stt.textContent || "") : "";
    }
    if (hs.length > bestHs.length) {
      bestHs = hs; bestBox = box; bestState = lastState;
    }
  }
  if (bestHs.length) { hs = bestHs; box = bestBox; lastState = bestState; }
  if (!hs.length && lastState) return { hot: 0, waited: 0, state: lastState, tried: diag.tried };
  // v1.28.0（第六十五轮）：**"有字母"要按"有单词"判**，不能只看有没有一个 ASCII 字母。
  // 实测 QIEO p6：18 个热区里有 11 个是 `5389.8s` / `206.9s` 这类**数值+单位**，
  // 它们原样保留才是对的（数字不翻译），可旧判据把它们算进分母 ⇒ 中文覆盖率被压到 7/18=39%
  // ⇒ W12f 假红。改成"源里至少有一个 ≥2 个字母的英文词"，与"该不该有中文"的语义对齐。
  const lettered = hs.filter((h) => /[A-Za-z]{2,}/.test(h.dataset.src || ""));
  // v1.30.0（P3）：图内浮层量测——**开一次、量完立刻关回去**。
  // 为什么必须关回去：这块浮层盖在图上，留着会把 V42 的热区命中测试挡成"被覆盖"（假红）。
  const _panel = (() => {
    try {
      const bd = box && box.querySelector(".figzbadge");
      const pn = box && box.querySelector(".figzpanel");
      const host = box && box.querySelector(".figimg");
      if (!bd || !pn || !host) return null;
      const br = bd.getBoundingClientRect();
      const wasHidden = pn.hidden;
      if (wasHidden) bd.click();
      const r = pn.getBoundingClientRect(), h = host.getBoundingClientRect();
      const out = { open: !pn.hidden,
                    w: Math.round(r.width), h: Math.round(r.height),
                    inFig: r.left >= h.left - 1 && r.right <= h.right + 1
                      && r.top >= h.top - 1 && r.bottom <= h.bottom + 1,
                    badge: { w: Math.round(br.width), h: Math.round(br.height) },
                    img: { w: Math.round(h.width), h: Math.round(h.height) } };
      if (wasHidden) bd.click();          // 还原：不给后续量测留遮挡
      return out;
    } catch (e) { return { error: String((e && e.message) || e).slice(0, 80) }; }
  })();
  // 注：本探针**不再**用"宽度"判"该不该翻译"——后端已把"框内有巨大词间洞"的合并框标成
  // `merged`（前端据此跳过），而合法的长标签（子图标题一句话就有 0.21 页宽）会正常计入。
  return {
    ...diag, match: (box && box.__figMatch) || window.__figMatch || null,
    hot: hs.length,
    lettered: lettered.length,
    withZh: lettered.filter((h) => /[\u4e00-\u9fff]/.test(h.dataset.tgt || "")).length,
    // v1.29.0（P4）：**只数 `prose`**。`withZh/lettered` 把术语/符号算进分母（`mat 0`、`SIMDRAM`），
    // 覆盖率天然偏低（QIEO p6 是 7/10），用它当门禁就是拿错尺子。`kind` 由 sidecar 带下来。
    proseN: lettered.filter((h) => h.dataset.kind === "prose").length,
    proseZh: lettered.filter((h) => h.dataset.kind === "prose"
      && /[\u4e00-\u9fff]/.test(h.dataset.tgt || "")).length,
    visible: hs.filter((h) => h.getBoundingClientRect().width > 2).length,
    waited: Date.now() - t0,
    state: stringOf(box && box.querySelector(".figstate")),
    // v1.29.0（P1）：口径拆分的机器可读副本（{total, withZh, kept, missing, kinded}）。
    // 门禁据此判"该翻未翻 = 0"，不再从中文文案里抠数字。
    status: (box && box.__figStatus) || window.__figStatus || null,
    // v1.29.0（P5）：折叠列表的**实际 DOM 条数**——门禁据此断言"说了几句就真列了几条"。
    // v1.29.0（P11）：本页有多少张图卡带"自动提取的题注"，以及第一张的文本
    capAuto: document.querySelectorAll('#r-rail .figbox[data-cap-auto="1"]').length,
    capAutoText: (() => {
      const el = document.querySelector('#r-rail .figbox[data-cap-auto="1"] .figcap-auto');
      return el ? String(el.textContent || "").trim().slice(0, 120) : "";
    })(),
    // v1.30.0（P3）：入口从"卡片下方折叠列表"换成**图内浮层**（`.figzpanel`）。
    // 门禁口径：报了几个就要真列几条（`moreItems`）；`moreOpen` 现在是"**能**打开"（探针开完即关），
    // `moreInFig` 断言浮层落在图片区域内；`badgeRect` 是图上入口的尺寸（隐形时也量得到）。
    moreItems: (box ? box.querySelectorAll(".figzpanel li").length : 0),
    moreOpen: !!(_panel && _panel.open),
    moreInFig: _panel ? _panel.inFig : null,
    panel: _panel,
    badgeText: (box && box.querySelector(".figzbadge")) ? String(box.querySelector(".figzbadge").textContent || "") : "",
    badgeRect: _panel ? _panel.badge : null,
    moreRect: _panel ? { w: _panel.w, h: _panel.h } : null,
    imgLoaded: !!(box && box.querySelector("img") && box.querySelector("img").naturalWidth > 0),
  };
  function stringOf(el) { return el ? String(el.textContent || "").slice(0, 80) : ""; }
};

/** V42（v1.19.0，R18-①）门禁探针：热区**分层与覆盖**实测。
 *  判据（用户原话"大框不能盖住小框"）：
 *   · 每个**小热区**的几何中心必须命中它自己；若命中另一个 `.fh`，则必须是**更小**的那个
 *     （即"小在上"是允许的，"大压小"才是缺陷）；
 *   · 单框宽度换算到**页宽**后 ≤ 0.15（竖排/多行除外）；
 *   · 容器框（`fh-container`）不接收指针，允许被穿透。
 */
window.__figLayersProbe = async (budgetMs = 24000) => {
  // v1.25.0：跳过**没有图内文字**的新类卡（free_region / cap_score / replace_score）——
  // 它们按设计不进图内文字侧车，点它只会把整段量测拖到超时（V42/V10 假红的真因）。
  const boxes = [...document.querySelectorAll('#r-rail .figbox')]
    .filter((b) => !["free_region", "cap_score", "replace_score"].includes(b.dataset.figKind || ""));
  if (!boxes.length) return { error: "没有图卡" };
  // ① 逐个点开「图内文字」（已展开的跳过）
  for (const box of boxes) {
    if (box.querySelector('.fighot .fh')) continue;
    const btn = box.querySelector('[data-act="figtext"]');
    if (!btn) continue;
    try { btn.click(); } catch (e) { /* ignore */ }
  }
  const t0 = Date.now();
  while (Date.now() - t0 < budgetMs) {
    await new Promise((r) => setTimeout(r, 300));
    const got = boxes.filter((b) => b.querySelectorAll('.fighot .fh').length).length;
    if (got === boxes.length) break;
  }
  // v1.26.0：**等热区数量稳定再量**。卡片在"强制重析 / 译文回来"时会整批重绘，
  // 中途量测会读到瞬时态（整句框还没按图卡矩形裁剪 → 看起来一个框铺满整幅图），
  // V42 因此在 13:03 那次跑里假红「最大热区宽 0.3959 页宽」，同一页 6 分钟后复量是 0.1239。
  // 连读 3 次数量不变才认为稳定（最多 14 s），不稳定就在下面按当时状态量。
  let _stable = 0, _sig = "";
  for (let i = 0; i < 40 && _stable < 3; i++) {
    await new Promise((r) => setTimeout(r, 350));
    const sig = boxes.map((b) => b.querySelectorAll('.fighot .fh').length).join(",");
    _stable = sig === _sig ? _stable + 1 : 0;
    _sig = sig;
  }
  // ② 逐图量测（量之前滚进视口，elementFromPoint 才不会返回 null）
  const out = [];
  for (const box of boxes) {
    const host = box.querySelector('.figimg');
    const hs = [...box.querySelectorAll('.fighot .fh')];
    // v1.29.0（P3）：**分级量测**。`data-wide="1"` 的热区（宽 >0.28 页）单列统计：
    // 它们允许存在，但必须"单行"（高 ≤4.5% 页高），且不受 0.15 页宽那条普通阈值约束。
    const row = { spans: hs.length, tested: 0, container: 0, coveredByLarger: 0,
                  maxRelW: 0, maxPageW: 0, maxRelH: 0, maxPageH: 0, wideSpans: 0,
                  maxWideRelW: 0, maxWideRelH: 0, maxWidePageW: 0, maxWidePageH: 0,
                  figPageW: null, figPageH: null, examples: [] };
    const card = box.closest('.par');
    const bid = card ? card.dataset.blockId : '';
    const blk = (typeof visibleBlocks === 'function' ? visibleBlocks() : [])
      .find((x) => x.block_id === bid);
    if (blk && blk.fig) {
      row.figPageW = Number((blk.fig.x1 - blk.fig.x0).toFixed(4));
      row.figPageH = Number((blk.fig.y1 - blk.fig.y0).toFixed(4));
    }
    if (!hs.length || !host) { out.push(row); continue; }
    try { box.scrollIntoView({ block: 'center' }); } catch (e) { /* ignore */ }
    await new Promise((r) => setTimeout(r, 260));
    const hr = host.getBoundingClientRect();
    const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
    for (const h of hs) {
      const rr = h.getBoundingClientRect();
      if (rr.width < 6 || rr.height < 3) continue;
      const relW = rr.width / Math.max(1, hr.width);
      const relH = rr.height / Math.max(1, hr.height);
      if (h.dataset.wide === "1") {
        row.wideSpans++;
        row.maxWideRelW = Math.max(row.maxWideRelW, relW);
        row.maxWideRelH = Math.max(row.maxWideRelH, relH);
      } else {
        row.maxRelW = Math.max(row.maxRelW, relW);
      }
      // v1.29.0（P3）：**所有**热区都记高度。单行是"标签"与"整块"的分水岭，
      // 比宽度更能说明问题：0.1462 页宽的三行块能骗过旧的 0.15 宽阈值，而 0.2754 页宽的
      // 单行标签（`Thin Wrapper Layer (Data-Type Translation)`）却被判红。
      row.maxRelH = Math.max(row.maxRelH, relH);
      if (h.classList.contains('fh-container')) { row.container++; continue; }
      row.tested++;
      const cx = rr.left + rr.width / 2, cy = rr.top + rr.height / 2;
      if (cx < 1 || cy < 1 || cx > innerWidth - 2 || cy > innerHeight - 2) continue;
      const hit = document.elementFromPoint(cx, cy);
      const self = hit === h || (hit && h.contains(hit));
      if (self) continue;
      const other = hit && hit.closest ? hit.closest('.fh') : null;
      // 命中的是**更大的**热区 ⇒ 被盖住（缺陷）；命中更小的 ⇒ 小在上（正确）
      if (other && area(other) > area(h) * 1.2) {
        row.coveredByLarger++;
        if (row.examples.length < 5) row.examples.push({
          src: String(h.dataset.src || '').slice(0, 18),
          w: Math.round(rr.width),
          by: String(other.dataset.src || '').slice(0, 18),
          byW: Math.round(other.getBoundingClientRect().width),
        });
      }
    }
    // v1.29.0（P3）：**给视觉复核提供像素坐标**。probe 的截图只拍首屏（滚动不生效），
    // 所以坐标直接用**视口坐标**（`getBoundingClientRect` 原值），不做 scroll 补偿——
    // 截图像素 = 视口像素这条契约必须写死，否则注释框会整体错位。
    row.imgRect = { x: Math.round(hr.left), y: Math.round(hr.top),
                    w: Math.round(hr.width), h: Math.round(hr.height) };
    row.spanRects = hs.slice(0, 80).map((h) => {
      const r2 = h.getBoundingClientRect();
      return { x: Math.round(r2.left), y: Math.round(r2.top),
               w: Math.round(r2.width), h: Math.round(r2.height),
               wide: h.dataset.wide === "1",
               src: String(h.dataset.src || "").slice(0, 40) };
    });
    if (row.figPageW) row.maxPageW = Number((row.maxRelW * row.figPageW).toFixed(4));
    if (row.figPageW) row.maxWidePageW = Number((row.maxWideRelW * row.figPageW).toFixed(4));
    if (row.figPageH) row.maxWidePageH = Number((row.maxWideRelH * row.figPageH).toFixed(4));
    if (row.figPageH) row.maxPageH = Number((row.maxRelH * row.figPageH).toFixed(4));
    out.push(row);
  }
  return { figs: out, totals: {
    spans: out.reduce((n, r) => n + r.spans, 0),
    containers: out.reduce((n, r) => n + r.container, 0),
    coveredByLarger: out.reduce((n, r) => n + r.coveredByLarger, 0),
    maxPageW: out.reduce((m, r) => Math.max(m, r.maxPageW || 0), 0),
    maxPageH: out.reduce((m, r) => Math.max(m, r.maxPageH || 0), 0),
    wideSpans: out.reduce((n, r) => n + (r.wideSpans || 0), 0),
    maxWidePageW: out.reduce((m, r) => Math.max(m, r.maxWidePageW || 0), 0),
    maxWidePageH: out.reduce((m, r) => Math.max(m, r.maxWidePageH || 0), 0),
  } };
};

/** 图卡按钮绑定：卡片会整批重绘，绑定必须在每次 renderRail 之后跑一遍 */
export function bindFigText(railEl) {
  // v1.25.0：改成**事件委托**。旧实现每张卡 `btn.onclick = ...`，而卡片会整批重绘
  // （翻译回来、热区展开、页面切换都会重绘）——重绘后按钮还在、handler 没了，
  // 用户看到"点了没反应、状态还是原样"（门禁 V43/V49 冷页实测 40 s 无热区）。
  // 委托挂在 rail 容器上，只绑一次，重绘后依然生效。
  // v1.26.0：失败态的「重试 / 强制重建这一页 / 重建这一页」也是**同一类问题**——
  // 它们的 onclick 只在 `showFigText` 的 catch 里绑一次，卡片一重绘（翻译回来就会重绘）
  // 链接还在、handler 没了 → 用户点了完全没反应（原话："重建只做了一次，然后那个按键就完全不起作用了"）。
  // 这里一并走**document 捕获阶段委托**，重绘后依然有效。
  if (!document.__figRetryDelegated) {
    document.__figRetryDelegated = true;
    document.addEventListener("click", (ev) => {
      const link = ev.target && ev.target.closest
        ? ev.target.closest("#figretry, #figforce, #figrebuild, #figzero, #figdiag") : null;
      if (!link) return;
      ev.preventDefault();
      ev.stopPropagation();
      const box = link.closest(".figbox");
      // v1.26.0（S3）：「复制诊断信息」走这里——与"重试"分支同一套委托，
      // 因此卡片重绘后依然可点（旧实现只有 stale 分支自己绑，重绘即失效）。
      if (link.id === "figdiag") {
        const stEl = box && box.querySelector(".figstate");
        const bid = box && box.dataset && box.dataset.figbox;
        const info = `doc=${st.docId} page=${st.page} block=${bid || ""} `
          + `state=${String((stEl || {}).textContent || "").slice(0, 160)} `
          + `figs=${document.querySelectorAll("#r-rail .figbox").length} `
          + `build=${window.__zjnoteBuild || ""} url=${location.href}`;
        copyText(info).then((ok) => {
          toast(ok ? "诊断信息已复制" : "复制失败，信息已贴到状态栏", !!ok);
          if (!ok && stEl) stEl.textContent = info;
        });
        return;
      }
      const btn = box && box.querySelector('[data-act="figtext"]');
      if (!btn) return;
      try { st._force = true; } catch (e) { /* 忽略 */ }
      btn.disabled = false;
      Promise.resolve().then(() => showFigText(btn)).catch((err) => {
        const stEl = box.querySelector(".figstate");
        if (stEl) stEl.textContent = "重试失败：" + String((err && err.message) || err).slice(0, 80);
      });
    }, true);
  }
  if (document.__figTextDelegated) return;
  document.__figTextDelegated = true;
  // **capture 阶段**接管：既保证「图内文字」按钮一定拿到点击（卡片重绘也不会丢），
  // 又能像旧实现那样 `stopPropagation()`，不让这次点击冒泡到"点外部关浮层"之类的处理器
  // （否则二次点击会把刚铺好的热区立刻关掉，门禁 V43「二次点击热区消失」实测如此）。
  document.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest
      ? ev.target.closest('[data-act="figtext"]') : null;
    if (!btn) return;
    ev.preventDefault();
    ev.stopPropagation();
    const box = btn.closest(".figbox");
    const stEl = box && box.querySelector(".figstate");
    // 不能让异常静默（async 函数抛错会变成 unhandled rejection）
    Promise.resolve()
      .then(() => showFigText(btn))
      .catch((err) => {
        if (stEl) {
          stEl.textContent = "图内文字失败：" + String((err && err.message) || err).slice(0, 80);
        }
        console.error("[figtext]", err);
      });
  }, true);
}

export function renderFlow(flowEl, pages) {
  const rows = [];
  for (const p of pages) {
    const tr = st.trans.get(p);
    rows.push(`<div class="fpage">第 ${p} 页</div>`);
    if (!tr) {
      rows.push(`<p class="muted">（本页尚未翻译）</p>`);
      continue;
    }
    const layoutPage = (st.layout && st.layout.page === p) ? st.layout : null;
    const byId = new Map((tr.blocks || []).map((b) => [b.block_id, b]));
    const blocks = layoutPage ? layoutPage.blocks : (tr.blocks || []);
    let lastCol = null;
    for (const b of blocks) {
      if (b.junk) continue;
      const t = byId.get(b.block_id);
      if (!t) continue;
      if (layoutPage && b.col !== lastCol && b.col !== -1) {
        rows.push(`<div class="fcol">${b.col === 0 ? "左栏" : "右栏"}</div>`);
        lastCol = b.col;
      }
      // 通读 = **只看译文**：表格/代码不铺原文（视觉专员实测 F5：通读里塞满英文残句，
      // "只看译文"的承诺被破坏）。这里只留一行说明，细节交回对照视图。
      if (b.role === "table" || b.role === "code") {
        const tb = b.tbl || null;
        const cols = tb ? (tb.cols || 1) : 0;
        const nrows = tb ? (tb.rows || []).length : 0;
        const label = b.role === "table"
          ? `表格（${nrows || "?"} 行${cols >= 2 ? " × " + cols + " 列" : ""}）· 原文见对照视图`
          : "代码清单 · 原文见对照视图";
        rows.push(`<p class="flownote" data-page="${p}" data-block="${esc(b.block_id)}">${esc(label)}</p>`);
        continue;
      }
      // 同一块内的句子合并成一段（阅读体验），块与块之间空行
      const parts = (t.sentences && t.sentences.length)
        ? t.sentences.map((s) => (s.target || "").trim()).filter(Boolean)
        : [String(t.target || "").trim()].filter(Boolean);
      if (!parts.length) {
        // M1（v1.11.0）：标题/题注这类短卡如果译文为空，不能留一张"空卡"——回显原文并标注
        const raw = String(b.text || "").trim();
        if (raw && (b.role === "heading" || b.role === "title" || b.role === "caption")) {
          rows.push(`<p class="flowp fcap" data-page="${p}" data-block="${esc(b.block_id)}">` +
                    `${esc(raw)} <span class="tag">未译·回显原文</span></p>`);
        }
        continue;
      }
      const srcText = (t.sentences && t.sentences.length)
        ? t.sentences.map((s) => s.source).join(" ")
        : (b.text || "");
      // 公式/符号/损坏文字层：译文侧本就跳过 → 通读里不给残片，只留一句标注
      const skipped = t.skip_reason && ["formula", "garbled", "meta"].includes(t.skip_reason);
      if (skipped) {
        const label = t.skip_reason === "meta" ? "作者/机构行 · 见对照视图"
          : t.skip_reason === "garbled" ? "文字层损坏 · 见原文"
          : "公式/符号 · 不译";
        rows.push(`<p class="flownote" data-page="${p}" data-block="${esc(b.block_id)}">${esc(label)}</p>`);
        continue;
      }
      // 通读纯净度（视觉专员 F5）：公式段/拉丁乱码/英文残句不进正文——
      // 判据=中文字符占比 <15%（这类块的"译文"往往原样保留了公式与英文），改渲染成标注行。
      const joined = parts.join(" ");
      const cjk = (joined.match(/[\u4e00-\u9fff]/g) || []).length;
      const cjkRatio = joined.length ? cjk / joined.length : 0;
      if (joined.length > 20 && cjkRatio < 0.15) {
        rows.push(`<p class="flownote" data-page="${p}" data-block="${esc(b.block_id)}">` +
                  `公式/符号或原文残片 · 见对照视图</p>`);
        continue;
      }
      const cap = b.role === "caption" ? " fcap" : "";
      const cont = b.cont_in ? `<span class="tag tag-cont">续上页</span>` : "";
      rows.push(`<p class="flowp${cap}" data-page="${p}" data-block="${esc(b.block_id)}">
        ${cont}<span class="src">${esc(srcText)}</span>${esc(parts.join(" "))}
        <span class="loc">定位原文</span></p>`);
    }
  }
  flowEl.innerHTML = rows.join("");
  return flowEl.querySelectorAll("p").length;
}
