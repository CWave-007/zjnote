"""R50-B1-08：FTS 一致性（失同步检测/重建/降级可见）——MC02-H3 + MC03-H2 回归。

背景（实测证据 `.work/r50/evidence/mc-a-03-mc02-fault.txt` D6 /
`mc-a-04-mc03-fault.txt` E4）：
  · `fts_repair` 旧判据 `COUNT(chunks_fts)`：`chunks_fts` 是 external-content FTS5 表
    （`content='chunks'`），该计数**恒等于** `COUNT(chunks)` —— 索引被清空时它也相等，
    于是 repaired=0、检索永久静默 0，ask 只答"知识库中未检索到相关片段"；
  · 正确口径 = 逐 rowid 比对 `chunks` 与 `chunks_fts_docsize`（fts5 默认 columnsize=1，
    每个已索引 rowid 一行）；`integrity-check` 对"索引被清空/部分丢行"**不会报错**（实测），
    所以不能只靠它。

本文件钉住：① 旧口径确实失明（防回退）；② 新口径能红能绿；③ 失同步时
`/search`/ask 显式降级（不许静默空）；④ 启动自愈入口有预算/有日志。
"""
from __future__ import annotations

import pytest


TEXTS = [
    "co-packaged optics engine 51.2T switches for datacenter interconnect",
    "silicon photonics modulator with low drive voltage and high bandwidth",
    "mixture of experts routing in large language models",
]


def _mk_lib(tmp_path):
    """建一个最小库（真表 + 触发器 + FTS），直接插 3 个块。"""
    from zjnote.config import load_settings
    from zjnote.core import store

    s = load_settings(root=tmp_path / "lib", ignore_env=True)
    store.migrate(s, store.connect(s))
    conn = store.connect(s)
    import json as _json
    for i, txt in enumerate(TEXTS):
        conn.execute(
            "INSERT INTO chunks(chunk_id, doc_id, source_path, page, char_start, char_end,"
            " kind, source_type, heading, text) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"c{i}", f"lib.doc/{i}", "lib.pdf", 1, 0, len(txt), "pdf", "pdf", "", txt))
        # verify() 的锚点抽样要求 pdf 块的 char 区间落在 page_layout 行区间内
        conn.execute(
            "INSERT OR REPLACE INTO page_layout(doc_id, page, lines_json)"
            " VALUES(?,?,?)",
            (f"lib.doc/{i}", 1, _json.dumps(
                [{"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 0.1, "ce": len(txt) + 2}])))
    conn.commit()
    return s, conn


def _desync(conn) -> None:
    """真实事故形态（D6）：FTS 索引被整体清空（delete-all），chunks 原样在库。"""
    conn.execute("DELETE FROM chunks_fts")
    conn.commit()


# ---------------------------------------------------------------------------
# ① 旧口径失明（回归证明）+ 新口径正确
# ---------------------------------------------------------------------------

def test_count_chunks_fts_is_blind_after_desync(tmp_path):
    """钉 MC02-H3：`COUNT(chunks_fts)` 在失同步后仍然等于 `COUNT(chunks)`（旧判据永远判绿）。"""
    from zjnote.core import store

    s, conn = _mk_lib(tmp_path)
    try:
        before = store.fts_consistency(conn)
        assert before["ok"] and before["missing"] == 0

        _desync(conn)
        n_fts = int(conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0])
        n_chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        # 旧判据：恒等 ⇒ fts_repair 的 `before >= total` 永远成立、repaired=0
        assert n_fts == n_chunks == len(TEXTS)
        # 新判据：立刻看出全部丢失
        cons = store.fts_consistency(conn)
        assert cons["ok"] is False
        assert cons["missing"] == len(TEXTS)
        assert cons["indexed"] == 0
        assert cons["criterion"] == "docsize-rowid"
    finally:
        conn.close()


def test_integrity_check_alone_cannot_detect_content_desync(tmp_path):
    """`integrity-check` 只校验索引内部一致性：索引被清空时它照样返回 ok（所以不是判据）。"""
    from zjnote.core import store

    s, conn = _mk_lib(tmp_path)
    try:
        assert store.fts_integrity_check(conn) == "ok"
        _desync(conn)
        assert store.fts_integrity_check(conn) == "ok"   # 实测：不报错
        assert store.fts_consistency(conn, deep=True)["ok"] is False   # 但 rowid 比对能红
    finally:
        conn.close()


def test_fts_repair_rebuilds_and_converges(tmp_path):
    """新 `fts_repair`：失同步 ⇒ rebuilt=True、missing_after=0；再跑一次幂等（不重建）。"""
    from zjnote.core import store

    s, conn = _mk_lib(tmp_path)
    try:
        _desync(conn)
        logs: list[str] = []
        rep = store.fts_repair(conn, log=logs.append)
        assert rep["rebuilt"] is True, rep
        assert rep["missing_before"] == len(TEXTS)
        assert rep["missing_after"] == 0
        assert rep["indexed"] if "indexed" in rep else True
        assert any("失同步" in x or "rebuild" in x for x in logs), logs

        cons = store.fts_consistency(conn)
        assert cons["ok"] and cons["missing"] == 0 and cons["indexed"] == len(TEXTS)

        rep2 = store.fts_repair(conn, log=logs.append)
        assert rep2["rebuilt"] is False and rep2["repaired"] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ② 降级可见：/search 与 ask 不许静默空
# ---------------------------------------------------------------------------

def test_search_degrades_visibly_when_desynced(tmp_path):
    from zjnote.core import store
    from zjnote.rag import retrieve

    s, conn = _mk_lib(tmp_path)
    try:
        good = retrieve.search(s, "co-packaged optics", limit=5, conn=conn)
        assert good, "基线应有命中"
        _desync(conn)
        diag: dict = {}
        hits = retrieve.search(s, "co-packaged optics", limit=5, conn=conn, diag=diag)
        assert hits == []
        assert diag["degraded"] is True
        assert "失同步" in diag["degraded_reason"]
        assert "verify --fix" in diag["degraded_reason"]
    finally:
        conn.close()


def test_cjk_fallback_results_flagged_degraded_when_desynced(tmp_path):
    """中文短词会走 LIKE 兜底（扫 chunks，不经 FTS）——失同步时它仍能出结果，
    但结果不完整，必须标 degraded，不许"看起来正常"。"""
    from zjnote.core import store
    from zjnote.rag import retrieve

    s, conn = _mk_lib(tmp_path)
    try:
        _desync(conn)
        diag: dict = {}
        hits = retrieve.search(s, "co-packaged optics 的交换容量", limit=5, conn=conn, diag=diag)
        assert hits, "LIKE 兜底应仍能扫到 chunks"
        assert diag["degraded"] is True
        assert "失同步" in diag["degraded_reason"]
        assert "兜底扫描" in diag["degraded_reason"]
    finally:
        conn.close()


def test_ask_reports_degraded_instead_of_not_found(tmp_path):
    """MC03-H2：chunks 在库但 FTS 空时，ask 必须说"索引失同步"，不是"知识库中未检索到"。"""
    from zjnote.core import store
    from zjnote.rag import answer

    s, conn = _mk_lib(tmp_path)
    try:
        _desync(conn)
        # 纯英文查询：不会触发中文短词 LIKE 兜底（那条路径确实还能扫 chunks，见下一个测试）
        ans = answer.ask(s, "co-packaged optics capacity", limit=3, llm=object(),
                         use_rewrite=False, use_rerank=False)
        assert ans.refused is True
        assert ans.degraded is True
        assert ans.degraded_reason, "降级必须带原因"
        assert "失同步" in ans.degraded_reason
        assert ans.unanswered != "知识库中未检索到相关片段。"
        assert "失同步" in ans.unanswered
        data = ans.as_dict()
        assert data["degraded"] is True and data["degraded_reason"]
        assert data["retrieval_diag"].get("budget_s")     # 诊断字段只增
    finally:
        conn.close()


def test_api_search_exposes_degraded_fields(tmp_path, monkeypatch):
    """`/api/v1/search` 响应必须带 degraded/degraded_reason（只增字段，不删旧字段）。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.core import store

    s, conn = _mk_lib(tmp_path)
    try:
        _desync(conn)
        app = create_app(s, readonly=True)
        client = TestClient(app)
        r = client.get("/api/v1/search", params={"q": "co-packaged optics", "limit": 5})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["count"] == 0 and body["results"] == []
        assert body["degraded"] is True
        assert "失同步" in body["degraded_reason"]
        # 旧字段不变
        assert set(body) >= {"query", "count", "results"}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ③ 启动/verify 自愈入口（有预算、有日志）
# ---------------------------------------------------------------------------

def test_repair_fts_if_needed_repairs_and_respects_budget(tmp_path):
    from zjnote.core import store
    from zjnote.rag import index

    s, conn = _mk_lib(tmp_path)
    conn.close()
    conn = store.connect(s)
    try:
        _desync(conn)
    finally:
        conn.close()

    logs: list[str] = []
    rep = index.repair_fts_if_needed(s, budget_rows=0, log=logs.append)
    assert rep["rebuilt"] is False
    assert rep["ok"] is False
    assert "预算" in rep["skipped_reason"]
    assert any("预算" in x for x in logs)

    logs.clear()
    rep = index.repair_fts_if_needed(s, budget_rows=100000, log=logs.append)
    assert rep["rebuilt"] is True, rep
    assert rep["missing_after"] == 0
    assert any("rebuild" in x for x in logs), logs

    conn = store.connect(s)
    try:
        assert store.fts_consistency(conn)["ok"] is True
    finally:
        conn.close()


def test_index_verify_flags_and_fixes_desync(tmp_path):
    from zjnote.core import store
    from zjnote.rag import index

    s, conn = _mk_lib(tmp_path)
    try:
        _desync(conn)
    finally:
        conn.close()
    r = index.verify(s, sample=1)
    assert r["ok"] is False
    assert r["checks"]["fts"]["missing"] == len(TEXTS)
    assert r["checks"]["fts_mismatch"]

    r2 = index.verify(s, sample=1, fix=True)
    assert r2["ok"] is True, r2
    assert r2["checks"]["fts_repair"]["rebuilt"] is True
    assert r2["checks"]["fts"]["missing"] == 0
