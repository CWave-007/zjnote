"""R50-B1-09：检索性能预算 + top-20 语义不变（MC03-H1 回归）。

背景（实测证据 `.work/r50/evidence/mc-a-05-perf-scale.txt` + `.work/r50/analysis/b1-search.md`）：
  · 真库 75,523 块 / 1.5 GB（9p）：旧实现一条 SQL 把 **全部候选**（'mixture of experts
    routing' 13,273 个）JOIN 回 chunks 取正文再排序取前 200 ⇒ 热 1.63 s、OS 缓存冷 85–92 s；
  · 优化 = 两阶段：① FTS 只取 `(rowid, bm25)`（不 JOIN、不取 text）；② 按分数分批取
    真正要的前 `max(30*limit,200)` 条。语义必须**逐条不变**（本文件第一条测试钉死）。

本文件钉住：① 两阶段与旧单条 SQL 的候选集/顺序/bm25 逐条一致；
② 预算机制真的会中断并降级（不是摆设）；③ 诊断字段只增；④ 有优化前 dump 时逐条比对。
"""
from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
PRE_DUMP = ROOT / ".work" / "r50" / "evidence" / "b1-search-top20-before.json"

TEXTS = [
    "co-packaged optics engine 51.2T switches for datacenter interconnect",
    "silicon photonics modulator with low drive voltage and high bandwidth",
    "mixture of experts routing in large language models",
    "quantum error correction for fault tolerant computation",
]


def _mk_lib(tmp_path, *, bulk: int = 0):
    """最小库；`bulk>0` 再灌 N 条候选（让 FTS 扫描真的耗时，用于测硬预算中断）。"""
    from zjnote.config import load_settings
    from zjnote.core import store

    s = load_settings(root=tmp_path / "lib", ignore_env=True)
    store.migrate(s, store.connect(s))
    conn = store.connect(s)
    texts = list(TEXTS) + [f"mixture of experts routing survey number {i} "
                           f"with token{i} and extra filler words for trigram index" 
                           for i in range(bulk)]
    for i, txt in enumerate(texts):
        conn.execute(
            "INSERT INTO chunks(chunk_id, doc_id, source_path, page, char_start, char_end,"
            " kind, source_type, heading, text) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"c{i}", f"lib.doc/{i}", "lib.pdf", 1, 0, len(txt), "pdf", "pdf", "", txt))
    conn.commit()
    return s, conn


# ---------------------------------------------------------------------------
# ① 语义不变：两阶段 == 旧单条 SQL（候选集 / 顺序 / bm25 逐条一致）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", [
    "co-packaged optics",
    "silicon photonics modulator",
    "mixture of experts routing",
    "quantum error correction",
])
def test_two_phase_equals_legacy_sql(tmp_path, query):
    from zjnote.rag import retrieve

    s, conn = _mk_lib(tmp_path)
    try:
        expr = retrieve._fts_expr(retrieve.terms_of(query))
        assert expr
        cands = retrieve._fts_candidates(conn, expr)
        new_rows = retrieve._fetch_chunks_ordered(conn, cands, keep=200)
        old_rows = retrieve._legacy_fts_rows(conn, expr, keep=200)
        # 顺序、行、bm25 分数（0 浮点误差）必须完全一致
        assert [(r["chunk_id"], r["bm"]) for r in new_rows] == \
               [(r["chunk_id"], r["bm"]) for r in old_rows]
        # 顶层结果（含打分/聚合/排序）也一致
        a = retrieve.search(s, query, limit=10, conn=conn)
        retrieve.close_shared_reader()          # 确保第二次不复用缓存态
        b = retrieve.search(s, query, limit=10, conn=conn)
        assert [(x["chunk_id"], x["score"]) for x in a] == \
               [(x["chunk_id"], x["score"]) for x in b]
    finally:
        conn.close()
        retrieve.close_shared_reader()


def test_search_diag_is_additive_only(tmp_path):
    """诊断字段只增：返回结构（_slim 的键）不变，diag 里多出计时/预算/降级信息。"""
    from zjnote.rag import retrieve

    s, conn = _mk_lib(tmp_path)
    try:
        diag: dict = {}
        hits = retrieve.search(s, "co-packaged optics", limit=5, conn=conn, diag=diag)
        assert hits and diag["degraded"] is False
        assert diag["budget_s"] > 0 and diag["fts_ms"] >= 0 and "candidates" in diag
        assert set(hits[0]) == {"chunk_id", "doc_id", "title", "source_path", "page",
                                "char_start", "char_end", "source_type", "kind",
                                "heading", "score", "text"}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ② 预算：到点必须中断并降级（不是摆设）
# ---------------------------------------------------------------------------

def test_over_budget_still_returns_results(tmp_path, monkeypatch):
    """B1-14（发布阻断回归）：**超预算不许丢结果**。

    冷缓存时硬预算到点；旧实现直接 `rows=[]` + degraded ⇒ 用户看到"没有结果"
    （S4 快照 3 条 query 全空、真库 `search("paged attention kv cache")` 0 结果）。
    现在必须回退完整旧查询路径：结果非空、与正常路径逐条一致、只标 degraded。
    """
    from zjnote.rag import retrieve

    # 灌 3000 条候选：单次 FTS 扫描 ~10 ms，1 ms 预算才**必定**先到点
    # （几十条的小库单次 <1 ms，定时器可能输给调度抖动 → 测出来的不是预算机制）
    s, conn = _mk_lib(tmp_path, bulk=3000)
    try:
        # 基线（不限预算）
        monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_S", "0")
        monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_FIRST_S", "0")
        retrieve.reset_warm_state()
        base = retrieve.search(s, "mixture of experts routing", limit=10, conn=conn)
        assert base
        # 压低预算 ⇒ 中断 ⇒ 必须回退完整结果
        monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_S", "0.001")
        monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_FIRST_S", "0.001")
        retrieve.reset_warm_state()
        diag: dict = {}
        t0 = time.time()
        hits = retrieve.search(s, "mixture of experts routing", limit=10, conn=conn, diag=diag)
        dt = time.time() - t0
        assert diag["budget_hit"] is True, diag
        assert diag["degraded"] is True
        assert diag.get("fallback") == "legacy"
        assert "回退" in diag["degraded_reason"] and "完整" in diag["degraded_reason"]
        assert hits, "超预算时禁止返回空结果（B1-14 回归）"
        assert [h["chunk_id"] for h in hits] == [h["chunk_id"] for h in base], \
            "回退结果必须与正常路径逐条一致"
        assert [h["score"] for h in hits] == [h["score"] for h in base]
        assert dt < 10.0, f"回退路径耗时异常：{dt:.2f}s"
    finally:
        for k in ("ZJNOTE_SEARCH_BUDGET_S", "ZJNOTE_SEARCH_BUDGET_FIRST_S"):
            monkeypatch.delenv(k, raising=False)
        retrieve.reset_warm_state()
        conn.close()


def test_budget_env_override_and_default(tmp_path, monkeypatch):
    """冷/热分档：热态 5 s，首查（冷态）30 s，均可 env/配置覆盖（B1-14 要求 2）。"""
    from zjnote.rag import retrieve

    monkeypatch.delenv("ZJNOTE_SEARCH_BUDGET_S", raising=False)
    monkeypatch.delenv("ZJNOTE_SEARCH_BUDGET_FIRST_S", raising=False)
    assert retrieve.search_budget_s(None) == 5.0
    assert retrieve.search_budget_first_s(None) == 30.0
    retrieve.reset_warm_state()
    assert retrieve.effective_budget_s(None) == 30.0      # 冷：首查上界
    retrieve.mark_warm()
    assert retrieve.effective_budget_s(None) == 5.0       # 热：热态上界
    retrieve.reset_warm_state()
    monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_S", "2.5")
    monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_FIRST_S", "20")
    assert retrieve.search_budget_s(None) == 2.5
    assert retrieve.search_budget_first_s(None) == 20.0
    monkeypatch.setenv("ZJNOTE_SEARCH_BUDGET_S", "0")
    assert retrieve.search_budget_s(None) == 0.0          # 0 = 不限（仅调试）


def test_warmup_switch_and_idempotence(tmp_path, monkeypatch):
    """可选预热（B1-14 要求 3）：默认跑一次并置热；`ZJNOTE_SEARCH_WARM=0` 关闭。"""
    from zjnote.rag import retrieve

    s, conn = _mk_lib(tmp_path)
    try:
        retrieve.reset_warm_state()
        monkeypatch.setenv("ZJNOTE_SEARCH_WARM", "0")
        r = retrieve.warmup(s)
        assert r["ok"] is False and "disabled" in r["skipped"]
        assert retrieve._WARM["ok"] is False
        monkeypatch.delenv("ZJNOTE_SEARCH_WARM", raising=False)
        r = retrieve.warmup(s)
        assert r["ok"] is True, r
        assert retrieve._WARM["ok"] is True
        r2 = retrieve.warmup(s)
        assert r2["ok"] is False and r2["skipped"] == "already warmed"   # 只跑一次
    finally:
        retrieve.reset_warm_state()
        retrieve.close_shared_reader()
        conn.close()


# ---------------------------------------------------------------------------
# ③ 热态预算（小库上的机制断言；真库实测见分析文档）
# ---------------------------------------------------------------------------

def test_hot_search_within_budget(tmp_path):
    from zjnote.rag import retrieve

    s, conn = _mk_lib(tmp_path)
    try:
        q = "co-packaged optics"
        for _ in range(2):                       # 预热
            retrieve.search(s, q, limit=10, conn=conn)
        samples = []
        for _ in range(3):
            t0 = time.time()
            assert retrieve.search(s, q, limit=10, conn=conn)
            samples.append((time.time() - t0) * 1000)
        assert statistics.median(samples) <= 800.0, samples
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ④ 真库对照优化前 dump（同机同刻才有意义 → 默认 skip 并点名原因）
# ---------------------------------------------------------------------------

@pytest.mark.real_library
def test_top20_matches_pre_optimization_dump():
    """对照优化前 dump：同一 query 的 top-20（含 score）逐条一致。

    需要显式设 `ZJNOTE_R50_REAL=1` 才跑（读真库只读；dump 在
    `.work/r50/evidence/b1-search-top20-before.json`，由优化前的代码生成）。
    """
    if os.environ.get("ZJNOTE_R50_REAL") != "1":
        pytest.skip("未设 ZJNOTE_R50_REAL=1：真库对照只在同机同刻跑"
                    "（复跑命令：ZJNOTE_R50_REAL=1 pytest tests/test_round50_search_budget.py -k dump）")
    if not PRE_DUMP.exists():
        pytest.skip(f"优化前 dump 不存在：{PRE_DUMP}（由 .work/r50/evidence 产出脚本生成）")
    import sqlite3

    from zjnote.config import load_settings
    from zjnote.rag import retrieve

    s = load_settings(ROOT)
    db = str(s.db_path)
    if not Path(db).exists():
        pytest.skip(f"真库不存在：{db}")
    # 本测试验证**语义**（不是预算）：把预算临时放宽，避免 OS 缓存冷时被 5 s 预算中断成空结果
    _old_budget = os.environ.get("ZJNOTE_SEARCH_BUDGET_S")
    os.environ["ZJNOTE_SEARCH_BUDGET_S"] = os.environ.get("ZJNOTE_R50_REAL_BUDGET_S", "120")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=120)
    conn.row_factory = sqlite3.Row
    try:
        gold = json.loads(PRE_DUMP.read_text(encoding="utf-8"))
        for q, want in gold["queries"].items():
            hits = retrieve.search(s, q, limit=20, conn=conn, per_doc=1)
            got = [{k: h.get(k) for k in ("chunk_id", "doc_id", "page", "score")} for h in hits]
            assert got == [{k: w.get(k) for k in ("chunk_id", "doc_id", "page", "score")}
                           for w in want], f"top-20 与优化前 dump 不一致：{q!r}"
        for key, want in gold["domain_queries"].items():
            q, doms = key.split("|")
            hits = retrieve.search(s, q, limit=20, conn=conn, per_doc=1,
                                   domains=doms.split(","))
            assert len(hits) == len(want), f"domains 查询命中数变了：{key}"
            assert [h["chunk_id"] for h in hits] == [w["chunk_id"] for w in want]
        for key, want in gold["multi"].items():
            hits = retrieve.multi_search(s, key.split(" + "), limit=20, conn=conn, per_doc=2)
            assert [h["chunk_id"] for h in hits] == [w["chunk_id"] for w in want], \
                f"multi_search top-20 变了：{key!r}"
    finally:
        conn.close()
        retrieve.close_shared_reader()
        if _old_budget is None:
            os.environ.pop("ZJNOTE_SEARCH_BUDGET_S", None)
        else:
            os.environ["ZJNOTE_SEARCH_BUDGET_S"] = _old_budget
