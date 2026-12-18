"""第四十八轮 P2-B：**实时翻译提速**的回归测试（首屏优先 / 批计划 / 预取 / 增量块 / 后台术语表）。

对应 task-28 的验收项。分两批：
  · **本文件当前已实现的是前端一半**（第一阶段随前端改动一起落地）：
    ① `txPlanBatches()` 把"待翻块"拆成 paint(1 最短) → screen(≤7) → rest(每批 5)，
       三段互斥且并集 == 去重后的 todo（不丢块、不重复请求）；
    ② 页级预取：空闲 800ms、下一页 + 当前页剩余块、低优先级、`docGen:page` 去重、翻页/换文档取消、开关；
    ③ `api.js` 翻译请求的 180s 超时 + 外部取消（`signal`）；`translateBlocks` 真的把 `indices` 发出去；
    ④ 前端接线静态断言（开关/探针/`txMergeBlocks` 防空译文覆盖）。
  · **第二阶段补（后端 `translate_blocks` 真增量 + 半页 sidecar + doc_terms 后台化）**：
    增量块只调指定块、半页侧车合并/重入幂等、doc_terms 后台不阻塞等，见文件末尾 `TODO(P2-B backend)` 段。

测试对象是"编排"而不是模型能力：不联网、不读真库、不写用户数据。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
IDX = ROOT / "web/js/reader/index.js"
API = ROOT / "web/js/api.js"
NODE = shutil.which("node")


# ---------------------------------------------------------------------------
# 抽取 index.js 的 TX_FIRSTSCREEN_BLOCK 段（首屏优先 + 预取，纯函数/状态）
# ---------------------------------------------------------------------------

def _extract_tx_block() -> str:
    src = IDX.read_text(encoding="utf-8")
    m = re.search(r"// >>> TX_FIRSTSCREEN_BLOCK >>>(.*?)// <<< TX_FIRSTSCREEN_BLOCK <<<", src, re.S)
    assert m, "index.js 里找不到 TX_FIRSTSCREEN_BLOCK 标记（首屏优先/预取代码段）"
    return m.group(1)


def _tx_harness(extra_js: str) -> str:
    """把代码段放进 node 沙箱：stub 掉 DOM/网络/定时器后跑断言脚本。"""
    block = _extract_tx_block()
    prefix = textwrap.dedent("""
        const st = { docId: "d1", page: 3, pages: 10, docGen: 1, txPrefetch: true, trans: new Map() };
        const translating = new Set();
        const calls = [];
        const timers = new Map();
        let nextId = 1;
        const setTimeout = (fn, ms) => { const id = nextId++; timers.set(id, {fn, ms}); return id; };
        const clearTimeout = (id) => { timers.delete(id); };
        const api = { translate: (docId, page, target, opts) => {
          calls.push({ docId, page, target, opts: JSON.parse(JSON.stringify(opts || {})) });
          return Promise.resolve({ blocks: [{ block_id: "b0", target: "译" }], stats: {}, complete: true });
        } };
        let resumed = 0;
        const pageNeedsTranslation = (pg) => pg === 3;
        const translatePage = () => { resumed += 1; return Promise.resolve(); };
        const fire = () => { for (const [id, t] of Array.from(timers)) { timers.delete(id); t.fn(); } };
    """)
    return prefix + block + textwrap.dedent(extra_js)


def _run_node(tmp_path: Path, harness: str, name: str = "tx_test.js") -> dict:
    script = tmp_path / name
    script.write_text(harness, encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"node 失败：{proc.stderr[:800]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# ① 首屏批计划：paint(1 最短) → screen(首屏其余) → rest(每批 5)，互斥且覆盖
# ---------------------------------------------------------------------------

@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端批计划逻辑（本机没有）")
def test_tx_plan_paint_then_single_rest(tmp_path):
    """R1 修复的关键不变量：**wave 数 == ceil(n/4)**，且 rest 只发**一次**（不许批间屏障放大方差）。"""
    harness = _tx_harness("""
        const out = {};
        const blocks = [
          { block_id: "b0", text: "A fairly long body paragraph with quite a few words in it", role: "body" },
          { block_id: "b1", text: "Short heading", role: "heading" },
          { block_id: "b2", text: "Another moderately long body text for the plan test", role: "body" },
          { block_id: "b3", text: "Tiny", role: "heading" },
          { block_id: "b4", text: "x".repeat(400), role: "body" },
          { block_id: "b5", text: "Medium text here", role: "body" },
          { block_id: "b6", text: "y".repeat(300), role: "body" },
          { block_id: "b7", text: "Short", role: "heading" },
          { block_id: "b8", text: "z".repeat(500), role: "body" },
          { block_id: "b9", text: "Tail block", role: "body" },
          { block_id: "b10", text: "Tail 2", role: "body" }
        ];
        const todo = [0,1,2,3,4,5,6,7,8,9,10];
        const plan = txPlanBatches(blocks, todo);
        out.paintLen = plan.paint.length;
        out.restBatches = plan.rest.length;
        out.restSizes = plan.rest.map(x => x.length);
        out.all = [...plan.paint, ...plan.rest.flat()].sort((a, b) => a - b);
        out.unionOk = JSON.stringify(out.all) === JSON.stringify(todo);
        out.noDup = new Set(out.all).size === todo.length;
        out.restBlocks = plan.rest.reduce((n, x) => n + x.length, 0);
        out.waves = (plan.paint.length ? 1 : 0) + Math.ceil(out.restBlocks / 4);
        out.wavesExpected = Math.ceil(todo.length / 4);
        out.requests = (plan.paint.length ? 1 : 0) + plan.rest.length;
        out.small = txPlanBatches(blocks, [0, 4]);
        out.smallUnion = JSON.stringify([...out.small.paint, ...out.small.rest.flat()]
          .sort((a, b) => a - b)) === "[0,4]";
        out.smallRestBlocks = out.small.rest.reduce((n, x) => n + x.length, 0);
        out.smallWaves = (out.small.paint.length ? 1 : 0) + Math.ceil(out.smallRestBlocks / 4);
        out.dedup = txPlanBatches(blocks, [2, 2, -1, 99, 3]).total;
        out.empty = txPlanBatches(blocks, []).total;
        // 对所有 n 验两个不变量：wave 数 == ceil(n/4)；rest 恰好 1 批
        out.violations = [];
        for (let n = 1; n <= 60; n++) {
          const bs = [];
          for (let i = 0; i < n; i++) bs.push({ block_id: "x" + i, text: "word ".repeat(6 + (i % 5)), role: "body" });
          const td = Array.from({ length: n }, (_, i) => i);
          const pl = txPlanBatches(bs, td);
          const rb = pl.rest.reduce((acc, x) => acc + x.length, 0);
          const w = (pl.paint.length ? 1 : 0) + Math.ceil(rb / 4);
          const want = Math.ceil(n / 4);
          if (w !== want) out.violations.push({ n, w, want, kind: "wave" });
          if (pl.rest.length > 1) out.violations.push({ n, rest: pl.rest.length, kind: "barrier" });
          if ((pl.paint.length ? 1 : 0) + pl.rest.length > 2) out.violations.push({ n, kind: "requests" });
        }
        console.log(JSON.stringify(out));
    """)
    out = _run_node(tmp_path, harness)
    assert out["paintLen"] == 4, f"首帧应发满并发档 4 块，实测 {out['paintLen']}"
    assert out["restBatches"] == 1, f"rest 必须**一次**发完（否则批间屏障放大方差），实测 {out['restBatches']} 批"
    assert out["restSizes"] == [7]
    assert out["unionOk"] is True, "paint+rest 的并集必须等于 todo（不丢块）"
    assert out["noDup"] is True, "两段之间不能有重复块"
    assert out["requests"] == 2, f"只允许 2 个请求（paint + rest），实测 {out['requests']}"
    assert out["waves"] == out["wavesExpected"], \
        f"wave 数必须等于 ceil(n/4)：{out['waves']} vs {out['wavesExpected']}"
    assert out["violations"] == [], f"n=1..60 存在不变量违例：{out['violations'][:5]}"
    assert out["smallUnion"] is True and out["smallWaves"] == 1
    assert out["dedup"] == 2, "重复/越界下标必须先归一化（去重、丢越界）"
    assert out["empty"] == 0


@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端批计划逻辑（本机没有）")
def test_tx_paint_prefers_translatable_blocks(tmp_path):
    """R2：paint 必须优先挑"最可能被服务端翻译"的块（跳过块/公式/元信息只当兜底名额）。"""
    harness = _tx_harness("""
        const out = {};
        const blocks = [
          { block_id: "b0", text: "42", role: "body" },                        // 纯数字 → 会被跳过
          { block_id: "b1", text: "9.732", role: "junk" },                     // junk
          { block_id: "b2", text: "p. 4", role: "contact" },                   // 联系方式 → 跳过
          { block_id: "b3", text: "A real body paragraph with words and meaning.", role: "body" },
          { block_id: "b4", text: "II. METHOD AND SYSTEM DESIGN", role: "heading" },
          { block_id: "b5", text: "Another real body paragraph for the readers.", role: "body" },
          { block_id: "b6", text: "TABLE I: x = y + z = 1 = 2 = 3", role: "table" },  // 表格 → 跳过
          { block_id: "b7", text: "Conclusions and discussion of results.", role: "body" },
          { block_id: "b8", text: "tail one", role: "body" }
        ];
        const todo = [0,1,2,3,4,5,6,7,8];
        out.likely = blocks.map(b => txLikelyTranslatable(b));
        const plan = txPlanBatches(blocks, todo);
        out.paint = plan.paint;
        out.paintLikely = plan.paint.map(i => txLikelyTranslatable(blocks[i]));
        console.log(JSON.stringify(out));
    """)
    out = _run_node(tmp_path, harness)
    assert out["likely"] == [False, False, False, True, True, True, False, True, True], out["likely"]
    assert all(out["paintLikely"]), f"paint 里混进了'会被跳过'的块：{out['paint']} → {out['paintLikely']}"
    assert 0 not in out["paint"] and 2 not in out["paint"] and 6 not in out["paint"]


# ---------------------------------------------------------------------------
# ② 页级预取：800ms / 下一页 + 当前页剩余块 / 去重 / 翻页取消 / 换文档取消 / 开关
# ---------------------------------------------------------------------------

@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端预取逻辑（本机没有）")
def test_tx_prefetch_delay_dedupe_cancel(tmp_path):
    harness = _tx_harness("""
        const out = {};
        // 1) 排上但**不立刻**发请求（等 800ms 空闲）
        scheduleTxPrefetch(3);
        out.noImmediate = calls.length === 0;
        out.delayMs = TX_PREFETCH_DELAY;
        out.pending = txPrefetchState().pending;
        fire();
        out.afterFire = calls.length;                        // 1 次：下一页整页
        out.nextPage = calls[0] && calls[0].page;            // 4
        out.priorityLow = calls[0] && calls[0].opts.priority === "low";
        out.resumed = resumed;                               // 当前页剩余块 → translatePage 1 次
        // 2) 同 docGen:page 再排 => 去重，不再发
        scheduleTxPrefetch(3); fire();
        out.dedup = calls.length;                            // 仍 1
        // 3) 翻页取消：排上后翻到别的页 => 到点丢弃
        st.page = 5; st.trans.clear();
        scheduleTxPrefetch(5);
        st.page = 6;
        const n0 = calls.length; fire();
        out.cancelByPage = calls.length - n0;                // 0
        // 4) 换文档取消：排上后 docGen 变 => 到点丢弃
        st.page = 6; st.docGen = 2; st.trans.clear();
        scheduleTxPrefetch(6);
        st.docGen = 3;
        const n1 = calls.length; fire();
        out.cancelByDoc = calls.length - n1;                 // 0
        // 5) 开关关闭 => 连定时器都不排
        st.txPrefetch = false;
        scheduleTxPrefetch(7);
        out.offTimer = timers.size;                          // 0
        // 6) 已有下一页译文 => 不重复预取
        cancelTxPrefetch(); _txPrefetch.seen.clear(); _txPrefetch.last = { page: 0, docGen: 0 };
        st.txPrefetch = true; st.docGen = 4; st.page = 1; st.trans.clear();
        st.trans.set(2, { blocks: [{ block_id: "b0", target: "已有译文" }] });
        scheduleTxPrefetch(1); fire();
        out.skipCached = calls.length;                       // 仍 1（上一轮共 1 次）
        // 7) 换文档后 seen 清空 => 新文档同页码能重新预取
        st.trans.clear(); st.page = 2; st.docGen = 5;
        scheduleTxPrefetch(2); fire();
        out.afterClear = calls.length;                       // 2
        console.log(JSON.stringify(out));
    """)
    out = _run_node(tmp_path, harness)
    assert out["delayMs"] == 800, "空闲预取延迟必须是 800ms（与图内文字预取同节奏）"
    assert out["noImmediate"] is True
    assert out["pending"] is True
    assert out["afterFire"] == 1, "到点后应只发一次预取"
    assert out["nextPage"] == 4, "预取目标必须是下一页（page+1）"
    assert out["priorityLow"] is True, "预取必须是低优先级（priority=low）"
    assert out["resumed"] == 1, "当前页还有剩余块时应触发一次补全（translatePage）"
    assert out["dedup"] == 1, "同一 docGen+page 不应重复预取"
    assert out["cancelByPage"] == 0, "翻页后必须取消（不向新页发旧页的预取）"
    assert out["cancelByDoc"] == 0, "换文档后必须取消"
    assert out["offTimer"] == 0, "st.txPrefetch=false 时不应排定时器"
    assert out["skipCached"] == 1, "下一页已有译文时不应重复预取"
    assert out["afterClear"] == 2, "换文档清空去重键后，新文档同页码应能重新预取"


# ---------------------------------------------------------------------------
# ③ api.js：翻译超时 180s + 外部取消 + indices 真发出
# ---------------------------------------------------------------------------

def test_api_translate_timeout_cancel_and_indices():
    api = API.read_text(encoding="utf-8")
    # 冷页实测 37–67 s：30 s 默认超时会让客户端先 abort、服务端继续跑 → 前端重试再发整页
    assert "opts.timeoutMs ?? 180000" in api, "翻译请求超时必须放宽到 180s（且可覆盖）"
    assert "signal: opts.signal || null" in api, "翻译请求必须支持外部取消（翻页/换文档）"
    assert "err.canceled = true" in api, "外部取消必须与超时区分（重试逻辑据此不重发）"
    assert "addEventListener(\"abort\"" in api, "外部 signal 必须桥接到内部 AbortController"
    # translateBlocks 必须真的把 indices / priority 发出去（旧实现服务端忽略 indices，
    # P2-B 后端会尊重它；前端这一侧先保证"发对了"）
    i = api.find("translateBlocks:")
    assert i >= 0, "找不到 translateBlocks 定义"
    body = api[i:i + 600]
    assert "indices" in body and "body: {" in body, "translateBlocks 必须把 indices 放进请求体"
    assert "priority" in body, "translateBlocks 必须带 priority（首屏 high / 预取 low）"


# ---------------------------------------------------------------------------
# ④ 前端接线静态断言（开关 / 探针 / 空译文保护）
# ---------------------------------------------------------------------------

def test_frontend_wiring_and_merge_guard():
    idx = IDX.read_text(encoding="utf-8")
    assert "zjnote.reader.txPrefetch" in idx, "缺正文预取开关的持久化键"
    assert "_tp === null ? true" in idx, "正文预取缺省必须是**开**"
    assert "window.__zjnoteSetTxPrefetch" in idx, "缺可调用的开关（设置页/控制台）"
    assert "window.__zjnoteTxPrefetch" in idx, "缺探针（门禁/排障）"
    assert "function txMergeBlocks" in idx, "缺 txMergeBlocks：半页 sidecar 的空 target 占位会盖掉已渲染中文"
    assert "String(b.target || \"\").trim() || b.skipped || b.skip_reason" in idx, \
        "txMergeBlocks 必须只并入「有译文 / 明确跳过」的条目"
    # 换文档/翻页必须取消预取
    assert "cancelTxPrefetch();\n    _txPrefetch.seen.clear();" in idx, "换文档必须取消并清空去重键"
    assert "_txPrefetch.last.page !== st.page" in idx, "翻页必须取消上一页排着的预取"
    # 首屏批次必须真的按 plan 发（paint/screen/rest 三段）
    assert "if (plan.paint.length) batches.push({ idx: plan.paint, priority: \"high\" });" in idx
    assert "plan.screen" not in idx, "R1 修复后不再有 screen 批（批间屏障会放大方差）"
    assert "for (const b of plan.rest) batches.push({ idx: b, priority: \"normal\" });" in idx


# ===========================================================================
# 后端（P2-B 第二阶段）：真增量块 / 半页 sidecar / doc_terms 后台化
# ===========================================================================
from zjnote.config import Settings  # noqa: E402  (仅类型提示，不参与运行)

DOC_A = "optical-interconnect/2024-chen-cpo-engine"
DOC_B = "model-perf/2024-chen-moe-engine"

# 一页 6 块：标题 / 正文 / 小标题 / junk / 正文 / 过短（会跳过）
BLOCKS = [
    {"block_id": "b0", "role": "title", "text": "Co-Packaged Optics Engine for Switches",
     "line_from": 0, "line_to": 0, "char_start": 0, "char_end": 10,
     "rect": [0, 0, 1, 1]},
    {"block_id": "b1", "role": "body", "text": "This is the first body paragraph with real words.",
     "line_from": 1, "line_to": 1, "char_start": 10, "char_end": 20, "rect": [0, 0, 1, 1]},
    {"block_id": "b2", "role": "heading", "text": "II. METHOD AND SYSTEM DESIGN",
     "line_from": 2, "line_to": 2, "char_start": 20, "char_end": 30, "rect": [0, 0, 1, 1]},
    {"block_id": "b3", "role": "junk", "text": "9.732", "line_from": 3, "line_to": 3,
     "char_start": 30, "char_end": 35, "rect": [0, 0, 1, 1]},
    {"block_id": "b4", "role": "body", "text": "Another body paragraph that also has words.",
     "line_from": 4, "line_to": 4, "char_start": 35, "char_end": 45, "rect": [0, 0, 1, 1]},
    {"block_id": "b5", "role": "body", "text": "42", "line_from": 5, "line_to": 5,
     "char_start": 45, "char_end": 48, "rect": [0, 0, 1, 1]},
]


def _fake_layout(monkeypatch):
    """把 `layout.page_blocks` 打桩成一页固定块（不读 PDF、不写缓存）。"""
    from zjnote.reading import layout as L

    def _pb(*_a, **_kw):
        return {"blocks": [dict(b) for b in BLOCKS], "width": 612, "height": 792, "pages": 1}

    monkeypatch.setattr(L, "page_blocks", _pb)


def _reset_docterms(monkeypatch, *docs):
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr
    monkeypatch.setattr(dt, "_ASYNC_JOBS", {}, raising=False)
    for d in docs:
        tr._TERMS_TRIED.discard(d)
        tr._TERMS_FAILS.pop(d, None)


class _BuildLLM:
    """假 provider：**只有术语建模调用**慢（0.8 s），块翻译立刻返回——用来证明"第一页不再等建模"。"""

    def __init__(self):
        self.build_calls = 0
        self.other_calls = 0

    def chat(self, task, messages, **kw):
        from tests.conftest import FakeResult
        blob = str(messages)
        if "术语管理员" in blob:
            self.build_calls += 1
            time.sleep(0.8)
            return FakeResult('{"terms":[{"en":"co-packaged optics","zh":"共封装光学",'
                              '"note":"把光引擎与交换芯片封装在一起"}]}')
        self.other_calls += 1
        return FakeResult("中文译文")

    def close(self):
        pass


import time  # noqa: E402  (上面的假 provider 用它)


def test_translate_blocks_only_requested_blocks(settings, monkeypatch):
    """真增量：只对 `indices` 里的块调 LLM；其余块只分类 + 侧车回填，不花模型钱。"""
    from tests.conftest import FakeLLM

    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False       # 本用例只验"块增量"，关掉术语表干扰
    _fake_layout(monkeypatch)
    fake = FakeLLM({"translate": "中文译文"})
    res = tr.translate_blocks(settings, fake, DOC_A, 1, [1], terms_wait=True)
    assert len(fake.calls) == 1, f"只请求 1 个块，却调了 {len(fake.calls)} 次模型"
    assert len(res["blocks"]) == len(BLOCKS), "返回必须与整页 blocks 对齐"
    assert res["blocks"][1]["target"] == "中文译文"
    assert res["blocks"][0]["target"] == "", "未请求的块不该有译文"
    assert res["blocks"][0].get("pending") is True
    assert res["blocks"][3].get("skipped") and res["blocks"][3]["skip_reason"] == "junk"
    assert res["blocks"][5].get("skipped"), "纯数字/过短块应判跳过"
    assert res["complete"] is False and res["partial"] is True
    assert set(res["pending_ids"]) == {"b0", "b2", "b4"}, res["pending_ids"]
    assert res["requested"] == [1]


class _ConcLLM:
    """记录"同一时刻有几个块在翻"——防止 `translate_blocks` 退化成串行（实测踩过：2.7× 变慢）。"""

    def __init__(self, sleep_s: float = 0.15):
        self.lock = threading.Lock()
        self.now = 0
        self.peak = 0
        self.calls = 0
        self.sleep_s = sleep_s

    def chat(self, task, messages, **kw):
        from tests.conftest import FakeResult
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            self.calls += 1
        try:
            time.sleep(self.sleep_s)
            return FakeResult("并发译文")
        finally:
            with self.lock:
                self.now -= 1

    def close(self):
        pass


def test_translate_blocks_runs_concurrently(settings, monkeypatch):
    """增量块翻译必须**并发**（与整页路径同并发档）：串行会把"逐块增量"的收益吃掉。"""
    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False
    settings.translate["concurrency"] = 4
    _fake_layout(monkeypatch)
    llm = _ConcLLM(0.15)
    t0 = time.monotonic()
    res = tr.translate_blocks(settings, llm, DOC_A, 1, [0, 1, 2, 4], terms_wait=True)
    elapsed = time.monotonic() - t0
    assert llm.calls == 4
    assert llm.peak >= 2, f"块翻译仍是串行（peak={llm.peak}）"
    assert elapsed < 0.15 * 4 * 0.8, f"并发没生效：4 块 × 0.15 s 用了 {elapsed * 1000:.0f} ms"
    assert res["complete"] is True


def test_half_page_sidecar_merge_and_complete(settings, monkeypatch):
    """半页 sidecar：分批合并 → 全部该译块有译文才 `complete:true`；重入幂等。"""
    from tests.conftest import FakeLLM

    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False
    _fake_layout(monkeypatch)
    fake = FakeLLM({"translate": "中文译文"})

    r1 = tr.translate_blocks(settings, fake, DOC_A, 1, [0, 1], terms_wait=True)
    tr.write_sidecar(settings, DOC_A, 1, r1)
    d1 = json.loads(Path(tr.sidecar_path(settings, DOC_A, 1)).read_text(encoding="utf-8"))
    assert d1["complete"] is False, "只翻了一半不能标 complete"
    assert d1["partial"] is True
    assert set(d1["pending_ids"]) == {"b2", "b4"}
    # 侧车里的块要覆盖整页（对齐 layout 下标），未翻块带 pending
    assert len(d1["blocks"]) == len(BLOCKS)
    assert [b.get("block_id") for b in d1["blocks"]][:2] == ["b0", "b1"]
    assert d1["blocks"][2].get("pending") is True

    r2 = tr.translate_blocks(settings, fake, DOC_A, 1, [2, 4], terms_wait=True)
    # 没请求的 b0/b1 要从侧车把译文回填（不能因为"本轮没翻"就变空）
    assert r2["blocks"][0]["target"] == "中文译文"
    assert r2["blocks"][1]["target"] == "中文译文"
    assert r2["complete"] is True, "该译块都齐了，必须 complete:true"
    tr.write_sidecar(settings, DOC_A, 1, r2)
    d2 = json.loads(Path(tr.sidecar_path(settings, DOC_A, 1)).read_text(encoding="utf-8"))
    assert d2["complete"] is True and d2["partial"] is False
    assert d2["pending_ids"] == []

    # 重入：同一批再请求一次 —— 结果逐块相同、complete 不变（真 LLM 下还会命中内容缓存）
    n_before = len(fake.calls)
    r3 = tr.translate_blocks(settings, fake, DOC_A, 1, [2, 4], terms_wait=True)
    tr.write_sidecar(settings, DOC_A, 1, r3)
    d3 = json.loads(Path(tr.sidecar_path(settings, DOC_A, 1)).read_text(encoding="utf-8"))
    assert {b["block_id"]: b.get("target") for b in d3["blocks"]} == \
           {b["block_id"]: b.get("target") for b in d2["blocks"]}, "重入必须逐块等价"
    assert d3["complete"] is True
    assert len(fake.calls) - n_before == 2, "重入只该重翻请求的 2 块（不含已完成的）"


def test_out_of_order_batches_converge(settings, monkeypatch):
    """乱序分批（[2]→[0]→[1,4]）与顺序分批（[0,1,2,4]）最终**逐块 target 相同**。"""
    from tests.conftest import FakeLLM

    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False
    _fake_layout(monkeypatch)

    def run(doc_id, batches):
        fake = FakeLLM({"translate": "同一份译文"})
        for idx in batches:
            r = tr.translate_blocks(settings, fake, doc_id, 1, idx, terms_wait=True)
            tr.write_sidecar(settings, doc_id, 1, r)
        d = json.loads(Path(tr.sidecar_path(settings, doc_id, 1)).read_text(encoding="utf-8"))
        return {b["block_id"]: b.get("target") for b in d["blocks"]}

    a = run(DOC_A, [[0, 1, 2, 4]])
    b = run(DOC_B, [[2], [0], [1, 4]])
    for k in ("b0", "b1", "b2", "b4"):
        assert a[k] == b[k], f"乱序分批在 {k} 上发散：{a[k]!r} vs {b[k]!r}"


def test_write_sidecar_complete_contract(settings, monkeypatch):
    """`complete/pending_ids` 由文件内容重算（不信任请求参数），旧读字段仍在。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    payload = {
        "doc_id": DOC_A, "page": 2, "target": "zh",
        "blocks": [
            {"block_id": "b0", "source": "A", "target": "", "pending": True, "role": "body"},
            {"block_id": "b1", "source": "B", "target": "译", "role": "body"},
            {"block_id": "b2", "source": "C", "target": "", "skipped": True,
             "skip_reason": "meta", "role": "affiliation"},
        ],
        "stats": {},
        "complete": True,                       # **故意撒谎**：必须被重算覆盖
        "pending_ids": [],
    }
    tr.write_sidecar(settings, DOC_A, 2, payload)
    d = json.loads(Path(tr.sidecar_path(settings, DOC_A, 2)).read_text(encoding="utf-8"))
    assert d["complete"] is False, "请求说 complete=True 也不能信"
    assert d["pending_ids"] == ["b0"]
    assert d["partial"] is True
    assert "blocks" in d and "stats" in d, "旧读路径的字段必须保留"


def test_doc_terms_background_does_not_block_first_page(settings, monkeypatch):
    """**doc_terms 移出热路径**：`terms_wait=False` 时第一页不等建模；同篇单飞只建一次。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = True
    settings.translate["doc_terms_async"] = True
    _reset_docterms(monkeypatch, DOC_A)
    _fake_layout(monkeypatch)
    fake = _BuildLLM()

    t0 = time.monotonic()
    r1 = tr.translate_page(settings, fake, DOC_A, 1, terms_wait=False, make_llm=lambda: fake)
    dt_ms = (time.monotonic() - t0) * 1000.0
    assert dt_ms < 1500, f"第一页仍在同步等建模（{dt_ms:.0f} ms）"
    assert r1["terms_pending"] is True, "术语表还没建好，必须显式告诉调用方"
    assert r1["explain_ver"] == 0
    assert all(b.get("target") for b in r1["blocks"] if not b.get("skipped")), \
        "正文必须先译出来（用领域表），不能因为术语表在后台就空着"
    # 单飞：建模还在跑时再来一页，不重复派任务
    r2 = tr.translate_page(settings, fake, DOC_A, 1, terms_wait=False, make_llm=lambda: fake)
    assert r2["terms_pending"] is True
    assert fake.build_calls <= 1, f"同篇单飞失败：建模被派了 {fake.build_calls} 次"
    # 后台建完之后：状态 ready、能读到术语表
    deadline = time.time() + 8
    while time.time() < deadline and dt.build_status(settings, DOC_A)["state"] != "ready":
        time.sleep(0.1)
    st = dt.build_status(settings, DOC_A)
    assert st["state"] == "ready", st
    assert st["count"] >= 1
    assert fake.build_calls == 1
    # 后续页（表已就绪）不再 pending，且术语注入生效
    r3 = tr.translate_page(settings, fake, DOC_A, 1, terms_wait=False, make_llm=lambda: fake)
    assert r3["terms_pending"] is False


def test_doc_terms_sync_still_default(settings, monkeypatch):
    """`terms_wait=True`（批量/导入默认）保持旧行为：同步建模后才翻。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = True
    _reset_docterms(monkeypatch, DOC_B)
    _fake_layout(monkeypatch)
    fake = _BuildLLM()
    t0 = time.monotonic()
    r = tr.translate_page(settings, fake, DOC_B, 1, terms_wait=True, make_llm=lambda: fake)
    dt_ms = (time.monotonic() - t0) * 1000.0
    assert fake.build_calls == 1, "同步档必须建模"
    assert dt_ms >= 700, f"同步档本该等建模（实测 {dt_ms:.0f} ms）"
    assert r["terms_pending"] is False
    assert dt.build_status(settings, DOC_B)["state"] == "ready"


def test_blocks_endpoint_passes_indices_and_async_terms(settings, monkeypatch):
    """端点接线：`indices` 真透传、走 `terms_wait=False`（后台术语表）、返回半页字段。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    seen = {}

    def _fake_tb(settings_, llm, doc_id, page, indices, **kw):
        seen.update({"doc_id": doc_id, "page": page, "indices": list(indices),
                     "terms_wait": kw.get("terms_wait"),
                     "first_n": kw.get("first_n"),
                     "make_llm": callable(kw.get("make_llm"))})
        return {"doc_id": doc_id, "page": page, "blocks": [], "stats": {"blocks": 0},
                "complete": False, "partial": True, "pending_ids": [], "requested": [],
                "terms_pending": True, "terms_sig": "", "explain_ver": 0}

    monkeypatch.setattr(tr, "translate_blocks", _fake_tb)
    monkeypatch.setattr(tr, "write_sidecar", lambda *a, **k: None)
    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/doc/translate/blocks",
                    json={"doc_id": DOC_A, "page": 3, "indices": [1, 2], "target": "zh",
                          "priority": "high"})
    assert r.status_code == 200, r.text[:300]
    assert seen["indices"] == [1, 2], "服务端必须尊重 indices（旧实现是接受但忽略）"
    assert seen["terms_wait"] is False, "交互路径不许同步等术语表"
    assert seen["make_llm"] is True, "后台建模需要 LLM 工厂（不能复用请求里的 llm）"
    assert "complete" in r.json() and "terms_pending" in r.json()
    # /doc/translate 的 first_n（预取"只翻首屏前 N 块"）也必须透传
    r2 = client.post("/api/v1/doc/translate",
                     json={"doc_id": DOC_A, "page": 3, "target": "zh", "first_n": 8})
    assert r2.status_code == 200, r2.text[:300]
    assert seen["first_n"] == 8
    assert seen["terms_wait"] is False
    # 术语表状态端点
    r3 = client.get(f"/api/v1/doc/terms/status?doc_id={DOC_A}")
    assert r3.status_code == 200, r3.text[:300]
    assert r3.json()["state"] in ("ready", "building", "failed", "missing", "skipped")
