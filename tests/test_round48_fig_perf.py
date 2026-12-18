"""第四十八轮 P2-C：**图内文字提速**的回归测试（并发 / 预取 / 两段式 / 精度不降）。

覆盖 5 件事（对应 task-24 的验收项）：
  ① 阶段一"按区识别"**默认并发 3**、env 可关回串行、上限 4；
  ② 阶段二"按区翻译"也并发，且**结果顺序稳定**（按 region_id 升序，与完成顺序无关）；
  ③ `_llm_slot()` 把**本模块内**同时在飞的 LLM 调用钉在 4 个以内（OCR 与翻译共用）；
  ④ 两段式**首帧不等翻译**（translate=False 只返回识别结果、不发起翻译调用）；
  ⑤ 预取安全：本地 OCR（`source="ocr-only"`）的识别结果**不会被带 LLM 的请求复用**
     （识别精度只升不降）；前端预取的**去重 / 取消 / 800ms 延迟 / 开关**用 node 跑真代码段。

测试对象是"编排"而不是模型能力：VLM/翻译/mark_* 全部打桩（不联网、不读真库）。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
import threading
import time
from pathlib import Path

import pytest

DOC = "optical-interconnect/2024-chen-cpo-engine"
PAGE = 1
RECTS = [
    {"x0": 0.10, "y0": 0.08, "x1": 0.90, "y1": 0.28},
    {"x0": 0.10, "y0": 0.32, "x1": 0.90, "y1": 0.52},
    {"x0": 0.10, "y0": 0.56, "x1": 0.90, "y1": 0.76},
    {"x0": 0.10, "y0": 0.80, "x1": 0.90, "y1": 0.96},
]


# ---------------------------------------------------------------------------
# 打桩工具
# ---------------------------------------------------------------------------

class _Conc:
    """记录"同一时刻有多少个任务在跑"（并发上限断言用）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0
        self.n = 0
        self.tags: list[str] = []

    def enter(self, tag: str = "") -> None:
        with self._lock:
            self.now += 1
            self.n += 1
            self.peak = max(self.peak, self.now)
            self.tags.append(tag)

    def leave(self) -> None:
        with self._lock:
            self.now -= 1


def _texts_for(rid: int, n: int = 3, rect: dict | None = None,
               *, target: str | None = None) -> list[dict]:
    """造 n 条落在**该图区 rect 内部**的文本（否则 `_sanitize_regions` 会按"框跑到图区外"丢掉）。"""
    rect = rect or RECTS[rid % len(RECTS)]
    top = float(rect.get("y0") or 0.0)
    out = []
    for i in range(n):
        y = top + 0.01 + 0.012 * i
        out.append({
            "source": f"Label {rid}-{i}",
            "target": (target or ""),
            "box": [10, 10, 100, 20],
            "box_page": [0.12, y, 0.40, y + 0.008],
            "snap": "ocr",
        })
    return out


def _patch_page(monkeypatch, *, n_regions: int = 4, analyze=None, translate=None,
                sleep: float = 0.0):
    """把 figures 的版面/渲染/模型全部打桩，只留"并发编排"真实运行。"""
    from zjnote.reading import figures as F

    rects = RECTS[:n_regions]
    monkeypatch.setattr(F, "_page_figure_rects",
                        lambda s, d, p: [(i, dict(r)) for i, r in enumerate(rects)])
    monkeypatch.setattr(F, "_words_in_region", lambda *a, **k: [])
    # 派生标记（依赖真实 PDF 墨迹）在这里没有意义：打桩成 no-op
    monkeypatch.setattr(F, "mark_merged_texts", lambda *a, **k: 0)
    monkeypatch.setattr(F, "mark_empty_boxes", lambda *a, **k: 0)
    if analyze is not None:
        monkeypatch.setattr(F, "_analyze_region", analyze)
    if translate is not None:
        monkeypatch.setattr(F, "_translate_texts", translate)
    return F


def _fake_analyze(conc: _Conc, sleep: float = 0.05, n_texts: int = 3,
                  empty_idx: set[int] | frozenset[int] = frozenset(), *, crop: bool = False):
    """假的 `_analyze_region`：返回"已识别未翻译"的图区（记录并发）。

    `empty_idx`：这些区**本地 OCR 无字**（`texts=[]`、且**不写 `source`**）—— 真实实现
    （`_analyze_region` → `_ocr_only_items` 空）就是这个形状，正是 P6-1 旧判据
    `all(source=="ocr-only")` 漏判的场景。`crop=True` 时真调 `render.crop_png`
    （只在内存渲染、除非调用方要求落盘 —— 用于验证线程本地只读标志，P6-3）。
    """
    _empty = set(empty_idx)

    def fn(settings, llm, doc_id, page, idx, reg, *, target="zh", words=None,
           translate=False, force=False):
        conc.enter(f"r{idx}")
        try:
            if sleep:
                time.sleep(sleep)
            if crop:
                from zjnote.reading import render as _render
                _render.crop_png(settings, doc_id, page, reg, dpi=72)
            _texts = [] if idx in _empty else _texts_for(idx, n_texts, reg)
            # 与真实实现同口径：没有 LLM 时识别只能退到本地 OCR（`source="ocr-only"`），
            # 有 LLM 时是 VLM 结果（`_analyze_region` 不写 source 字段）；
            # **本地 OCR 没字时不写 source**（空 texts 区就是这个形状）。
            _body = {"region_id": f"r{idx}", "rect": dict(reg), "reason": "figure",
                     "crop_rect": {k: round(float(reg.get(k) or 0), 4)
                                   for k in ("x0", "y0", "x1", "y1")},
                     "texts": _texts, "stage": "recognized"}
            if llm is None and _texts:
                _body["source"] = "ocr-only"
            return _body
        finally:
            conc.leave()
    return fn


# ---------------------------------------------------------------------------
# ① 阶段一并发：默认 3 / 可关 / 上限 4 / 顺序稳定
# ---------------------------------------------------------------------------

def test_stage1_default_concurrency_is_3(settings, monkeypatch):
    from zjnote.reading import figures as F
    monkeypatch.delenv("ZJNOTE_FIG_CONCURRENCY", raising=False)
    assert F._fig_concurrency() == 3

    conc = _Conc()
    _patch_page(monkeypatch, n_regions=4,
                analyze=_fake_analyze(conc, sleep=0.15))
    t0 = time.time()
    out = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    ms = (time.time() - t0) * 1000
    assert conc.peak == 3, f"4 个图区、默认并发 3 ⇒ 峰值应为 3，实测 {conc.peak}"
    assert conc.n == 4
    # 串行需要 ≥4×150ms=600ms；并发 3 应显著更快（给宽裕余量，避免 CI 抖动误判）
    assert ms < 560, f"并发没生效：{ms:.0f}ms"
    assert [r["region_id"] for r in out["regions"]] == ["r0", "r1", "r2", "r3"]


def test_stage1_concurrency_env_off_and_clamp(settings, monkeypatch):
    from zjnote.reading import figures as F
    monkeypatch.setenv("ZJNOTE_FIG_CONCURRENCY", "0")
    assert F._fig_concurrency() == 0
    conc = _Conc()
    _patch_page(monkeypatch, n_regions=3, analyze=_fake_analyze(conc, sleep=0.03))
    F.analyze_page(settings, None, DOC, PAGE, translate=False)
    assert conc.peak == 1, "ZJNOTE_FIG_CONCURRENCY=0 必须退回串行"

    monkeypatch.setenv("ZJNOTE_FIG_CONCURRENCY", "9")
    assert F._fig_concurrency() == 4, "并发上限必须是 4"
    monkeypatch.setenv("ZJNOTE_FIG_CONCURRENCY", "-3")
    assert F._fig_concurrency() == 0


def test_stage1_order_is_stable_regardless_of_finish_order(settings, monkeypatch):
    """最慢的图区先派发、最后完成 —— 输出仍必须按 region_id 升序。"""
    from zjnote.reading import figures as F
    monkeypatch.delenv("ZJNOTE_FIG_CONCURRENCY", raising=False)

    def slow_first(settings, llm, doc_id, page, idx, reg, *, target="zh", words=None,
                   translate=False, force=False):
        time.sleep(0.20 if idx == 0 else 0.01)      # r0 最后完成
        return {"region_id": f"r{idx}", "rect": dict(reg), "crop_rect": dict(reg),
                "texts": _texts_for(idx, 1, reg), "stage": "recognized"}

    _patch_page(monkeypatch, n_regions=4, analyze=slow_first)
    out = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    assert [r["region_id"] for r in out["regions"]] == ["r0", "r1", "r2", "r3"]


def test_serial_and_concurrent_produce_same_region_order(settings, monkeypatch):
    """**串行与并发必须给出同一个 regions 顺序**（都按 region_id 升序）。

    现场（扩展 A/B 实测）：旧实现的串行分支按 `_page_figure_rects` 的**几何顺序**（y0,x0）回填，
    并发分支按 region_id 升序 —— 同一页开/关并发时侧车顺序会变（`ml.moe/2605.19945 p4`：
    串行 r1,r2,r0 / 并发 r0,r1,r2）。这条用"几何顺序与 idx 顺序故意相反"的版面固定住它。
    """
    from zjnote.reading import figures as F
    # 版面顺序 = 几何顺序（y0 递增），但 idx 故意是 2/0/1 ⇒ 几何顺序 ≠ region_id 顺序
    geo = [(2, RECTS[0]), (0, RECTS[1]), (1, RECTS[2])]
    monkeypatch.setattr(F, "_page_figure_rects", lambda s, d, p: [(i, dict(r)) for i, r in geo])
    monkeypatch.setattr(F, "_words_in_region", lambda *a, **k: [])
    monkeypatch.setattr(F, "mark_merged_texts", lambda *a, **k: 0)
    monkeypatch.setattr(F, "mark_empty_boxes", lambda *a, **k: 0)
    conc = _Conc()
    monkeypatch.setattr(F, "_analyze_region", _fake_analyze(conc, sleep=0.02))

    monkeypatch.setenv("ZJNOTE_FIG_CONCURRENCY", "0")
    serial = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    monkeypatch.setenv("ZJNOTE_FIG_CONCURRENCY", "3")
    concurrent = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    want = ["r0", "r1", "r2"]
    assert [r["region_id"] for r in serial["regions"]] == want, \
        f"串行也必须按 region_id 升序：{[r['region_id'] for r in serial['regions']]}"
    assert [r["region_id"] for r in concurrent["regions"]] == want, \
        f"并发也必须按 region_id 升序：{[r['region_id'] for r in concurrent['regions']]}"
    # 逐区文本 / 坐标也必须逐字一致（顺序修好之后，串行与并发是同一份结果）
    assert [[t["source"] for t in r["texts"]] for r in serial["regions"]] == \
           [[t["source"] for t in r["texts"]] for r in concurrent["regions"]]


# ---------------------------------------------------------------------------
# ② 阶段二翻译并发
# ---------------------------------------------------------------------------

def test_stage2_translation_runs_concurrently(settings, monkeypatch):
    from conftest import FakeLLM
    from zjnote.reading import figures as F
    monkeypatch.delenv("ZJNOTE_FIG_CONCURRENCY", raising=False)
    monkeypatch.delenv("ZJNOTE_FIG_LLM_CONCURRENCY", raising=False)

    conc = _Conc()
    _patch_page(monkeypatch, n_regions=4, analyze=_fake_analyze(conc, sleep=0.01))

    calls: list[int] = []

    def fake_translate(settings, llm, doc_id, page, idx, sources, *, target, force=False,
                       **kw):        # **kw：B3-07 起 `_translate_texts` 多一个可选 explain_note
        conc.enter(f"tr{idx}")
        calls.append(idx)
        try:
            time.sleep(0.15)
            return {i: f"译{idx}-{i}" for i in range(len(sources))}, False, ""
        finally:
            conc.leave()

    monkeypatch.setattr(F, "_translate_texts", fake_translate)
    t0 = time.time()
    out = F.analyze_page(settings, FakeLLM({}), DOC, PAGE, translate=True)
    ms = (time.time() - t0) * 1000
    assert conc.peak == 3, f"阶段二并发应 ≤3，实测 {conc.peak}"
    assert sorted(calls) == [0, 1, 2, 3]
    assert ms < 500, f"4 个图区串行翻译需 ≥600ms，实测 {ms:.0f}ms"
    assert out["stats"]["translated"] == 12
    assert out["stats"]["untranslated"] == 0
    assert [r["region_id"] for r in out["regions"]] == ["r0", "r1", "r2", "r3"]


# ---------------------------------------------------------------------------
# ③ 模块内 LLM 并发闸门
# ---------------------------------------------------------------------------

def test_llm_gate_caps_concurrent_calls(settings, monkeypatch):
    from zjnote.reading import figures as F

    monkeypatch.setenv("ZJNOTE_FIG_LLM_CONCURRENCY", "2")
    assert F._llm_concurrency() == 2
    monkeypatch.setenv("ZJNOTE_FIG_LLM_CONCURRENCY", "99")
    assert F._llm_concurrency() == 4
    monkeypatch.setenv("ZJNOTE_FIG_LLM_CONCURRENCY", "2")

    conc = _Conc()

    class SlowLLM:
        conn = None

        def chat_json(self, task, messages, **kw):
            conc.enter()
            try:
                time.sleep(0.10)
                payload = kw.get("cache_meta") or {}
                return [], _R(cached=False)
            finally:
                conc.leave()

    class _R:
        def __init__(self, cached=False):
            self.cached = cached

    errs: list[BaseException] = []

    def worker(i: int):
        try:
            F._translate_texts(settings, SlowLLM(), DOC, PAGE, i, [f"a{i}", f"b{i}"],
                               target="zh")
        except BaseException as e:                       # noqa: BLE001
            errs.append(e)

    ths = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    t0 = time.time()
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    ms = (time.time() - t0) * 1000
    assert not errs, errs
    assert conc.peak == 2, f"闸门应把并发钉在 2，实测峰值 {conc.peak}"
    assert ms >= 0.29 * 1000, f"6 次 100ms 调用、并发 2 ⇒ 至少 ~300ms，实测 {ms:.0f}ms"


# ---------------------------------------------------------------------------
# ④ 两段式：首帧不等翻译
# ---------------------------------------------------------------------------

def test_two_phase_first_frame_does_not_translate(settings, monkeypatch):
    from zjnote.reading import figures as F
    conc = _Conc()
    _patch_page(monkeypatch, n_regions=2, analyze=_fake_analyze(conc, sleep=0.0))

    def boom(*a, **k):
        raise AssertionError("translate=False 的阶段一**不许**发起翻译调用")

    monkeypatch.setattr(F, "_translate_texts", boom)
    out = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    assert out["stage"] == "recognized"
    assert out["stats"]["translated"] == 0
    assert out["stats"]["texts"] == 6
    assert all(not str(t.get("target") or "").strip()
               for r in out["regions"] for t in r["texts"])


# ---------------------------------------------------------------------------
# ⑤ 预取安全：本地 OCR 结果不得被"带 LLM"的请求复用（识别精度只升不降）
# ---------------------------------------------------------------------------

def _write_ocr_only_sidecar(settings, F) -> Path:
    sig, pairs = F.page_sidecar_sig(settings, DOC, PAGE)
    assert pairs, "打桩的版面应当有图区"
    regions = []
    for i, rect in pairs:
        regions.append({
            "region_id": f"r{i}", "rect": dict(rect),
            "crop_rect": {k: round(float(rect.get(k) or 0), 4)
                          for k in ("x0", "y0", "x1", "y1")},
            "reason": "figure|ocr-only", "source": "ocr-only", "stage": "recognized",
            "texts": [{"source": f"Local OCR {i}", "target": "", "box": [1, 1, 2, 2],
                       "box_page": [0.12, 0.10, 0.40, 0.12], "snap": "ocr",
                       "from_ocr_only": True}],
        })
    side = F._sidecar_path(settings, DOC, PAGE, "zh")
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text(json.dumps({
        "doc_id": DOC, "page": PAGE, "target": "zh", "regions_sig": sig,
        "snap_version": F._SNAP_VERSION, "regions": regions, "stage": "recognized",
    }, ensure_ascii=False), encoding="utf-8")
    return side


def test_ocr_only_recognition_is_upgraded_when_llm_available(settings, monkeypatch):
    from conftest import FakeLLM
    from zjnote.reading import figures as F
    monkeypatch.delenv("ZJNOTE_FIG_CONCURRENCY", raising=False)
    conc = _Conc()
    _patch_page(monkeypatch, n_regions=2, analyze=_fake_analyze(conc, sleep=0.0))
    monkeypatch.setattr(F, "_translate_texts",
                        lambda *a, **k: ({i: "译文" for i in range(len(a[5]))}, False, ""))
    side = _write_ocr_only_sidecar(settings, F)
    orig = side.read_text(encoding="utf-8")          # 备份 ocr-only 侧车（步骤 ② 要用回来）

    # ① 带 LLM 的 translate=true：**必须丢掉本地 OCR 结果、重跑 VLM**
    out = F.analyze_page(settings, FakeLLM({}), DOC, PAGE, translate=True)
    assert conc.n == 2, "两个 ocr-only 图区都应重跑识别（VLM），不能复用本地 OCR"
    for r in out["regions"]:
        assert str(r.get("source") or "") != "ocr-only"
        assert r["texts"][0]["source"].startswith("Label ")
    assert out["stats"]["translated"] == 6

    # ② 只识别（translate=false，无 LLM）：**仍然复用** ocr-only（前端首帧要的就是快）
    side.write_text(orig, encoding="utf-8")
    before = conc.n
    out2 = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    assert conc.n == before, "translate=false 不应重跑识别（应直接复用侧车）"
    assert all(str(r.get("source") or "") == "ocr-only" for r in out2["regions"])


def test_prefetch_only_recognition_does_not_persist(settings, monkeypatch):
    """`llm is None`（= HTTP 的 `translate=false`，前端预取走这条）**不落盘**。

    为什么必须这样：那条路只能退到本地 OCR（预览级，比 VLM 少标签），落盘会
      ① 把预览固化成权威侧车（识别精度降）；
      ② 让真库出现"有文本但 stage != translated"的侧车 —— 门禁 W67 按份数判红。
    """
    from conftest import FakeLLM
    from zjnote.reading import figures as F
    conc = _Conc()
    _patch_page(monkeypatch, n_regions=2, analyze=_fake_analyze(conc))
    monkeypatch.setattr(F, "_translate_texts",
                        lambda *a, **k: ({i: "译文" for i in range(len(a[5]))}, False, ""))
    side = F._sidecar_path(settings, DOC, PAGE, "zh")
    assert not side.exists()

    out = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    assert out["regions"], "预览仍必须把热区返回给前端"
    assert not side.exists(), "无 LLM 的只识别请求不许写侧车（预取不许污染库）"

    out2 = F.analyze_page(settings, FakeLLM({}), DOC, PAGE, translate=True)
    assert side.is_file(), "带 LLM 的请求照旧落盘（两段式：识别先落盘）"
    assert out2["stats"]["translated"] == 6


def test_prefetch_empty_texts_region_does_not_persist(settings, monkeypatch):
    """P6-1：预览里"本地 OCR 无字的区"（`texts=[]`、**没有 source**）也**不许**落盘。

    病灶（p6-review）：旧判据是"所有非 pending 区都 `source == "ocr-only"`"，而本地 OCR
    无字的区根本没有 `source` 字段 ⇒ 判据为 False ⇒ 预览被当权威结果写进侧车
    （实测 `stage=recognized, texts=1, sources=['ocr-only', None]`），门禁 W67
    （`texts>0 且 stage!="translated"`）判红；整页 `text_opt_in`（`_non_pending=[]`）同样漏判。
    这里故意让 r0 有 OCR 文本、r1 是空 texts 区，并让识别真的走渲染缓存，
    一起锁死"无 sidecar / 无 `.rect` / 无 PNG"。
    """
    from zjnote.reading import figures as F

    conc = _Conc()
    _patch_page(monkeypatch, n_regions=2,
                analyze=_fake_analyze(conc, empty_idx={1}, crop=True))
    side = F._sidecar_path(settings, DOC, PAGE, "zh")
    assert not side.exists()
    render_dir = Path(settings.data_dir) / "render"
    fig_dir = Path(settings.data_dir) / "figures"

    def _snap(d: Path) -> dict:
        return ({str(p.relative_to(d)): p.stat().st_size
                 for p in sorted(d.rglob("*")) if p.is_file()} if d.is_dir() else {})

    before_render, before_fig = _snap(render_dir), _snap(fig_dir)
    out = F.analyze_page(settings, None, DOC, PAGE, translate=False)
    assert out["regions"], "预览仍必须把热区返回给前端"
    assert [len(r.get("texts") or []) for r in out["regions"]] == [3, 0], \
        "本用例要的就是「一个区有字 + 一个区没字」（旧判据只在后者上失效）"
    assert not side.exists(), "空 texts 区让旧判据失效 ⇒ 预览落盘（W67 红灯侧车）"
    assert _snap(render_dir) == before_render, "预览写了 data/render（PNG 落盘）"
    assert _snap(fig_dir) == before_fig, "预览写了 data/figures（图卡/.rect 落盘）"

    # 反向：显式 persist=True + force=True（强制重建口径）时照常落盘 —— 不是"永远不写"
    F.analyze_page(settings, None, DOC, PAGE, translate=False, force=True, persist=True)
    assert side.is_file(), "显式 persist=True 时应当正常落盘"


# ---------------------------------------------------------------------------
# ⑥ 前端预取：延迟 800ms / 去重 / 切文档取消 / 开关关闭（跑 rail.js 的真实代码段）
# ---------------------------------------------------------------------------

RAIL = Path(__file__).resolve().parent.parent / "web/js/reader/rail.js"
NODE = shutil.which("node")


def _extract_prefetch_block() -> str:
    src = RAIL.read_text(encoding="utf-8")
    m = re.search(r"// >>> FIG_PREFETCH_BLOCK.*?>>>\n(.*?)// <<< FIG_PREFETCH_BLOCK <<<",
                  src, re.S)
    assert m, "rail.js 里找不到 FIG_PREFETCH_BLOCK 标记（预取代码段）"
    return m.group(1)


def _prefetch_harness(extra_js: str) -> str:
    """把 rail.js 的预取代码段放进一个 node 沙箱：stub 掉 DOM/网络/定时器后跑断言脚本。"""
    block = _extract_prefetch_block().replace("export function", "function")
    prefix = textwrap.dedent("""
        const st = { docId: "d1", page: 3, docGen: 1, figPrefetch: true };
        const _figCache = new Map();
        const _figZh = new Map();
        const calls = [];
        const timers = new Map();
        let nextId = 1;
        const setTimeout = (fn, ms) => { const id = nextId++; timers.set(id, {fn, ms}); return id; };
        const clearTimeout = (id) => { timers.delete(id); };
        const figureRegions = (opts) => {
            calls.push({ doc: st.docId, page: st.page, opts: JSON.parse(JSON.stringify(opts)) });
            // 与真实 `figureRegions` 一致：请求一发出就挂进 `_figCache`（key = page:raw|tr），
            // 这样"点击时首帧命中客户端缓存"这条可以被断言。
            const p = Promise.resolve({ regions: [] });
            _figCache.set(`${st.page}:${opts.translate ? "tr" : "raw"}`, p);
            return p;
        };
        const fire = () => { for (const [id, t] of Array.from(timers)) { timers.delete(id); t.fn(); } };
        // 等价于 rail.js 的 clearFigureCaches()：换文档时必须清定时器 + 去重键 + 缓存
        const clearFigureCaches = () => {
            cancelFigPrefetch(); _figPrefetch.seen.clear(); _figCache.clear(); _figZh.clear();
        };
    """)
    return prefix + block + textwrap.dedent(extra_js)


@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端预取逻辑（本机没有）")
def test_frontend_prefetch_delay_dedupe_and_cancel(tmp_path):
    harness = _prefetch_harness("""
        const out = {};
        // 1) 立即调用**不**发请求（要等 800ms 空闲）
        prefetchFigText();
        out.noImmediateCall = calls.length === 0;
        out.delayMs = FIG_PREFETCH_DELAY;
        out.pendingAfterSchedule = figPrefetchState().pending;
        out.onlyOneTimer = timers.size === 1;
        fire();
        out.afterFire = calls.length;                    // 1
        out.translateFalse = calls[0] && calls[0].opts.translate === false;
        // 预取成功后，点击路径（figureRegions({translate:false})）命中的就是这把客户端缓存
        out.clientCacheWarm = _figCache.has("3:raw");
        // 2) 同 docGen+page 再来一次 => 去重（不再发）
        prefetchFigText(); fire();
        out.dedup = calls.length;                        // 仍 1
        // 3) 切文档：**先排上、再切文档、再触发** => 定时器里校验代次后取消
        st.page = 8; st.docGen = 1;
        prefetchFigText();                              // 排 gen=1:page8
        st.docGen = 2;                                  // 切文档
        const before = calls.length;
        fire();
        out.cancelByDocGen = calls.length - before;      // 0
        // 4) 翻页同理：排 gen=2:page9 -> 翻到 page10 -> 触发 => 取消
        st.page = 9;
        prefetchFigText();
        st.page = 10;
        const before2 = calls.length;
        fire();
        out.cancelByPage = calls.length - before2;      // 0
        // 5) 开关关闭 => 连定时器都不排
        st.figPrefetch = false;
        st.page = 6;
        prefetchFigText();
        out.offSwitchTimer = timers.size;                // 0
        // 6) 已有客户端缓存 => 不发请求
        st.figPrefetch = true;
        st.page = 7; st.docGen = 3;
        _figCache.set("7:raw", Promise.resolve({}));
        prefetchFigText(); fire();
        out.skipCached = calls.length;                   // 仍 1
        console.log(JSON.stringify(out));
    """)
    out = _run_node(tmp_path, harness)
    assert out["delayMs"] == 800, "空闲预取延迟必须是 800ms"
    assert out["noImmediateCall"] is True
    assert out["pendingAfterSchedule"] is True
    assert out["onlyOneTimer"] is True
    assert out["afterFire"] == 1, "到点后应只发一次预取"
    assert out["translateFalse"] is True, "预取必须走 translate=false（只识别，便宜）"
    assert out["clientCacheWarm"] is True, "预取完成后，点击的首帧应命中客户端缓存（0 网络等待）"
    assert out["dedup"] == 1, "同一 docGen+page 不应重复预取"
    assert out["cancelByDocGen"] == 0, "切文档后必须取消（不向新文档发预取）"
    assert out["cancelByPage"] == 0, "翻页后必须取消"
    assert out["offSwitchTimer"] == 0, "st.figPrefetch=false 时不应排定时器"
    assert out["skipCached"] == 1, "已有本页只识别缓存时不应重复请求"


@pytest.mark.skipif(NODE is None, reason="需要 node 才能跑前端预取逻辑（本机没有）")
def test_frontend_prefetch_multi_page_and_doc_switch(tmp_path):
    """lead 要求的场景：连续 5 次翻页 + 2 次切文档。

    断言 4 件事：
      ① 不串数据：每次预取响应对应的 doc/page 就是**发起时**的 doc/page（跳过后不写成当前页）；
      ② 无重复请求：同一 (doc,page) 在一次会话里只发一次；
      ③ 切文档后旧定时器被取消（docGen 守卫），不会向新文档发旧页的预取；
      ④ 换文档是"清干净"的（clearFigureCaches ⇒ seen/缓存/定时器都清），新文档同页码能重新预取。
    """
    harness = _prefetch_harness("""
        const out = {};
        // ---- 文档 A：连续 5 次翻页（每页渲染后都调一次预取），每次都在 800ms 后才到点
        for (const p of [1, 2, 3, 4, 5]) {
            st.page = p;
            prefetchFigText();
            fire();
        }
        out.a_pages = calls.map((c) => c.page);
        out.a_docs = Array.from(new Set(calls.map((c) => c.doc)));
        // 同页重复渲染 3 次 => 仍只发一次
        st.page = 2; prefetchFigText(); fire();
        st.page = 2; prefetchFigText(); fire();
        out.a_dup = calls.filter((c) => c.page === 2).length;      // 1
        // ---- 切到文档 B（等价 clearFigureCaches：取消定时器 + 清去重键 + 清缓存）
        st.docId = "d2"; st.docGen += 1; clearFigureCaches();
        st.page = 1; prefetchFigText(); fire();
        out.b_pages = calls.filter((c) => c.doc === "d2").map((c) => c.page);   // [1]
        // 文档 B 里"排上了但还没到点就切走" => 必须取消
        st.page = 2; prefetchFigText();
        st.docId = "d3"; st.docGen += 1; clearFigureCaches();
        const nBefore = calls.length;
        fire();
        out.stale_dropped = calls.length - nBefore;                 // 0
        // ---- 文档 C：同页码（1）必须能重新预取（去重键已随 clearFigureCaches 清掉）
        st.page = 1; prefetchFigText(); fire();
        out.c_pages = calls.filter((c) => c.doc === "d3").map((c) => c.page);   // [1]
        // 全部请求都只带 translate=false（预取语义），从不带 force
        out.all_translate_false = calls.every((c) => c.opts.translate === false && !c.opts.force);
        // 去重键数 = A 的 5 页 + B 的 1 页 + C 的 1 页
        out.seen = figPrefetchState().seen.length;
        out.total_calls = calls.length;
        console.log(JSON.stringify(out));
    """)
    out = _run_node(tmp_path, harness)
    assert out["a_pages"] == [1, 2, 3, 4, 5], f"翻页预取漏/串页：{out['a_pages']}"
    assert out["a_docs"] == ["d1"], "文档 A 的预取响应不能来自别的文档"
    assert out["a_dup"] == 1, "同一页重复渲染不应重复预取"
    assert out["b_pages"] == [1], "切到文档 B 后应能为 B 的同一页码重新预取"
    assert out["stale_dropped"] == 0, "切文档后旧页的预取必须被丢弃（不发给新文档）"
    assert out["c_pages"] == [1], "文档 C 的同页码同样能重新预取"
    assert out["all_translate_false"] is True, "预取请求永远只能是 translate=false"
    # clearFigureCaches 每次都清空去重键 => 最后只剩当前文档（C）的 1 个键。
    # 这同时说明"换文档是清干净的"：否则新文档同页码会被旧键挡住、永远不再预取。
    assert out["seen"] == 1, f"换文档后去重键应只剩当前文档的 1 个，实测 {out['seen']}"
    assert out["total_calls"] == 7, f"总共应只发 7 次预取，实测 {out['total_calls']}"


def _run_node(tmp_path, harness: str) -> dict:
    script = tmp_path / "prefetch_test.js"
    script.write_text(harness, encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"node 失败：{proc.stderr[:800]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_prefetch_default_on_and_switch_wired():
    """默认开（`st.figPrefetch !== false`）+ 关闭开关在 index.js 里真实接线（静态断言）。"""
    idx = (Path(__file__).resolve().parent.parent / "web/js/reader/index.js").read_text(encoding="utf-8")
    rail = RAIL.read_text(encoding="utf-8")
    assert "zjnote.reader.figPrefetch" in idx, "缺少本地开关的持久化键"
    assert "_pf === null ? true" in idx, "缺省必须是**开**"
    assert "window.__zjnoteSetFigPrefetch" in idx, "缺可调用的开关（设置页/控制台）"
    assert "window.__zjnoteFigPrefetch" in idx, "缺探针（门禁/排障）"
    assert "st.figPrefetch === false" in rail, "预取函数必须认 st.figPrefetch=false"
    assert "cancelFigPrefetch" in rail and "Rail.cancelFigPrefetch()" in idx, \
        "切文档必须能取消预取（clearFigureCaches → cancelFigPrefetch）"
