"""第四十九/五十轮 B1-03：**导入提交即关窗** + 异步提交/失败恢复 + 非阻塞去重提示。

覆盖三件事（task-38 验收）：
  ① 静态断言：点「开始导入」的处理器里，`mask.hidden = true` 出现在**任何 `await` 之前**
     （用户要"与窗口消失同步生效"；旧实现要等 `importStart` 响应回来才关窗，忙时被拖 9–60 s）；
  ② 静态断言：失败分支必须可见可恢复（toast 原因 + 「重新打开导入」入口，且能复用已上传文件）；
     `importStart` 全文件**只调一次**；重复项默认自动跳过、不再弹阻塞 modal；提交在途锁存在；
  ③ node harness（本机有 node 时）：把 papers.js 里的 `IMPORT_SUBMIT_BLOCK` 真代码段放进沙箱，
     模拟点击，断言**关窗同步发生**（同步段结束时网络调用数 = 0）、成功只提交一次、
     失败时 toast + 列表入口出现、点「重新打开导入」恢复 staged 选择。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAPERS = ROOT / "web/js/papers.js"
NODE = shutil.which("node")


def _src() -> str:
    return PAPERS.read_text(encoding="utf-8")


def _strip_js_comments(text: str) -> str:
    """去掉 // 行注释与 /* */ 块注释（静态判序时只认**代码**，注释里的 "await" 不算）。"""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "\"'`":
            q = c
            out.append(c)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == "\\":
                    i += 1
                    if i < n:
                        out.append(text[i])
                elif text[i] == q:
                    i += 1
                    break
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _submit_handler_slice(src: str) -> str:
    """抽出「开始导入」click 处理器里 `if (x !== "ok") return;` 之后到处理器结束的**代码**（去注释）。"""
    anchor = src.index('if (x !== "ok") return;')
    end = src.index("\n});", anchor)
    return _strip_js_comments(src[anchor:end])


# ---------------------------------------------------------------------------
# ① 静态：关窗在任何 await 之前
# ---------------------------------------------------------------------------

def test_close_dialog_before_any_await():
    src = _src()
    body = _submit_handler_slice(src)
    assert "mask.hidden = true" in body, "提交处理器里没有关窗"
    i_close = body.index("mask.hidden = true")
    i_await = body.find("await ")
    assert i_await != -1, "处理器里应存在 await（后台提交），否则测量无效"
    assert i_close < i_await, (
        "关窗前出现了 await：用户点「开始导入」后仍会被网络请求挡住"
        f"（mask.hidden@{i_close} vs 首个 await@{i_await}）"
    )
    # 关窗队列：锁 → 快照 → 关窗 → 清 UI → toast，全部同步
    i_lock = body.index("_impSubmitting = true")
    i_reset = body.index("resetImportUi()", i_close)
    i_toast = body.index("已提交，导入在后台进行", i_close)
    assert i_lock < i_close, "提交在途锁应早于关窗设置（防连点重复请求）"
    assert i_close < i_reset < i_await, "resetImportUi 应在关窗后、await 前同步执行"
    assert i_close < i_toast < i_await, "「已提交，导入在后台进行」toast 应在关窗前后的同步段内"


def test_no_network_before_close():
    """处理器里关窗之前不许出现网络调用（静态兜底：api.importCheck/api.importStart）。"""
    body = _submit_handler_slice(_src())
    i_close = body.index("mask.hidden = true")
    head = body[:i_close]
    for bad in ("api.importCheck(", "api.importStart(", "api.uploadPdf("):
        assert bad not in head, f"关窗之前不应调用 {bad}"


# ---------------------------------------------------------------------------
# ② 静态：失败可见可恢复 / 幂等 / 去重不阻塞
# ---------------------------------------------------------------------------

def test_failure_branch_has_reopen_entry():
    src = _src()
    assert "function impSubmitFailed" in src, "缺提交失败处理器"
    fail_fn = src[src.index("function impSubmitFailed"):]
    fail_fn = fail_fn[: fail_fn.index("\n}\n") + 3]
    assert "toast(" in fail_fn and "导入提交失败" in fail_fn, "失败必须 toast 明确原因"
    assert "重新打开导入" in fail_fn, "失败分支缺「重新打开导入」入口"
    assert "#pur-import-reopen" in fail_fn, "缺「重新打开导入」的 DOM 入口 id"
    # 入口真的接线到复开函数；复开函数必须复用 staged（不能只重开空窗）
    assert "reopenImportWithStaged()" in fail_fn
    assert "function reopenImportWithStaged" in src
    reopen = src[src.index("function reopenImportWithStaged"):]
    assert "impState.staged = [..." in reopen, "复开时必须复用上次的 staged 列表"
    assert "重新选择 PDF" in reopen, "无法复用时必须提示重选（不许静默）"
    assert "impState.reuse = true" in reopen, "复用时需打 reuse 标记（避免输入事件清掉 staged）"
    # 后台提交的 catch 必须走失败处理器
    bg = src[src.index("async function impSubmitInBackground"):]
    assert "impSubmitFailed(err, payload)" in bg


def test_import_start_called_once():
    src = _src()
    assert src.count("api.importStart(") == 1, (
        "importStart 必须只有一处调用点（合并到后台提交函数），否则重复提交风险无法静态审计")


def test_duplicate_precheck_is_non_blocking_by_default():
    src = _src()
    body = _submit_handler_slice(src)
    assert "askDuplicate(" not in body, "提交处理器里不允许再出现阻塞式重复 modal"
    bg = src[src.index("async function impSubmitInBackground"):]
    assert "已自动跳过" in bg, "重复项应默认自动跳过并 toast 告知数量"
    assert 'localStorage.getItem("zjnote.import.askDuplicate")' in src, (
        "askDuplicate 应降级为可选设置（默认关）")
    # 可选弹窗只在开关打开时才会被调用
    assert bg.count("askDuplicate(dups)") == 1
    assert "if (impAskDuplicateEnabled())" in bg
    # 语义保持：只有非重复项被提交 + 全部被跳过时不许发空 payload
    assert "!skipSet.has(stripHash(n))" in bg and "!skipSet.has(v)" in bg
    assert "均已在库中，未提交新的导入" in bg


def test_submit_inflight_lock_exists():
    src = _src()
    assert "let _impSubmitting = false;" in src
    body = _submit_handler_slice(src)
    assert "if (_impSubmitting) return;" in body, "缺跨 reset 的提交在途锁"
    assert "if (gen === _impSubmitGen) _impSubmitting = false;" in body, "在途锁必须在 finally 释放"


def test_taskbar_handoff_wired():
    src = _src()
    bg = src[src.index("async function impSubmitInBackground"):]
    assert "window.__taskPollNow" in bg, "提交成功后应立即刷新任务条（否则要等 30s 空闲轮询）"
    assert "watchImportJob(r.job_id" in bg, "任务条/结束报告接管链路缺失"
    # 结束报告文案保留（成功/待补/失败 + 两阶段"增强任务已排队"）
    watch = src[src.index("async function watchImportJob"):]
    assert "待补元数据" in watch and "失败 ${failed.length}" in watch
    assert "增强任务已排队" in watch


def test_import_begin_upload_preserves_reused_staging():
    """复用 staging 时，改 arXiv 号不能把已上传的 staged 清掉。"""
    src = _src()
    fn = src[src.index("async function importBeginUpload"):]
    fn = fn[: fn.index("\n}\n") + 3]
    assert "keepStaged" in fn and "impState.reuse" in fn


# ---------------------------------------------------------------------------
# ③ node harness：真代码段模拟点击（本机无 node 时跳过）
# ---------------------------------------------------------------------------

def _extract_block() -> str:
    src = _src()
    m = re.search(
        r"// >>> IMPORT_SUBMIT_BLOCK[^\n]*>>>\n(.*?)// <<< IMPORT_SUBMIT_BLOCK <<<",
        src, re.S)
    assert m, "papers.js 里找不到 IMPORT_SUBMIT_BLOCK 标记"
    return m.group(1)


def _harness(extra_js: str, *, mode: str = "ok") -> str:
    prefix = textwrap.dedent("""
        const ELS = {
          "#import-mask": { hidden: false },
          "#imp-arxiv": { value: "2401.00001" },
          "#imp-domain": { value: "auto" },
          "#imp-note": { value: "tldr" },
          "#imp-translate": { checked: true },
          "#imp-propose": { checked: false },
        };
        const $imp = (s) => ELS[s] || null;
        const impState = { phase: "ready", files: [], staged: ["paper-a.pdf"], failed: [],
                           busy: false, jobId: "", reuse: false };
        const events = { toasts: [], status: [], okBtns: [], watch: [], polls: 0, resets: 0, asks: [],
                         callsWhileOpen: 0 };
        function toast(m, ok = true) { events.toasts.push({ m, ok }); }
        function esc(s) { return String(s); }
        function impStatus(h) { events.status.push(h); }
        function impSetOk(on, label) { events.okBtns.push({ on, label }); }
        function impBar(p, t) { return t; }
        function resetImportUi() {
          events.resets++;
          impState.phase = "idle"; impState.staged = []; impState.failed = [];
          impState.busy = false; impState.reuse = false;
        }
        function watchImportJob(...a) { events.watch.push(a); }
        function load() {}
        function askDuplicate(items) { events.asks.push(items); return Promise.resolve("skip"); }
        function setTimeout(fn, ms) { return 0; }
        const window = { __taskPollNow: () => { events.polls++; } };
        const localStorage = { getItem: () => null };
        const nodes = { box: null };
        const document = {
          _click: [],
          addEventListener: (t, fn) => { if (t === "click") document._click.push(fn); },
          getElementById: (id) => {
            if (id === "p-list") return { parentNode: { insertBefore: (el) => { nodes.box = el; } } };
            if (id === "p-import-report") return nodes.box;
            return null;
          },
          createElement: () => {
            const box = { id: "", className: "", style: { cssText: "" }, innerHTML: "",
                          links: {}, removed: false,
              querySelector: (sel) => { const el = { onclick: null }; box.links[sel] = el; return el; },
              remove: () => { box.removed = true; } };
            return box;
          },
        };
        let apiMode = "ok";
        const apiCalls = { check: [], start: [] };
        const api = {
          importCheck: (b) => {
            if (ELS["#import-mask"].hidden !== true) events.callsWhileOpen++;
            apiCalls.check.push(b);
            if (apiMode === "dup") {
              return Promise.resolve({ items: [
                { key: "dup-1.pdf", duplicate: true },
                { key: "2401.00001", duplicate: true },
                { key: "paper-b.pdf", duplicate: false },
              ] });
            }
            return Promise.resolve({ items: [] });
          },
          importStart: (b) => {
            if (ELS["#import-mask"].hidden !== true) events.callsWhileOpen++;
            apiCalls.start.push(b);
            if (apiMode === "fail") {
              const e = new Error("database is locked"); e.status = 500;
              return Promise.reject(e);
            }
            return Promise.resolve({ job_id: "job-1", count: 2, two_phase: true, deduped: false });
          },
        };
        const clickEv = (label) => ({ target: { closest: () => ({ dataset: { x: label } }) } });
        const resetScene = (staged, arxiv) => {
          ELS["#import-mask"].hidden = false;
          ELS["#imp-arxiv"].value = arxiv || "";
          impState.phase = "ready"; impState.staged = staged.slice(); impState.failed = [];
          impState.busy = false; impState.reuse = false;
          apiCalls.check.length = 0; apiCalls.start.length = 0;
          events.toasts.length = 0; events.polls = 0; events.watch.length = 0; events.asks.length = 0;
        };
    """)
    block = _extract_block()
    suffix = textwrap.dedent("""
        (async () => {
          const out = {};
          const handler = document._click[document._click.length - 1];
          if (!handler) { console.log(JSON.stringify({ error: "no click handler" })); return; }
    """) + textwrap.dedent(extra_js) + textwrap.dedent("""
          console.log(JSON.stringify(out));
        })();
    """)
    return prefix + "\n" + block + "\n" + suffix


def _run_node(tmp_path, harness: str) -> dict:
    script = tmp_path / "import_ux_test.js"
    script.write_text(harness, encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"node 失败：{proc.stderr[:1200]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端点击逻辑（本机没有）")
def test_node_click_closes_window_synchronously(tmp_path):
    harness = _harness("""
      // 场景 A：正常提交 —— 点击返回那一刻窗口必须已经关了，且网络请求数 = 0
      resetScene(["paper-a.pdf"], "2401.00001");
      const mask = ELS["#import-mask"];
      const p = handler(clickEv("ok"));           // 只跑同步段（异步段在微任务里）
      out.closedSynchronously = mask.hidden === true;
      out.resetSynchronously = events.resets >= 1;
      out.clickToast = events.toasts[0] && events.toasts[0].m;
      out.notStartedAtClose = apiCalls.start.length === 0;
      await p;
      out.checkCalls = apiCalls.check.length;
      out.startCalls = apiCalls.start.length;
      out.startPayload = apiCalls.start[0] || null;
      out.startToast = (events.toasts.find((t) => /已开始入库/.test(t.m)) || {}).m || "";
      out.taskPoll = events.polls;
      out.watch = events.watch.length;
      out.windowStillClosed = mask.hidden === true;
      out.callsWhileOpen = events.callsWhileOpen;   // 任何网络调用发起时窗口必须已经关了

      // 场景 B：重复项默认自动跳过（无阻塞 modal，只提交非重复项）
      apiMode = "dup";
      resetScene(["dup-1.pdf", "paper-b.pdf"], "2401.00001");
      await handler(clickEv("ok"));
      out.dupToast = (events.toasts.find((t) => /已自动跳过/.test(t.m)) || {}).m || "";
      out.dupStartPayload = apiCalls.start[0] || null;
      out.askModalCalls = events.asks.length;      // 默认关 → 0

      // 场景 C：提交失败 → toast(失败) + 列表内「重新打开导入」入口；点它恢复 staged
      apiMode = "fail";
      resetScene(["paper-a.pdf"], "2401.00001");
      await handler(clickEv("ok"));
      out.failToast = (events.toasts.find((t) => !t.ok) || {}).m || "";
      out.failStartCalls = apiCalls.start.length;
      const box = nodes.box;
      out.failBox = !!box && /重新打开导入/.test(String(box.innerHTML));
      out.failBoxReason = box ? /database is locked/.test(String(box.innerHTML)) : false;
      const link = box && box.links["#pur-import-reopen"];
      out.hasReopenLink = !!(link && typeof link.onclick === "function");
      if (link) link.onclick({ preventDefault() {} });
      out.reopened = ELS["#import-mask"].hidden === false;
      out.restoredStaged = JSON.stringify(impState.staged);
      out.reuseFlag = impState.reuse === true;
      out.reopenStatus = events.status[events.status.length - 1] || "";
    """)
    out = _run_node(tmp_path, harness)
    assert out["closedSynchronously"] is True, "点击返回时窗口应已关闭（关窗必须同步）"
    assert out["resetSynchronously"] is True, "关窗时必须同步 resetImportUi"
    assert out["notStartedAtClose"] is True, "关窗同步段结束时 importStart 不应已发出（提交在 await 之后）"
    assert out["callsWhileOpen"] == 0, (
        f"有 {out['callsWhileOpen']} 次网络调用发生在窗口可见时（关窗必须早于任何网络调用）")
    assert out["clickToast"] == "已提交，导入在后台进行（右上角任务条可查看/撤销）"
    assert out["checkCalls"] == 1 and out["startCalls"] == 1, \
        f"应只做一次预检 + 一次提交，实测 check={out['checkCalls']} start={out['startCalls']}"
    assert out["startPayload"]["staged"] == ["paper-a.pdf"]
    assert out["startPayload"]["arxiv"] == ["2401.00001"]
    assert "已开始入库" in out["startToast"]
    assert out["taskPoll"] == 1, "提交成功后应立即刷新任务条"
    assert out["watch"] == 1, "提交成功后应 watchImportJob 接管结束报告"
    assert out["windowStillClosed"] is True
    # 去重：默认自动跳过，不弹 modal；只有非重复项被提交
    assert "已自动跳过" in out["dupToast"], f"重复项应 toast 自动跳过，实测 {out['dupToast']!r}"
    assert out["askModalCalls"] == 0, "默认不应弹阻塞式重复 modal"
    assert out["dupStartPayload"]["staged"] == ["paper-b.pdf"], \
        f"只应提交非重复项，实测 {out['dupStartPayload']['staged']}"
    assert out["dupStartPayload"]["arxiv"] == []
    # 失败：可见可恢复
    assert "导入提交失败" in out["failToast"] and "database is locked" in out["failToast"]
    assert out["failStartCalls"] == 1
    assert out["failBox"] is True, "失败后应有含「重新打开导入」的列表内入口"
    assert out["failBoxReason"] is True, "失败原因要写进入口所在面板"
    assert out["hasReopenLink"] is True
    assert out["reopened"] is True, "点「重新打开导入」应重新打开对话框"
    assert out["restoredStaged"] == '["paper-a.pdf"]', f"应复用上次 staged，实测 {out['restoredStaged']}"
    assert out["reuseFlag"] is True, "复用 staging 时要打 reuse 标记"
    assert "已恢复上次选择" in out["reopenStatus"]
