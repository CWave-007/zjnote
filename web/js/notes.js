// 笔记：全量列表 + 过滤 + 删除 + 从 md 回读
import { api } from "./api.js";
import { esc, toast } from "./util.js";

const $ = (s) => document.querySelector(s);
let all = [];

export async function show() { await load(); }

async function load() {
  $("#n-list").innerHTML = `<div class="empty"><span class="spinner"></span> 载入…</div>`;
  try {
    const d = await api.notes("");
    all = d.items || [];
    render();
  } catch (e) {
    $("#n-list").innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
  }
}

function render() {
  const q = $("#n-filter").value.trim().toLowerCase();
  const items = all.filter((n) =>
    !q || (n.content || "").toLowerCase().includes(q) || (n.doc_id || "").toLowerCase().includes(q));
  $("#n-count").textContent = `${items.length} / ${all.length} 条`;
  if (!items.length) { $("#n-list").innerHTML = `<div class="empty">还没有笔记：在阅读器里点段落「记笔记」</div>`; return; }
  $("#n-list").innerHTML = items.map((n) => `
    <div class="card" data-id="${esc(n.note_id)}">
      <div class="row">
        <span class="badge ${n.kind === "excerpt" ? "note" : ""}">${esc(n.kind)}</span>
        <a href="#" data-open="${esc(n.doc_id)}" data-page="${n.page || 1}">${esc(n.doc_id)}</a>
        <span>p.${esc(n.page || "—")}</span>
        <span class="muted small">${esc((n.created_at || "").slice(0, 16))}</span>
        <span class="grow"></span>
        <button class="small ghost" data-del="${esc(n.note_id)}">删除</button>
      </div>
      ${n.quote ? `<div class="note-quote muted small">「${esc(n.quote.slice(0, 160))}」</div>` : ""}
      <div>${esc(n.content)}</div>
    </div>`).join("");
  $("#n-list").querySelectorAll("[data-open]").forEach((a) => {
    a.onclick = (e) => { e.preventDefault(); window.zjnote.openReader(a.dataset.open, Number(a.dataset.page || 1)); };
  });
  $("#n-list").querySelectorAll("[data-del]").forEach((b) => {
    b.onclick = async () => {
      if (!confirm("删除这条笔记？（annotations.md 会同步更新）")) return;
      await api.noteDel(b.dataset.del);
      toast("已删除");
      load();
    };
  });
}

$("#n-filter").addEventListener("input", render);
$("#n-sync").onclick = async () => {
  try {
    const r = await api.notesSync();
    const list = r.synced || [];
    const sum = list.reduce((a, x) => ({ add: a.add + (x.added || 0), upd: a.upd + (x.updated || 0), rm: a.rm + (x.removed || 0) }), { add: 0, upd: 0, rm: 0 });
    toast(`回读完成：新增 ${sum.add} / 更新 ${sum.upd} / 删除 ${sum.rm}`);
    load();
  } catch (e) { toast("回读失败：" + e.message, false); }
};
