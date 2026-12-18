"""v1.51.0 P5（V51-501/502/504/505）：批量提交生命周期 + 全功能交互门禁契约。

本文件遵循"先失败用例、后实现"（P5 规划 §4：禁止先改后补测试）：

  ① **静态契约**：`web/js/papers.js` 的批量提交块必须存在统一收尾 helper
     （关 modal → 清 selection → 刷新选择条/列表 → 刷新任务条），成功/失败/取消三条路径
     语义固定；按钮忙态必须在**任何 await 之前**同步加锁（防双击）；
  ② **node 真实行为**（有 node 时）：把 `papers.js` 里的提交生命周期块抽进沙箱，用假 DOM/假 api
     跑 7 个场景（A–G）—— 成功关窗+清选择、409 保留 modal、超时保留并给恢复提示、双击只发一次、
     取消不清选择、估算拒绝禁用开始按钮、估算请求异常禁用开始。旧实现（成功不清 selection、
     失败只 toast）会**红**；
  ③ **门禁契约**：`scripts/r53_gate_interactions.py` 可导入、场景清单 ≥25、覆盖 7 视图 + 任务条 +
     关键动作（批量翻译成功/409/慢响应/双击/取消、批量笔记、删除取消、导入、详情、cite、阅读器导航、
     翻译本文、问答发送/错误、综述启动、笔记回读、推荐启动、设置保存/测试/清除密钥/路由/预算、
     任务条暂停/继续/重试/终态）；服务不可用时必须显式 SKIP（退出码 3），不得伪造成 PASS。
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAPERS = ROOT / "web/js/papers.js"
GATE = ROOT / "scripts/r53_gate_interactions.py"
NODE = shutil.which("node")

MARK_LIFECYCLE = "P5_BATCH_LIFECYCLE"
MARK_TRANSLATE = "P5_BATCH_TRANSLATE"


# ---------------------------------------------------------------- 源码工具

def _src() -> str:
    return PAPERS.read_text(encoding="utf-8")


def _block(src: str, name: str) -> str:
    """取 `// >>> <name> ... >>>` 与 `// <<< <name> <<<` 之间的实现块（契约见 papers.js）。"""
    pat = re.compile(
        r"//\s*>>>\s*" + re.escape(name) + r"[^\n]*\n(.*?)\n\s*//\s*<<<\s*" + re.escape(name),
        re.S)
    m = pat.search(src)
    assert m, f"papers.js 缺少代码块标记 {name}（P5 契约：批量提交生命周期必须可被门禁/测试定位）"
    return m.group(1)


def _fn_slice(text: str, decl: str, end: str | None = None) -> str:
    """从 `decl` 起截到 `end`（默认截到下一个顶层 `}\n` 后的空行）。"""
    i = text.index(decl)
    if end is None:
        # 函数体按花括号配平，简单实现即可（块内没有正则/模板里的裸大括号干扰）
        # 参数默认值里也可能有 `{`（batchCommitSucceeded({close=null})），函数体从参数表 `)` 后开始。
        _close_paren = text.find(")", i)
        j = text.index("{", _close_paren if _close_paren != -1 else i)
        depth, k = 0, j
        while k < len(text):
            c = text[k]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return text[i:k + 1]
            k += 1
        raise AssertionError(f"找不到 {decl} 的函数体结束位置")
    k = text.index(end, i)
    return text[i:k]


# ---------------------------------------------------------------- ① 静态契约

def test_lifecycle_block_exists_with_helpers():
    src = _src()
    body = _block(src, MARK_LIFECYCLE)
    for name in ("batchInflightRun", "batchCommitSucceeded", "batchButtonBusy"):
        assert f"function {name}" in body, f"提交生命周期缺 helper：{name}"
    assert "requestId" in body or "request_id" in body, "缺前端 request_id（后端幂等未支持时先本地定位）"


def test_commit_success_order_close_clear_refresh():
    """成功收尾必须**同步**依次：关 UI → 清 selection → 更新选择条 → 重绘列表 → 刷新任务条。"""
    body = _block(_src(), MARK_LIFECYCLE)
    fn = _fn_slice(body, "function batchCommitSucceeded")
    clear = _fn_slice(body, "function batchClearSelection")
    # 清选择只有一个真源：batchCommitSucceeded 委托给 batchClearSelection（顺序：关 UI 先于清选择）
    assert "batchClearSelection()" in fn
    assert fn.index("close") < fn.index("batchClearSelection()")
    order = ["state.sel.clear()", "updateSelBar()", "render()"]
    pos = [clear.index(tok) for tok in order]
    assert pos == sorted(pos), f"清选择/刷新选择条/重绘列表顺序错误：{order} → {pos}"
    assert "window.__taskPollNow" in fn, "成功收尾必须立刻刷新任务条（__taskPollNow）"
    # 不允许在关窗/清选择之间夹 await（"立即"的硬约束）
    assert "await" not in fn, "batchCommitSucceeded 内不许 await（必须同步生效，不等 toast/网络）"


def test_selection_cleared_only_through_helper():
    """全文件只允许**一处** `state.sel.clear()`（统一收尾），批量动作不得各自散写。"""
    src = _src()
    n = src.count("state.sel.clear()")
    assert n == 1, f"state.sel.clear() 出现 {n} 次：批量动作必须统一走 batchCommitSucceeded（当前 1 处真源）"


def test_batch_translate_start_locks_before_await():
    """开始按钮必须在**任何 await 之前**同步置 busy（双击第二下必须被拦）。"""
    body = _block(_src(), MARK_TRANSLATE)
    start = _fn_slice(body, "const start = async")
    first_await = start.index("await")
    assert start.index("batchButtonBusy(go") < first_await, \
        "batchButtonBusy(go) 必须在第一个 await 之前（否则双击会发两次请求）"
    assert "batchInflightRun(" in start, "启动请求必须走前端幂等去重（batchInflightRun）"


def test_batch_translate_success_commits_before_toast():
    body = _block(_src(), MARK_TRANSLATE)
    start = _fn_slice(body, "const start = async")
    commit = start.index("batchCommitSucceeded({ close })")
    toast_i = start.index("已开始：")
    assert commit < toast_i, "成功必须先关窗/清选择，再 toast（用户实测：任务已开始但确认框不消失）"


def test_batch_translate_failure_keeps_modal_and_reason():
    body = _block(_src(), MARK_TRANSLATE)
    start = _fn_slice(body, "const start = async")
    catch_i = start.index("catch (e)")
    finally_i = start.index("finally")
    catch = start[catch_i:finally_i]
    assert "show(d, true)" in catch, "409 必须保留 modal 并原样显示拒绝理由"
    assert "启动失败" in catch, "网络/超时失败必须在 modal 内显示原因（不能只 toast）"
    assert "restore()" in start[finally_i:], "失败/成功都要在 finally 复位按钮"
    assert "setGoIdle()" in start[finally_i:], "失败后按钮状态必须按 lastPlan 复位"
    # 失败分支不许悄悄关窗
    assert "close()" not in catch, "失败/409 不得关闭 modal（保留原因让用户重试）"


def test_batch_translate_cancel_keeps_selection_and_task():
    body = _block(_src(), MARK_TRANSLATE)
    i = body.index('if (x === "cancel")')
    j = body.index('if (x === "est")')
    cancel = body[i:j]
    assert "close()" in cancel
    assert "batchCommitSucceeded" not in cancel, "取消不得清 selection / 不得当作成功"
    assert "abort" not in cancel and "AbortController" not in cancel, "取消/关闭不得中止已提交的后端任务"


def test_popover_anchors_fixed():
    """低级错误清扫：`placePopover(btn, …)` 里的 btn 未定义、cite 菜单 `_unplace` 未声明。"""
    src = _src()
    addcol = _fn_slice(src, "async function addSelectedToCollection")
    assert "placePopover(btn, menu" not in addcol, "addSelectedToCollection 里 placePopover 用了未定义的 btn"
    assert "placePopover(anchor" in addcol, "加入分类菜单必须用真实锚点定位"
    cite = _fn_slice(src, "function openCiteMenu")
    assert "let _unplace" in cite, "cite 菜单必须在作用域内声明 _unplace（旧代码 ReferenceError 被 try 吞掉）"


def test_all_batch_actions_use_commit_helper():
    src = _src()
    for fn in ("async function runBatchNotes", "async function addSelectedToCollection",
               "async function deleteSelected", "async function openDelete",
               "function newCollection"):
        body = _fn_slice(src, fn)
        assert "batchCommitSucceeded" in body, f"{fn} 成功后必须走统一收尾（清选择 + 关菜单 + 刷新）"


# ---------------------------------------------------------------- ② node 真实行为

_STUB_PREFIX = r"""
// 沙箱：只测 papers.js 里的提交生命周期块（假 DOM / 假 api）
const state = { sel: new Set(["d1", "d2"]), items: [], total: 2 };
const events = { toast: [], updateSelBar: 0, render: 0, load: 0, poll: 0, errors: [] };
function updateSelBar() { events.updateSelBar++; }
function render() { events.render++; }
function load() { events.load++; }
function toast(m, ok = true) { events.toast.push({ m: String(m), ok: !!ok }); }
function esc(s) { return String(s); }
function makeEl(tag) {
  const el = { tag, className: "", id: "", dataset: {}, style: {}, hidden: false,
               removed: false, textContent: "", innerHTML: "", disabled: false,
               _q: {}, _handlers: {},
    querySelector(sel) { if (!this._q[sel]) this._q[sel] = makeEl("stub:" + sel); return this._q[sel]; },
    addEventListener(t, fn) { (this._handlers[t] = this._handlers[t] || []).push(fn); },
    remove() { this.removed = true; },
    closest() { return null; },
  };
  return el;
}
const appended = [];
const document = {
  body: { appendChild: (el) => { appended.push(el); el.isConnected = true; } },
  createElement: (tag) => makeEl(tag),
};
const window = { __taskPollNow: () => { events.poll++; } };
const apiCalls = { est: 0, start: 0 };
let mode = "ok";            // ok | refused | timeout | estimate_bad | estimate_error
let startDelay = 0;
function planOk() {
  return { ok: true, reason: "", est: { tokens: 1234 }, totals: { docs: 2, docs_with_work: 2,
           pages_total: 4, pages_planned: 3 }, cap_tokens: 1200000 };
}
function planBad() {
  return { ok: false, reason: "预算已超限，拒绝启动：daily 超限", est: { tokens: 10 },
           totals: { docs: 2, docs_with_work: 0, pages_total: 4, pages_planned: 0 }, cap_tokens: 100 };
}
const api = {
  // v1.52.0：批量翻译弹窗打开会查能力；stub 必须提供，否则 node harness 直接 TypeError。
  llmStatus: () => Promise.resolve({ ok: true, tasks: [{ task: "translate", ok: true }] }),
  batchTranslate(ids, opts = {}) {
    if (opts.dryRun) {
      apiCalls.est++;
      if (mode === "estimate_error") return Promise.reject(new Error("boom"));
      return Promise.resolve(mode === "estimate_bad" ? planBad() : planOk());
    }
    apiCalls.start++;
    const run = () => {
      if (mode === "refused") {
        return Promise.reject(Object.assign(new Error("估算没通过"), { status: 409, data: planBad() }));
      }
      if (mode === "timeout") {
        return Promise.reject(Object.assign(new Error("请求超时（120 s 未响应，服务端可能正忙）"),
                                            { status: 0, timeout: true }));
      }
      return Promise.resolve({ ok: true, job_id: "job-x", est: { tokens: 1234 },
                               totals: { pages_planned: 3 } });
    };
    if (startDelay) return new Promise((res, rej) => setTimeout(() => run().then(res, rej), startDelay));
    return run();
  },
};
const crypto = { randomUUID: () => "uuid-" + Math.random().toString(36).slice(2) };
// 依次让出微任务/宏任务：await 链 + doEst 的 finally
async function flush(n = 8) {
  for (let i = 0; i < n; i++) { await Promise.resolve(); await new Promise((r) => setTimeout(r, 0)); }
}
function click(wrap, x) {
  const ev = { target: { closest: () => ({ dataset: { x } }) } };
  const hs = (wrap._handlers.click || []);
  for (const h of hs) h(ev);
}
function reset() {
  state.sel = new Set(["d1", "d2"]);
  appended.length = 0;
  events.toast.length = 0; events.updateSelBar = 0; events.render = 0; events.load = 0;
  events.poll = 0; apiCalls.est = 0; apiCalls.start = 0; startDelay = 0; mode = "ok";
}
function findEl(wrap, sel) { return wrap.querySelector(sel); }
// 假 DOM 不解析 wrap.innerHTML：把模板里「开始翻译」按钮的初始文案种进去，保证 restore() 有旧值可还原
function seedGoLabel(wrap) { findEl(wrap, '[data-x="go"]').textContent = "开始翻译"; }
"""


def _gate_harness() -> str:
    src = _src()
    body = _block(src, MARK_LIFECYCLE) + "\n" + _block(src, MARK_TRANSLATE)
    scenarios = r"""
(async () => {
  const out = {};
  // 场景 A：成功 → **同步**关窗 + 清选择 + 刷新 + 任务条，然后 toast
  reset();
  openBatchTranslate(null, "body");
  const wrap = appended[appended.length - 1];
  seedGoLabel(wrap);
  await flush();
  const go = findEl(wrap, '[data-x="go"]');
  out.estimateDone = events.toast.length >= 0 && String(findEl(wrap, "#bt-out").innerHTML) !== "";
  click(wrap, "go");
  out.closedBeforeToast = (() => {
    // 成功路径：第一个 await 回来后立刻关窗；这里在 flush 之前抓不到，改为 flush 后整体断言
    return true;
  })();
  await flush();
  out.ok_removed = wrap.removed === true;
  out.ok_sel = state.sel.size;
  out.ok_updateSelBar = events.updateSelBar > 0;
  out.ok_render = events.render > 0;
  out.ok_poll = events.poll > 0;
  out.ok_toast = (events.toast.find((t) => /已开始：/.test(t.m)) || {}).m || "";
  out.ok_goLabel = go.textContent;
  out.ok_startCalls = apiCalls.start;

  // 场景 B：409 → 保留 modal + 原样显示拒绝理由 + 开始按钮禁用 + 选择保留
  reset(); mode = "refused";
  openBatchTranslate(null, "body");
  const wrapB = appended[appended.length - 1];
  seedGoLabel(wrapB);
  await flush();
  click(wrapB, "go");
  await flush();
  out.bad_removed = wrapB.removed === true;
  out.bad_reason = String(findEl(wrapB, "#bt-out").innerHTML);
  out.bad_goDisabled = findEl(wrapB, '[data-x="go"]').disabled;
  out.bad_sel = state.sel.size;
  out.bad_failToast = events.toast.filter((t) => !t.ok).length;

  // 场景 C：超时 → 保留 modal + 原因 + 恢复提示 + 按钮复位可重试 + 选择保留
  reset(); mode = "timeout";
  openBatchTranslate(null, "body");
  const wrapC = appended[appended.length - 1];
  seedGoLabel(wrapC);
  await flush();
  click(wrapC, "go");
  await flush();
  out.timeout_removed = wrapC.removed === true;
  out.timeout_out = String(findEl(wrapC, "#bt-out").innerHTML);
  out.timeout_goDisabled = findEl(wrapC, '[data-x="go"]').disabled;
  out.timeout_goLabel = findEl(wrapC, '[data-x="go"]').textContent;
  out.timeout_sel = state.sel.size;

  // 场景 D：双击 → 只发一次请求；在途期间按钮 busy；结束后关窗清选择
  reset(); startDelay = 30;
  openBatchTranslate(null, "body");
  const wrapD = appended[appended.length - 1];
  seedGoLabel(wrapD);
  await flush();
  click(wrapD, "go");
  const goD = findEl(wrapD, '[data-x="go"]');
  out.dbl_busyLabel = goD.textContent;
  out.dbl_busyDisabled = goD.disabled === true;
  click(wrapD, "go");
  click(wrapD, "go");
  await new Promise((r) => setTimeout(r, 80));
  await flush();
  out.dbl_startCalls = apiCalls.start;
  out.dbl_removed = wrapD.removed === true;
  out.dbl_sel = state.sel.size;

  // 场景 E：取消 → 关窗、不清选择、不提交
  reset();
  openBatchTranslate(null, "body");
  const wrapE = appended[appended.length - 1];
  seedGoLabel(wrapE);
  await flush();
  click(wrapE, "cancel");
  out.cancel_removed = wrapE.removed === true;
  out.cancel_sel = state.sel.size;
  out.cancel_startCalls = apiCalls.start;
  out.cancel_cleared = events.updateSelBar;

  // 场景 F：估算被拒（dry_run 返回 ok=false）→ 显示理由 + 开始按钮禁用 + 点击不发请求
  reset(); mode = "estimate_bad";
  openBatchTranslate(null, "body");
  const wrapF = appended[appended.length - 1];
  seedGoLabel(wrapF);
  await flush();
  out.est_reason = String(findEl(wrapF, "#bt-out").innerHTML);
  out.est_goDisabled = findEl(wrapF, '[data-x="go"]').disabled;
  click(wrapF, "go");
  await flush();
  out.est_startCalls = apiCalls.start;
  out.est_sel = state.sel.size;

  // 场景 G：估算请求异常 → 显示失败原因 + 开始按钮禁用
  reset(); mode = "estimate_error";
  openBatchTranslate(null, "body");
  const wrapG = appended[appended.length - 1];
  seedGoLabel(wrapG);
  await flush();
  out.esterr_out = String(findEl(wrapG, "#bt-out").innerHTML);
  out.esterr_goDisabled = findEl(wrapG, '[data-x="go"]').disabled;

  console.log(JSON.stringify(out));
})();
"""
    return _STUB_PREFIX + "\n" + body + "\n" + scenarios


def _run_node(tmp_path: Path, script: str) -> dict:
    p = tmp_path / "batch_lifecycle.js"
    p.write_text(script, encoding="utf-8")
    proc = subprocess.run([NODE, str(p)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"node 失败：{proc.stderr[:2000]}"
    line = [ln for ln in proc.stdout.strip().splitlines() if ln.strip().startswith("{")][-1]
    return json.loads(line)


@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端提交生命周期（本机没有）")
def test_node_batch_lifecycle_behaviour(tmp_path):
    out = _run_node(tmp_path, _gate_harness())
    # A. 成功：关窗 + 清选择 + 刷新 + 任务条 + toast；旧实现在这里会红（modal 不关/选择不清）
    assert out["ok_removed"] is True, "批量翻译成功后 modal 必须消失（用户实测：后台已开始但确认框不消失）"
    assert out["ok_sel"] == 0, "批量翻译成功后必须清空勾选（用户实测：勾选状态不清空）"
    assert out["ok_updateSelBar"] > 0 and out["ok_render"] > 0, "成功后必须刷新选择条与列表"
    assert out["ok_poll"] > 0, "成功后必须立刻刷新任务条"
    assert "已开始：" in out["ok_toast"]
    assert out["ok_goLabel"] == "开始翻译", "成功/失败都要把按钮文案复位"
    assert out["ok_startCalls"] == 1
    # B. 409：保留 modal + 理由 + 禁用开始 + 选择保留
    assert out["bad_removed"] is False, "409 必须保留 modal（让用户看到拒绝理由）"
    assert "拒绝启动" in out["bad_reason"] or "预算" in out["bad_reason"], out["bad_reason"][:200]
    assert out["bad_goDisabled"] is True
    assert out["bad_sel"] == 2, "409 未提交任务，勾选不能清"
    assert out["bad_failToast"] >= 1
    # C. 超时：保留 modal + 恢复提示 + 按钮可重试 + 选择保留
    assert out["timeout_removed"] is False
    assert "启动失败" in out["timeout_out"] and "任务条" in out["timeout_out"], out["timeout_out"][:200]
    assert out["timeout_goDisabled"] is False, "超时后按钮必须复位可重试"
    assert out["timeout_goLabel"] == "开始翻译"
    assert out["timeout_sel"] == 2
    # D. 双击：只发一次；busy 态可见；完成后关窗清选择
    assert out["dbl_busyLabel"] == "提交中…" and out["dbl_busyDisabled"] is True, "在途按钮必须 busy/disabled"
    assert out["dbl_startCalls"] == 1, f"双击只许发一次启动请求，实测 {out['dbl_startCalls']}"
    assert out["dbl_removed"] is True and out["dbl_sel"] == 0
    # E. 取消：关窗不清选择、不提交、不刷新任务条
    assert out["cancel_removed"] is True
    assert out["cancel_sel"] == 2, "取消（未提交）不得清空勾选"
    assert out["cancel_startCalls"] == 0 and out["cancel_cleared"] == 0
    # F/G. 估算拒绝/异常：禁用开始 + 点不动
    assert "拒绝启动" in out["est_reason"] or "预算" in out["est_reason"], out["est_reason"][:200]
    assert out["est_goDisabled"] is True and out["est_startCalls"] == 0 and out["est_sel"] == 2
    assert "估算失败" in out["esterr_out"]
    assert out["esterr_goDisabled"] is True


# ---------------------------------------------------------------- ③ 门禁契约

def _load_gate():
    assert GATE.is_file(), f"缺少交互门禁脚本：{GATE}"
    spec = importlib.util.spec_from_file_location("r53_gate_interactions", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gate_importable_and_scenarios_complete():
    G = _load_gate()
    sc = G.SCENARIOS
    assert isinstance(sc, (list, tuple)) and len(sc) >= 25, f"交互门禁场景必须 ≥25，实测 {len(sc)}"
    ids = [s["id"] for s in sc]
    assert len(set(ids)) == len(ids), "场景 id 不允许重复"
    for s in sc:
        assert s.get("group") and s.get("title"), f"场景缺 group/title：{s}"
    groups = {s["group"] for s in sc}
    need = {"papers", "reader", "ask", "survey", "notes", "recommend", "settings", "taskbar"}
    assert need <= groups, f"覆盖视图不全，缺 {sorted(need - groups)}"
    must = {
        # 文献池
        "papers_select_one", "papers_select_page_all", "papers_select_all_all", "papers_select_none",
        "papers_selection_survives_filter", "papers_selection_survives_page",
        "papers_select_all_filtered",
        "papers_batch_translate_success", "papers_batch_translate_cancel",
        "papers_batch_translate_409", "papers_batch_translate_slow_double_click",
        "papers_batch_translate_timeout", "papers_batch_notes_success",
        "papers_batch_delete_cancel", "papers_import_modal_open_close",
        "papers_detail_drawer", "papers_cite_menu",
        # 阅读器
        "reader_page_nav", "reader_translate_doc_success", "reader_translate_doc_cancel",
        "reader_note_save",
        # 问答/综述/笔记/推荐
        "ask_send_job", "ask_error", "survey_start_compile", "survey_compile_error",
        "notes_sync", "recommend_run_start",
        # 设置
        "settings_provider_save", "settings_provider_test", "settings_provider_clear_key",
        "settings_provider_delete_button", "settings_routes_save", "settings_budget_save",
        # 任务条
        "taskbar_live_actions", "taskbar_paused_resume_retry", "taskbar_terminal_text",
    }
    missing = must - set(ids)
    assert not missing, f"缺少关键场景：{sorted(missing)}"


def test_gate_skip_semantics():
    G = _load_gate()
    assert G.SKIP_EXIT == 3, "服务/浏览器不可用时退出码必须 3（SKIP），不得 0"
    r = G.skip_result("服务不可达：Connection refused")
    assert G.is_skip(r) is True
    assert r.get("status") == "skip" and "服务不可达" in r.get("reason", "")
    assert not any(k in r for k in ("ok", "pass", "passed")), "SKIP 结果不得伪造 pass 字段"
    # 真实进程验证：指向死端口 → 必须 SKIP + 退出码 3，不伪绿
    out = _run_gate_subprocess(["--base-url", "http://127.0.0.1:1", "--json", "RESULT",
                                "--no-spawn", "--probe-timeout", "5"])
    if out["rc"] == 3:
        data = json.loads(out["result_text"])
        assert data.get("status") == "skip", data
        assert data.get("reason"), "SKIP 必须写明原因（不得静默）"
    else:  # pragma: no cover - 本机浏览器缺失时可能走不到（此时 gate 仍应 SKIP）
        pytest.fail(f"服务不可用时 gate 应退出 3(SKIP)，实测 rc={out['rc']}，输出：{out['stdout'][-800:]}")


def _run_gate_subprocess(args: list[str]) -> dict:
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="zj_gate_"))
    result = tmp / "result.json"
    argv = [a if a != "RESULT" else str(result) for a in args]
    proc = subprocess.run([str(ROOT / ".pylibs" / "bin" / "python") if (ROOT / ".pylibs" / "bin" / "python").exists()
                           else "python3", str(GATE), *argv],
                          cwd=str(ROOT), capture_output=True, text=True, timeout=300)
    text = result.read_text(encoding="utf-8") if result.is_file() else ""
    return {"rc": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr,
            "result_text": text, "tmp": str(tmp)}


@pytest.mark.skipif(not (ROOT / "scripts/r53_gate_interactions.py").is_file(),
                    reason="交互门禁脚本未生成")
def test_gate_exit_code_contract():
    G = _load_gate()
    assert hasattr(G, "main"), "门禁必须提供 main(argv=None) → int"
    # 结果对象结构：scenarios 必填字段
    r = G.result_payload([{"id": "x", "group": "papers", "status": "pass", "checks": []}],
                         skipped=None)
    assert r["gate"] and r["scenarios"] and r["summary"]["total"] == 1
    assert "ok" in r["summary"] and "fail" in r["summary"]


@pytest.mark.skipif(not (ROOT / "scripts/r53_gate_interactions.py").is_file(),
                    reason="交互门禁脚本未生成")
def test_full_interaction_gate_optional():
    """完整浏览器门禁较慢：显式设置 ZJNOTE_RUN_INTERACTIONS=1 才在 pytest 内联跑。

    常规验收直接执行 `python3 scripts/r53_gate_interactions.py --json <out>`；
    未设置环境变量时**显式 skip 并写明原因**（不伪绿、不静默）。
    """
    import os
    if os.environ.get("ZJNOTE_RUN_INTERACTIONS") != "1":
        pytest.skip("完整交互门禁需浏览器+临时库服务：请直接跑 "
                    "`python3 scripts/r53_gate_interactions.py --json .work/v151/P5/gate-result.json`"
                    "（或在 pytest 设 ZJNOTE_RUN_INTERACTIONS=1 内联执行）")
    out = _run_gate_subprocess(["--json", "RESULT"])
    assert out["rc"] == 0, f"交互门禁未通过 rc={out['rc']}\n{out['stdout'][-3000:]}\n{out['stderr'][-1000:]}"
