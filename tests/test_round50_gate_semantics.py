"""R51 / B4-05b：三条门禁的判据内核 + **负例必须能红**。

背景（task-63）：最近一次 `qa tasks`（`.work/r50/logs/qa-tasks-2.log`）6 条失败里，三条是
门禁按**旧实现字面 token** 写的假红/真缺口：

  ① **W77-b**：旧断言 `stagedTodo` / `skipSet.has(_strip(` 按变量名字面匹配；B1-03 把提交搬进
     `impSubmitInBackground()`、文件名归一改局部 `stripHash` 后误红。→ 改按**数据流语义**断言。
  ② **W33**：`usage={}`。实测根因**不是** ask 幂等/缓存（缓存命中带 model+cached），而是
     探针题在库里 0 命中 → `answer.ask()` 早退且不写 usage。→ 产品补 usage + 门禁注入合成证据。
  ③ **W81-d**：缺作者却写的是布尔 `true`（旧入库路径），门禁要字段列表才能核"缺的是不是作者"。
     → `meta_incomplete` 统一写字段列表（缺作者/缺年份），回填 CLI 可幂等升级旧数据。
  ④ **W87**（lead 追加）：页覆盖改两档 —— 可读文档 `≥98%` 才过；读不到页树的单列
     `unreadable_pdfs`（不判失败但必须点名）；`pages_total` 为 NULL 而 PDF 可读 ⇒ 仍失败（跑 census）。

本文只测**判据内核与负例**（不跑全门禁、不碰真库）：`zjnote/qa/tasks.py` 里的
`w77b_submit_semantics()` / `w33_verdict()` / `w81d_scan()` / `w87_check()` +
`zjnote/ingest/metadata.py` 的字段写入/幂等回填。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAPERS_JS = ROOT / "web/js/papers.js"


# ---------------------------------------------------------------------------
# ① W77-b：导入提交"跳过语义"（数据流断言，恢复旧 bug 必须红）
# ---------------------------------------------------------------------------

def _js() -> str:
    return PAPERS_JS.read_text(encoding="utf-8")


def _mutated(old: str, new: str) -> str:
    src = _js()
    assert old in src, f"papers.js 里找不到待变异的片段（判据样本过期）：{old[:60]!r}"
    return src.replace(old, new, 1)


def test_w77b_real_source_passes():
    from zjnote.qa.tasks import w77b_submit_semantics
    ok, detail = w77b_submit_semantics(_js())
    assert ok, f"当前实现应通过（B1-03 语义）：{detail['problems']}"
    assert detail["filter_vars"] == {"staged": "stagedTodo", "arxiv": "arxivTodo"}
    assert detail["payload_vars"] == detail["filter_vars"]
    assert detail["skip_from_dups"] and detail["empty_guard"]


def test_w77b_old_bug_payload_bypasses_filter_must_be_red():
    """恢复旧 bug：提交载荷直接传 `payload.staged`（跳过项没作用到文件）⇒ 必须红。"""
    from zjnote.qa.tasks import w77b_submit_semantics
    bad = _mutated("staged: stagedTodo,", "staged: payload.staged,")
    ok, detail = w77b_submit_semantics(bad)
    assert not ok, "旧 bug（提交载荷绕过过滤）没有被判红 —— 门禁会假绿"
    assert any("跳过项没有作用到提交" in p for p in detail["problems"])


def test_w77b_second_payload_bypass_must_be_red():
    from zjnote.qa.tasks import w77b_submit_semantics
    bad = _mutated("arxiv: arxivTodo,", "arxiv: payload.arxiv,")
    ok, detail = w77b_submit_semantics(bad)
    assert not ok
    assert any("arxiv" in p for p in detail["problems"])


def test_w77b_non_negated_filter_must_be_red():
    """把 `!skipSet.has(...)` 写成 `skipSet.has(...)`（极性反了）⇒ 非重复项会被误跳过。"""
    from zjnote.qa.tasks import w77b_submit_semantics
    bad = _mutated("!skipSet.has(stripHash(n))", "skipSet.has(stripHash(n))")
    ok, detail = w77b_submit_semantics(bad)
    assert not ok, "过滤极性反了没被判红"
    assert any("staged" in p and "filter" in p for p in detail["problems"])


def test_w77b_skipset_not_from_duplicates_must_be_red():
    """skipSet 若不是"重复项"填充（例如把所有条目都加进去）⇒ 非重复项会少导。"""
    from zjnote.qa.tasks import w77b_submit_semantics
    src = _js()
    bad = src.replace("dups.forEach((d) => skipSet.add(String(d.key)));",
                      "skipSet.add('not-a-dup.pdf');")
    assert bad != src
    ok, detail = w77b_submit_semantics(bad)
    assert not ok, "skipSet 来源不对没被判红"
    assert any("skipSet" in p for p in detail["problems"])


def test_w77b_missing_empty_payload_guard_must_be_red():
    from zjnote.qa.tasks import w77b_submit_semantics
    bad = _mutated("if (!stagedTodo.length && !arxivTodo.length) {",
                   "if (false) {")
    ok, detail = w77b_submit_semantics(bad)
    assert not ok
    assert any("空载荷" in p for p in detail["problems"])


# ---------------------------------------------------------------------------
# ② W33：答案可见性（空 usage 必红；缓存命中要带 cached=true + 缓存里的模型名）
# ---------------------------------------------------------------------------

_ROUTE = {"profile": "nanhuinfer", "model": "DeepSeek-V4.1-Flash", "thinking": "high"}


def test_w33_empty_usage_must_be_red():
    from zjnote.qa.tasks import w33_verdict
    problems, _ = w33_verdict({}, _ROUTE)
    assert problems, "空 usage 的负例没有判红 —— 判据被改松了"
    assert any("模型名" in p for p in problems)


def test_w33_missing_model_only_must_be_red():
    from zjnote.qa.tasks import w33_verdict
    problems, _ = w33_verdict({"profile": "nanhuinfer", "thinking": "high", "cached": True}, _ROUTE)
    assert problems
    assert any("模型名" in p for p in problems)


def test_w33_cached_hit_keeps_model_and_passes():
    """缓存命中：`cached=true` + 缓存里的模型名 ⇒ 过（缓存不是"缺模型名"的借口）。"""
    from zjnote.qa.tasks import w33_verdict
    problems, info = w33_verdict(
        {"model": "w33-cache-model", "profile": "nanhuinfer", "thinking": "high", "cached": True},
        _ROUTE)
    assert problems == []
    assert info["cached"] is True and info["model"] == "w33-cache-model"


def test_w33_route_mismatch_must_be_red():
    from zjnote.qa.tasks import w33_verdict
    problems, _ = w33_verdict(
        {"model": "m", "profile": "deepseek-official", "thinking": "high", "cached": False}, _ROUTE)
    assert any("路由不一致" in p for p in problems)


def _fake_ask_llm(route: dict, cached: bool, model: str, claims: list | None = None):
    class _R:
        tokens_in = 7
        tokens_out = 5

    class _F:
        def chat_json(self, task, messages, **kw):               # noqa: ARG002
            _R.cached = bool(cached)
            _R.model = str(model)
            return ({"claims": claims if claims is not None else [
                        {"text": "合成证据：LPO 的核心优势是功耗更低。", "citations": [1]}],
                     "queries": [], "confidence": "high"}, _R())

        def route(self, task):                                    # noqa: ARG002
            return dict(route)
    return _F()


def test_ask_records_cached_model_from_cache_hit(settings, monkeypatch):
    """产品行为：缓存命中时答案 `usage` 必须 `cached=True` 且带**缓存里的模型名**。"""
    from zjnote.rag import answer as ans_mod
    from zjnote.rag import retrieve as ret_mod

    hit = {"chunk_id": "w33-1", "doc_id": "w33/synthetic", "title": "W33",
           "source_path": "p.pdf", "page": 1, "char_start": 0, "char_end": 10,
           "source_type": "pdf", "kind": "pdf", "score": 1.0,
           "text": "合成证据：LPO 的核心优势是功耗更低。"}
    monkeypatch.setattr(ret_mod, "multi_search", lambda *a, **k: [dict(hit)])
    a = ans_mod.ask(settings, "LPO 的核心优势是什么？", limit=1,
                    llm=_fake_ask_llm(settings.routes["ask"], True, "cache-model-hit"),
                    use_rewrite=False, use_rerank=False)
    assert a.usage.get("cached") is True
    assert a.usage.get("model") == "cache-model-hit"


def test_ask_refusal_still_reports_attempted_route(settings, monkeypatch):
    """产品行为：0 命中拒答也必须写 usage（尝试路由 + no_llm 原因），否则 UI 是 "— · —"。"""
    from zjnote.rag import answer as ans_mod
    from zjnote.rag import retrieve as ret_mod

    monkeypatch.setattr(ret_mod, "multi_search", lambda *a, **k: [])
    a = ans_mod.ask(settings, "库里没有这条内容（合成负例）", limit=1,
                    llm=_fake_ask_llm(settings.routes["ask"], False, "unused"),
                    use_rewrite=False, use_rerank=False)
    assert a.refused is True
    assert a.usage.get("model"), "拒答没有带模型名/尝试路由"
    assert a.usage.get("profile") == (settings.routes["ask"] or {}).get("profile")
    assert a.usage.get("no_llm") == "no_hits"


# ---------------------------------------------------------------------------
# ③ W81-d：缺作者/缺年份必须按字段可追踪（meta_incomplete 字段列表）
# ---------------------------------------------------------------------------

def _mk_paper(base: Path, domain: str, pid: str, meta: dict, *, bib: bool = True) -> Path:
    d = base / domain / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    if bib:
        (d / "ref.bib").write_text("@article{x}\n", encoding="utf-8")
    return d


def test_w81d_scan_classifies_marker_forms(tmp_path):
    from zjnote.qa.tasks import w81d_scan

    _mk_paper(tmp_path, "d", "legacy-bool",
              {"authors": [], "year": None, "meta_incomplete": True})
    _mk_paper(tmp_path, "d", "good-list",
              {"authors": [], "year": 2024, "meta_incomplete": ["authors"]})
    _mk_paper(tmp_path, "d", "year-only",
              {"authors": ["Zhang San"], "year": None, "meta_incomplete": ["year"]})
    _mk_paper(tmp_path, "d", "mislabeled",
              {"authors": ["Zhang San"], "year": 2024, "meta_incomplete": ["authors"]})
    _mk_paper(tmp_path, "d", "no-refbib",
              {"authors": ["Li Si"], "year": 2024, "meta_incomplete": []}, bib=False)

    got = w81d_scan(tmp_path)
    assert got["scanned"] == 5
    assert got["untracked"] == ["d/legacy-bool"]
    assert got["legacy_form"] == ["d/legacy-bool"]
    assert got["mislabeled"] == ["d/mislabeled"]
    assert got["missing_refbib"] == ["d/no-refbib"]


def test_meta_incomplete_helpers():
    from zjnote.ingest import metadata as md

    # 旧格式归一（布尔/字符串不能直接当列表用）
    assert md.meta_incomplete_list({"meta_incomplete": True}) == []
    assert md.meta_incomplete_list({"meta_incomplete": "authors"}) == ["authors"]
    assert md.meta_incomplete_list({"meta_incomplete": ["year", " authors "]}) == ["year", "authors"]
    # 缺字段判据：水印作者不算作者；年份要 1900–2100
    assert md.missing_meta_fields({"authors": ["CNKI"], "year": None}) == ["authors", "year"]
    assert md.missing_meta_fields({"authors": ["Zhang San"], "year": 2024}) == []
    assert md.year_missing(0) and md.year_missing("2024年") and not md.year_missing(2024)
    # 入库口径：标题不可信也算不完整（与 import_.ingest_diagnosis 同口径）
    assert md.meta_incomplete_fields({"authors": ["A"], "year": 2024}, title_ok=False) == ["title"]


def test_meta_backfill_writes_fields_and_is_idempotent(settings):
    """受控回填：缺作者/缺年份 → 写 `["authors","year"]`；第二次跑零变更（幂等）。"""
    from zjnote.core import store
    from zjnote.ingest import metadata as md

    doc_id = "auto.multi-agent/r51-backfill"
    pdir = settings.papers_dir / "auto.multi-agent" / "r51-backfill"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "meta.json").write_text(json.dumps({
        "id": "r51-backfill", "title": "R51 Backfill Sample", "authors": [], "year": None,
        "doc_type": "paper", "meta_status": "pending", "meta_incomplete": True, "type": "paper",
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title, authors_json, "
            "year, has_pdf, pdf_path, doc_type, meta_status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (doc_id, "auto.multi-agent", "r51-backfill", "R51 Backfill Sample", "[]", None,
             1, str(pdir / "paper.pdf"), "paper", "pending"))
        conn.commit()
    finally:
        conn.close()

    dry = md.backfill(settings, apply=False, only_doc=doc_id)
    assert dry["candidates"] == 1 and dry["applied"] == 0
    assert dry["samples"][0]["after"]["meta_incomplete"] == ["authors", "year"]

    first = md.backfill(settings, apply=True, only_doc=doc_id)
    assert first["ok"] and first["applied"] == 1
    meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
    assert meta["meta_incomplete"] == ["authors", "year"]
    # 作者/年份本身没被编造（只记"缺什么"）
    assert meta["authors"] == [] and meta["year"] is None

    second = md.backfill(settings, apply=True, only_doc=doc_id)
    assert second["changed"] == 0 and second["applied"] == 0, "回填不幂等"


# ---------------------------------------------------------------------------
# ④ W87：页覆盖两档判据（<98% 红；读不到页树只登记不红；pages_total NULL 红）
# ---------------------------------------------------------------------------

_DOC = "auto.multi-agent/r51-w87"
_PDF = ROOT / "papers" / "auto.multi-agent" / "r51-w87" / "paper.pdf"


def _seed_w87(settings, *, pages_total, pages_indexed, pages=88):
    from zjnote.core import store

    conn = store.connect(settings)
    try:
        # B2-06 的覆盖列在部分库/迁移版本里可能还没加（老库口径：`has_cov=False`）。
        # 这里测的是**有覆盖列**的两档判据，缺列就补上（等价于跑过 B2-06 迁移）。
        cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        for name, typ in (("pages_total", "INTEGER"), ("pages_indexed", "INTEGER"),
                          ("partial_pages", "TEXT")):
            if name not in cols:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {name} {typ}")
        conn.execute(
            "INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title, authors_json, "
            "year, has_pdf, pdf_path, doc_type, meta_status, pages_total, pages_indexed) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (_DOC, "auto.multi-agent", "r51-w87", "W87 Sample", '["A"]', 2024, 1,
             str(_PDF), "paper", "confirmed", pages_total, pages_indexed))
        for p in range(1, pages + 1):
            conn.execute("INSERT OR REPLACE INTO page_layout(doc_id, page) VALUES(?,?)",
                         (_DOC, p))
        conn.commit()
    finally:
        conn.close()


def test_w87_undercoverage_must_be_red(settings, monkeypatch):
    from zjnote.qa import tasks

    _seed_w87(settings, pages_total=88, pages_indexed=28)
    monkeypatch.setattr(tasks, "_w87_page_counts", lambda *a, **k: ({}, {}, False))
    rows, fails = tasks.w87_check(settings)
    assert any("W87 全库页覆盖 <98%" in f for f in fails), f"28/88 没判红：{fails}"
    row = next(r for r in rows if r.get("gate") == "W87")
    assert row["under_98"] == 1 and row["coverage_cols"] is True


def test_w87_unreadable_pdf_only_registered_not_red(settings, monkeypatch):
    """读不到页树 ⇒ 单列 `unreadable_pdfs`，**不算 coverage 失败**（但不许静默）。"""
    from zjnote.qa import tasks

    _seed_w87(settings, pages_total=None, pages_indexed=28)
    monkeypatch.setattr(tasks, "_w87_page_counts",
                        lambda *a, **k: ({}, {str(_PDF): "pypdfium2:ModuleNotFoundError"}, False))
    rows, fails = tasks.w87_check(settings)
    assert not [f for f in fails if f.startswith("W87")], f"坏 PDF 不该判红：{fails}"
    unread = next(r for r in rows if r.get("gate") == "W87-unreadable")
    assert unread["n"] == 1 and unread["docs"][0]["doc"] == _DOC
    assert unread["docs"][0]["reason"]


def test_w87_readable_but_pages_total_null_must_be_red(settings, monkeypatch):
    """PDF 能读出页数却没落 `pages_total` ⇒ 仍算失败（提示跑 census），判据不放松。"""
    from zjnote.qa import tasks

    _seed_w87(settings, pages_total=None, pages_indexed=88)
    monkeypatch.setattr(tasks, "_w87_page_counts",
                        lambda *a, **k: ({str(_PDF): 88}, {}, False))
    _rows, fails = tasks.w87_check(settings)
    assert any("pages_total" in f and "census" in f for f in fails), f"census 缺口没判红：{fails}"


def test_w87_full_coverage_passes_without_unreadable_failure(settings):
    from zjnote.qa import tasks

    _seed_w87(settings, pages_total=88, pages_indexed=88)
    rows, fails = tasks.w87_check(settings)
    assert not [f for f in fails if f.startswith("W87")]
    row = next(r for r in rows if r.get("gate") == "W87")
    assert row["under_98"] == 0 and row["pages_total_missing"] == 0


# ---------------------------------------------------------------------------
# ⑤ G-TERMS-FIG：机制验证（红）vs 存量迁移（legacy_pending，不红）
# ---------------------------------------------------------------------------

def _seed_figterms(settings, *, target="踪迹输出", sig="NEW"):
    import json as _json

    data = settings.data_dir
    (data / "glossary").mkdir(parents=True, exist_ok=True)
    (data / "figures" / "d__doc1").mkdir(parents=True, exist_ok=True)
    (data / "glossary" / "d__doc1.json").write_text(
        _json.dumps({"doc_id": "d/doc1", "terms": {"trace": {"zh": "踪迹"}}}),
        encoding="utf-8")
    (data / "figures" / "d__doc1" / "p1.zh.json").write_text(_json.dumps({
        "page": 1, "terms_sig": sig,
        "regions": [{"region_id": "r0",
                     "texts": [{"source": "Trace output", "target": target}]}]}),
        encoding="utf-8")


def _patch_figterms(monkeypatch, *, sig="NEW", replay_rate=1.0, target="踪迹输出",
                   stale=None):
    from zjnote.qa import tasks as _t
    from zjnote.reading import docterms as _dt
    from zjnote.reading import figures as _fig

    sidecar = {"page": 1, "terms_sig": sig,
               "regions": [{"region_id": "r0",
                            "texts": [{"source": "Trace output", "target": target}]}]}
    _stale = (sig != "NEW") if stale is None else bool(stale)
    monkeypatch.setattr(_dt, "load", lambda *a, **k: {"terms": {"trace": {"zh": "踪迹"}}})
    monkeypatch.setattr(_dt, "_fig_sidecars", lambda *a, **k: [(1, sidecar)])
    monkeypatch.setattr(_fig, "_terms_sig", lambda *a, **k: "NEW")
    monkeypatch.setattr(_fig, "stale_figure_pages",
                        lambda *a, **k: ([{"page": 1, "reasons": ["terms_sig"]}]
                                         if _stale else []))
    monkeypatch.setattr(_fig, "_figure_glossary",
                        lambda *a, **k: "- trace → 踪迹")
    monkeypatch.setattr(_t, "_figterms_replay", lambda *a, **k: {
        "doc": "d/doc1", "stale_before": 1, "retranslated": 1, "failed": 0,
        "stale_left": 0, "hit": 1, "consistent": 1, "rate": replay_rate, "ok": True})


def test_figterms_mechanism_closed_loop_green(settings, monkeypatch):
    """存量篇：隔离副本回放补译到 100% + 接线 100% ⇒ 机制闭环，绿（legacy 只登记）。"""
    from zjnote.qa import tasks as _t
    _seed_figterms(settings, target="追踪输出", sig="OLD")
    _patch_figterms(monkeypatch, sig="OLD", replay_rate=1.0)
    row, fails = _t.terms_fig_check(settings)
    assert fails == [], fails
    assert row["replay"]["rate"] == 1.0
    assert row["legacy_hit"] == 1 and row["legacy_pending_docs"] == 1


def test_figterms_migrated_ok_green(settings, monkeypatch):
    """已迁移图页 100% 一致（无 stale 篇 ⇒ 回放跳过，但不许假绿：登记 skipped 原因）。"""
    from zjnote.qa import tasks as _t
    _seed_figterms(settings, target="踪迹输出", sig="NEW")
    _patch_figterms(monkeypatch, sig="NEW", stale=False)
    row, fails = _t.terms_fig_check(settings)
    assert fails == [], fails
    assert row["migrated_rate"] == 1.0
    assert row.get("replay_skipped")


def test_figterms_migrated_mismatch_must_be_red(settings, monkeypatch):
    """已迁移（terms_sig 相符）却仍译成「追踪输出」⇒ 机制层真失败，必须红。"""
    from zjnote.qa import tasks as _t
    _seed_figterms(settings, target="追踪输出", sig="NEW")
    _patch_figterms(monkeypatch, sig="NEW", target="追踪输出", stale=False)
    row, fails = _t.terms_fig_check(settings)
    assert any("已迁移图页术语译名仍不一致" in f for f in fails), fails


def test_figterms_legacy_only_is_pending_not_red(settings, monkeypatch):
    """存量（terms_sig 不符）只登记 legacy_pending，不判失败 —— 机制由回放证明。"""
    from zjnote.qa import tasks as _t
    _seed_figterms(settings, target="追踪输出", sig="OLD")
    _patch_figterms(monkeypatch, sig="OLD")
    row, fails = _t.terms_fig_check(settings)
    assert fails == [], fails
    assert row["legacy_hit"] == 1 and row["legacy_pending_docs"] == 1


def test_figterms_replay_not_100_must_be_red(settings, monkeypatch):
    """隔离回放（机制在副本里补译）没到 100% ⇒ 机制没闭环，必须红。"""
    from zjnote.qa import tasks as _t
    _seed_figterms(settings, target="追踪输出", sig="OLD")
    _patch_figterms(monkeypatch, sig="OLD", replay_rate=0.9, target="追踪输出")
    _row, fails = _t.terms_fig_check(settings)
    assert any("隔离回放补译后一致率" in f for f in fails), fails


# ---------------------------------------------------------------------------
# ⑥ W78-d：机制验证（红）vs 存量迁移（legacy_pending，不红）
# ---------------------------------------------------------------------------

def _seed_w78d(settings, monkeypatch, *, stale_pages=(), not_done=(),
               explain_terms=("trace",), mech_covered=("trace",)):
    import json as _json
    from zjnote.reading import docterms as _dt
    from zjnote.reading import translate as _tr

    data = settings.data_dir
    (data / "glossary").mkdir(parents=True, exist_ok=True)
    (data / "glossary" / "d__doc1.json").write_text(
        _json.dumps({"doc_id": "d/doc1", "terms": {"trace": {"zh": "踪迹"}}}),
        encoding="utf-8")
    (data / "translations" / "d__doc1").mkdir(parents=True, exist_ok=True)
    (data / "translations" / "d__doc1" / "p1.json").write_text(_json.dumps({
        "page": 1,
        "blocks": [{"target": "译文", "explain": [{"term": t} for t in explain_terms]}]}),
        encoding="utf-8")
    monkeypatch.setattr(_dt, "enabled", lambda *a, **k: True)
    monkeypatch.setattr(_dt, "load", lambda *a, **k: {"terms": {"trace": {"zh": "踪迹"}}})
    monkeypatch.setattr(_dt, "first_occurrence",
                        lambda *a, **k: {"trace": {"page": 1, "block_id": "b0"}})
    monkeypatch.setattr(_dt, "doc_report", lambda *a, **k: {
        "pages": 1, "terms": 1, "instructed": 1, "instructed_dup": [],
        "instructed_not_done": list(not_done), "stale_pages": list(stale_pages)})
    monkeypatch.setattr(_tr, "glossary", lambda *a, **k: {})
    monkeypatch.setattr(_tr, "glossary_for", lambda *a, **k: "")
    monkeypatch.setattr(_tr, "doc_lang", lambda *a, **k: "en")
    monkeypatch.setattr(_tr, "translate_page", lambda *a, **k: {
        "blocks": [{"explain": [{"term": t} for t in mech_covered]}], "explain_ver": 1})


def test_w78d_migrated_clean_green(settings, monkeypatch):
    from zjnote.qa import tasks as _t
    _seed_w78d(settings, monkeypatch)
    rows, fails = _t.w78d_check(settings, ROOT)
    assert fails == [], fails
    assert rows[0]["mechanism"]["rate"] == 1.0


def test_w78d_mechanism_not_closed_must_be_red(settings, monkeypatch):
    """当前版面跑 translate_page 也不解释首现术语 ⇒ 机制没闭环，必须红。"""
    from zjnote.qa import tasks as _t
    _seed_w78d(settings, monkeypatch, mech_covered=())
    _rows, fails = _t.w78d_check(settings, ROOT)
    assert any("机制没闭环" in f for f in fails), fails


def test_w78d_legacy_page_pending_not_red(settings, monkeypatch):
    """旧译文页（stale_pages 非空）只标 legacy_pending，不判失败。"""
    from zjnote.qa import tasks as _t
    _seed_w78d(settings, monkeypatch, stale_pages=(1,), not_done=("trace",))
    rows, fails = _t.w78d_check(settings, ROOT)
    assert fails == [], fails
    assert rows[0]["legacy_pending"]["pages"] == 1


def test_w78d_genuine_gap_on_migrated_doc_must_be_red(settings, monkeypatch):
    """非存量（无 stale、explain 覆盖完整）却仍漏解释 ⇒ 机制真失败，必须红。"""
    from zjnote.qa import tasks as _t
    _seed_w78d(settings, monkeypatch, stale_pages=(), not_done=("trace",))
    _rows, fails = _t.w78d_check(settings, ROOT)
    assert any("已迁移页里的术语没被指令解释" in f for f in fails), fails
