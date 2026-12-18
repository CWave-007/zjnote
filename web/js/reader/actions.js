// 阅读器 v2 · 段落动作：重译 / 笔记 / 提问 / 复制 / 导出
import { api } from "../api.js";
import { esc, toast } from "../util.js";
import { st, visibleBlocks, pageTranslation, mergeBlocks } from "./model.js";

/** 轻量模态：收集"哪里不满意"，避免一个裸 prompt 让人不知道能写什么 */
export function askFeedback({ title = "重译这一段", hint = "", forceOption = false } = {}) {
  return new Promise((resolve) => {
    const wrap = document.createElement("div");
    wrap.className = "modal-mask";
    wrap.innerHTML = `<div class="modal" role="dialog" aria-modal="true">
      <h3 style="margin:2px 0 8px">${esc(title)}</h3>
      <div class="muted small" style="margin-bottom:8px">${esc(hint)}</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
        <button class="small ghost" data-q="太生硬，请更符合中文语序">太生硬</button>
        <button class="small ghost" data-q="术语翻译不对，请按领域惯例">术语错误</button>
        <button class="small ghost" data-q="有漏译，请补全">漏译</button>
        <button class="small ghost" data-q="有添加原文没有的内容，请严格忠实">多译</button>
        <button class="small ghost" data-q="公式/数字被改了，请原样保留">改动了公式数字</button>
      </div>
      <input id="fb-input" placeholder="补充意见（可留空）" style="width:100%">
      ${forceOption ? `<label class="muted small" id="fb-force-wrap"
        style="display:flex;align-items:center;gap:6px;margin-top:8px;cursor:pointer">
        <input type="checkbox" id="fb-force"> 强制翻译（跳过"代码/公式"判定，按正文完整翻译）
      </label>` : ""}
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
        <button class="ghost" data-x="cancel">取消</button>
        <button class="primary" data-x="ok">重新翻译</button>
      </div>
    </div>`;
    const done = (v) => { wrap.remove(); resolve(v); };
    const forceInput = () => !!(wrap.querySelector("#fb-force") || {}).checked;
    wrap.addEventListener("click", (e) => {
      if (e.target === wrap) done(null);
      const q = e.target.closest("[data-q]");
      if (q) { const inp = wrap.querySelector("#fb-input"); inp.value = (inp.value ? inp.value + "；" : "") + q.dataset.q; }
      const x = e.target.closest("[data-x]")?.dataset.x;
      if (x === "cancel") done(null);
      if (x === "ok") {
        done({
          feedback: wrap.querySelector("#fb-input").value.trim() || "请重译，力求准确通顺",
          force: forceInput(),
        });
      }
    });
    document.body.appendChild(wrap);
    wrap.querySelector("#fb-input").focus();
  });
}

export async function retranslate(blockIndex, onDone) {
  const blocks = visibleBlocks();
  const b = blocks[blockIndex];
  if (!b) return;
  const ans = await askFeedback({
    title: `重译第 ${blockIndex + 1} 段`,
    hint: "意见会一起发给模型；结果保存到本机，刷新后仍然有效。"
      + "该段被判成「代码清单·不译」时可勾选下面的强制翻译。",
    forceOption: true,          // v1.27.0（S3）：真复选框（旧版只在文案里写"勾选"、实际靠输入"强制"二字）
  });
  if (ans === null) return;
  const feedback = String(ans.feedback || "");
  // 兼容旧习惯：输入里含"强制"二字也视为勾选
  const force = !!ans.force || /强制/.test(feedback);
  toast("重译中…", { type: "loading" });
  try {
    const r = await api.retranslateBlock(st.docId, st.page, blockIndex, feedback, st.target, force);
    if (r.error) return toast(r.error, false);
    // 立即把结果合并进内存（服务端已落盘）
    const tr = pageTranslation() || { blocks: [] };
    const target = tr.blocks.find((x) => x.block_id === b.block_id) || { ...b };
    target.sentences = (b.sentences || []).map((s, i) => ({ ...s, target: r.targets[i] || "" }));
    target.target = (r.targets || []).join("\n");
    target.override = true;
    target.source_kind = "override";
    mergeBlocks(st.page, [{ ...target, block_id: b.block_id }]);
    if (r.partial) {
      // 缺句时**先给已经翻好的**，并告诉用户还差哪些（旧实现整段丢弃、一句都不给）
      const miss = (r.missing || []).map((i) => i + 1).join(",");
      toast(`已译 ${r.translated}/${r.total} 句（缺第 ${miss} 句，可再点重译补齐）`, { type: "info" });
    } else {
      toast(force ? "已重译（强制模式）" : "已重译（人工修订版）");
    }
    onDone && onDone();
  } catch (e) {
    toast("重译失败：" + e.message, false);
  }
}

export async function addNote(blockIndex, sentIdx = null) {
  const blocks = visibleBlocks();
  const b = blocks[blockIndex];
  if (!b) return;
  const tr = pageTranslation();
  const t = (tr?.blocks || []).find((x) => x.block_id === b.block_id);
  const s = sentIdx === null ? null : (b.sentences || []).find((x) => x.i === sentIdx);
  const quote = s ? s.text : (b.text || "");
  const text = prompt("为这段写笔记（可留空，只存摘录）：", "");
  if (text === null) return;
  const rects = (s ? (s.rects || []) : [b.rect]).filter(Boolean);
  try {
    await api.noteAdd({
      doc_id: st.docId, kind: "excerpt", content: text || "（摘录）",
      page: st.page,
      char_start: s ? s.from : b.char_start,
      char_end: s ? s.to : b.char_end,
      quote: quote.slice(0, 300), rects,
      translation: t && t.target ? String(t.target).slice(0, 200) : "",
    });
    toast("笔记已保存（同步到 annotations.md）");
  } catch (e) {
    toast("保存失败：" + e.message, false);
  }
}

export function askAbout(blockIndex, _sentIdx = null) {
  const b = visibleBlocks()[blockIndex];
  if (!b) return;
  const q = (b.text || "").slice(0, 400);
  // v1.9.0：提问必须带"从哪一段来的"上下文，问答历史里才能回溯源（用户第 7 条 + 第 6 条）
  const ctx = {
    docId: st.docId, page: st.page, blockId: b.block_id,
    paraIndex: blockIndex + 1, title: (st.docTitle || "").slice(0, 80),
    role: b.role || "body",
  };
  const ask = window.zjnote && window.zjnote.askAbout;
  if (typeof ask === "function") ask(q, ctx);
  else window.location.hash = "#ask";
}

export function copyText(text) {
  navigator.clipboard.writeText(text || "").then(
    () => toast("已复制"),
    () => toast("复制失败（浏览器未授权剪贴板）", false));
}

export function pagePlainText(page = st.page) {
  const tr = pageTranslation(page);
  if (!tr) return "";
  return (tr.blocks || []).map((b) => (b.target || "").trim()).filter(Boolean).join("\n\n");
}

export function exportPage() {
  const txt = pagePlainText();
  if (!txt) return toast("本页还没翻译", false);
  const blob = new Blob([`# ${st.docId} · 第 ${st.page} 页译文\n\n${txt}\n`], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${st.docId.replace("/", "__")}_p${st.page}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}

export async function showGlossary() {
  try {
    const d = await api.glossary(st.docId);
    const terms = Object.entries(d.terms || {});
    const wrap = document.createElement("div");
    wrap.className = "modal-mask";
    wrap.innerHTML = `<div class="modal" role="dialog" aria-modal="true" style="max-width:620px">
      <h3 style="margin:2px 0 6px">术语表 · ${esc(d.domain || "全局")}（${terms.length} 条）</h3>
      <div class="muted small" style="margin-bottom:10px">
        翻译时自动注入；要改译名请编辑 <code>domains/glossary.md</code> 或 <code>domains/${esc(d.domain || "")}/glossary.md</code>。
      </div>
      <div style="max-height:52vh;overflow:auto">
        <table class="tbl"><tr><th>English</th><th>中文</th></tr>
        ${terms.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}
        </table>
      </div>
      <div style="text-align:right;margin-top:10px"><button class="primary" data-x="ok">关闭</button></div>
    </div>`;
    wrap.addEventListener("click", (e) => {
      if (e.target === wrap || e.target.closest("[data-x]")) wrap.remove();
    });
    document.body.appendChild(wrap);
  } catch (e) {
    toast("术语表读取失败：" + e.message, false);
  }
}

export function showHelp() {
  const wrap = document.createElement("div");
  wrap.className = "modal-mask";
  wrap.innerHTML = `<div class="modal" role="dialog" aria-modal="true" style="max-width:520px">
    <h3 style="margin:2px 0 8px">阅读器快捷键</h3>
    <table class="tbl">
      <tr><td><kbd>←</kbd> / <kbd>→</kbd></td><td>上一页 / 下一页</td></tr>
      <tr><td><kbd>1</kbd> <kbd>2</kbd> <kbd>3</kbd></td><td>对照 / 覆盖 / 通读</td></tr>
      <tr><td><kbd>[</kbd> / <kbd>]</kbd></td><td>上一栏 / 下一栏</td></tr>
      <tr><td><kbd>j</kbd> / <kbd>k</kbd></td><td>向下 / 向上滚动</td></tr>
      <tr><td><kbd>Esc</kbd></td><td>返回上一页（退出阅读器）</td></tr>
      <tr><td>选中文字</td><td>可直接复制；点「提问」把选中内容带去问答</td></tr>
    </table>
    <div style="text-align:right;margin-top:10px"><button class="primary" data-x="ok">知道了</button></div>
  </div>`;
  wrap.addEventListener("click", (e) => {
    if (e.target === wrap || e.target.closest("[data-x]")) wrap.remove();
  });
  document.body.appendChild(wrap);
}
