"""r50 / B1-12：`index_document` 的提交口径 —— 自开连接提交、共享连接不提交。

背景（`.work/r50/analysis/b1-backend.md` §5 实测）：B1-01 拆分写事务时沿用了旧口径
"分支①（`with_pdf=False`）函数不提交、靠调用方提交"，但现网调用方 `notes_gen`/`note_fix`
传的是 `conn=None` 且自己不提交 ⇒ 函数返回 2 块、新连接查 0 块（note/meta 块**从未落库**）。
修法：**只**在 `own=True`（函数自己开的连接）时、每条返回路径前 `commit()`；调用方传入
`conn` 的共享连接保持不提交（事务边界归调用方）——这是与旧语义的唯一区别。

本文件钉五件事：
  ① own 连接（`with_pdf=False`）：返回即落库，独立新连接查得到 note/meta 块 + documents 行；
  ② 共享连接：调用后**不提交**（新连接查不到、`conn.in_transaction` 仍为真、调用方在调用前
     挂起的写入也不会被本函数顺手提交），调用方 commit 后才可见；
  ③ `with_pdf=True` 四分支（B1-01 语义）不回退：无 PDF 刷新 note/meta 并落库；抽取成功
     note/meta/pdf 块 + page_layout + 覆盖字段全量落库；抽取失败旧块**逐行不动** +
     `EXTRACT_FAILURES` 可见且 documents 行/覆盖字段仍落库（分支④ own 连接提交）；
  ④ 只读区间（`_writes.readonly_active()`）：**文件零写**（note/meta/PDF 字节+mtime 不变）、
     区间不泄漏；DB 写入沿用既有口径（只读区间约束的是文件落盘，不是索引写库）；
  ⑤ 只读（`mode=ro`）连接：报**可读**的 `sqlite3.OperationalError`（`attempt to write a
     readonly database`），不许 AttributeError / ProgrammingError 裸崩；commit 空操作不抛。
全部离线、只写 tmp 库（`settings` fixture），不碰用户真库。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

DOC = "model-perf/2025-wang-moe-routing"
NOPDF = "model-perf/r50-b112-nopdf"


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------

def _fresh_rows(settings, doc: str) -> list[sqlite3.Row]:
    """**独立新连接**读块（证明前一次调用确实提交了，而不是同连接可见）。"""
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            "SELECT chunk_id, source_type, page, text FROM chunks WHERE doc_id=?"
            " ORDER BY chunk_id", (doc,)).fetchall()
    finally:
        conn.close()


def _kinds(rows) -> set[str]:
    return {r["source_type"] for r in rows}


def _fresh_scalar(settings, sql: str, args=()) -> object:
    conn = sqlite3.connect(str(settings.db_path))
    try:
        row = conn.execute(sql, args).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _make_nopdf_paper(settings) -> str:
    """造一篇**没有 PDF 文件**的 meta-only 论文（Zotero 元数据条目 / 笔记更新走这条）。"""
    domain, pid = NOPDF.split("/")
    pdir = Path(settings.papers_dir) / domain / pid
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "meta.json").write_text(json.dumps({
        "id": pid, "title": "B1-12 No-PDF Note Refresh Probe", "authors": ["Probe Author"],
        "year": 2026, "venue": "Test Venue"}, ensure_ascii=False), encoding="utf-8")
    (pdir / "note.md").write_text(
        "---\ntitle: x\n---\n\n## TL;DR\n这是一条没有 PDF 的笔记（B1-12 探针）。\n",
        encoding="utf-8")
    return NOPDF


def _snapshot(root: Path) -> dict:
    """目录快照（相对路径 → 大小/mtime_ns/sha256），用于断言"零文件写"。"""
    out: dict = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (
                st.st_size, st.st_mtime_ns,
                hashlib.sha256(p.read_bytes()).hexdigest())
    return out


# ---------------------------------------------------------------------------
# ① own 连接：返回即落库（B1-12 的核心修复）
# ---------------------------------------------------------------------------

def test_own_connection_commits_note_and_meta_chunks(settings):
    """`with_pdf=False` + `conn=None`（自开连接）：函数返回后**新连接**必须查得到块。

    旧实现返回 2 块但一提交都不做，`close()` 时回滚 ⇒ 新连接查 0 块
    （`notes_gen`/`note_fix` 的 note/meta 块因此从未落库）。
    """
    from zjnote.rag import index

    n = index.index_document(settings, DOC)          # 默认 conn=None + with_pdf=False
    assert n >= 2, f"note/meta 块数异常（返回 {n}）"

    rows = _fresh_rows(settings, DOC)
    kinds = _kinds(rows)
    assert "note_llm" in kinds, f"note 块没有落库（新连接只看到 {kinds}）"
    assert "meta" in kinds, f"meta 块没有落库（新连接只看到 {kinds}）"
    assert len(rows) == n, f"返回块数 {n} 与新连接实际可见块数 {len(rows)} 不一致（未提交）"
    assert any("负载均衡的 MoE 路由" in r["text"] for r in rows), "note 块内容缺失"
    # documents 行同样必须落库（文献池/分类/切片都靠它）
    assert _fresh_scalar(settings, "SELECT COUNT(*) FROM documents WHERE doc_id=?",
                         (DOC,)) == 1


# ---------------------------------------------------------------------------
# ② 共享连接：不提交，事务边界归调用方
# ---------------------------------------------------------------------------

def test_shared_connection_not_committed_until_caller(settings):
    """`conn=` 传入时函数**不提交**：新连接查不到；调用方 commit 后才可见。"""
    from zjnote.core import store
    from zjnote.rag import index

    conn = store.connect(settings)
    try:
        # 调用方自己挂起一条写入：本函数不得替调用方提前提交半截事务
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                     ("r50-b1-12-caller-probe", "1"))
        n = index.index_document(settings, DOC, conn=conn, with_pdf=False)
        assert n >= 2
        assert conn.in_transaction is True, (
            "共享连接上的写入必须仍在事务中（函数自己 commit 了 ⇒ 事务边界被抢）")

        # 独立新连接：两个来源的未提交写入都看不到
        assert _fresh_rows(settings, DOC) == [], "共享连接未 commit，新连接却看到了块"
        assert _fresh_scalar(settings, "SELECT COUNT(*) FROM settings WHERE key=?",
                             ("r50-b1-12-caller-probe",)) == 0, (
            "函数替调用方提交了挂起的写入（ensure_document_row 抢事务边界）")

        # 调用方决定事务边界：提交后两个写入一起可见
        conn.commit()
    finally:
        conn.close()

    rows = _fresh_rows(settings, DOC)
    assert len(rows) == n
    assert {"note_llm", "meta"} <= _kinds(rows)
    assert _fresh_scalar(settings, "SELECT COUNT(*) FROM settings WHERE key=?",
                         ("r50-b1-12-caller-probe",)) == 1


# ---------------------------------------------------------------------------
# ③ `with_pdf=True` 四分支不打回退（复用 B1-01 语义）
# ---------------------------------------------------------------------------

def test_branch2_no_pdf_file_still_commits_note_and_meta(settings):
    """分支②：`with_pdf=True` 但**没有 PDF 文件** → note/meta 刷新并提交（own 连接）。"""
    from zjnote.rag import index

    doc = _make_nopdf_paper(settings)
    assert index.F.pdf_path(settings, "model-perf", NOPDF.split("/")[1]) is None

    n = index.index_document(settings, doc, with_pdf=True)
    assert n >= 2, f"没有 PDF 时 note/meta 块没有刷新（返回 {n}）"
    rows = _fresh_rows(settings, doc)
    assert len(rows) == n
    assert {"note_llm", "meta"} <= _kinds(rows), f"分支②没有落库：{_kinds(rows)}"
    assert any("没有 PDF 的笔记" in r["text"] for r in rows)


def test_branch3_extract_success_writes_full_set(settings):
    """分支③：有 PDF + 抽取成功 → note/meta/pdf 块 + page_layout + 覆盖字段全量落库。"""
    from zjnote.rag import index

    n = index.index_document(settings, DOC, with_pdf=True)
    assert n > 0
    rows = _fresh_rows(settings, DOC)
    kinds = _kinds(rows)
    assert {"note_llm", "meta", "pdf"} <= kinds, f"抽取成功却缺块类型：{kinds}"
    assert len(rows) == n
    assert _fresh_scalar(settings, "SELECT COUNT(DISTINCT page) FROM page_layout WHERE doc_id=?",
                         (DOC,)) >= 1
    row = _fresh_scalar(settings, "SELECT pages_total FROM documents WHERE doc_id=?", (DOC,))
    assert int(row or 0) >= 1, "分支③没有写页覆盖字段"


def test_branch4_extract_failure_keeps_old_chunks_and_commits_observability(settings, monkeypatch,
                                                                            capsys):
    """分支④：抽取失败 → 旧块**逐行不动** + `EXTRACT_FAILURES` 可见 + documents 行/覆盖落库。

    注意：v1.47.0（B2-06）把抽取入口换成 `extract_for_index`（pdfplumber → 页覆盖校验 →
    pdfium/OCR 兜底），所以 patch 统一入口才是真正的"整条链路失败"。
    """
    from zjnote.rag import index

    assert index.index_document(settings, DOC, with_pdf=True) > 0       # 先建旧块
    before = _fresh_rows(settings, DOC)
    assert {"note_llm", "meta", "pdf"} <= _kinds(before)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.execute("DELETE FROM documents WHERE doc_id=?", (DOC,))
        conn.commit()
    finally:
        conn.close()

    index.EXTRACT_FAILURES.clear()
    monkeypatch.setattr(index, "extract_for_index",
                        lambda settings, doc_id, pdf_path, timeout=120: {
                            "pages": [], "warnings": ["模拟超时"],
                            "coverage": {"pages_total": 0, "pages_indexed": 0,
                                         "partial_pages": [], "extract_failed": True}})
    n = index.index_document(settings, DOC, with_pdf=True)
    assert n == 0, "抽取失败时不许报出块数（什么都没写）"
    assert index.EXTRACT_FAILURES.get(DOC, 0) == 1, "抽取失败没有可观测信号（静默）"
    assert "抽取失败" in capsys.readouterr().out, "抽取失败必须打印一行日志（不静默）"

    after = _fresh_rows(settings, DOC)
    assert after == before, "抽取失败却改动了旧 chunks（应逐行原样保留）"
    # 分支④ own 连接也要提交：documents 行 + 覆盖字段必须让新连接看得见（B2-06 不静默）
    assert _fresh_scalar(settings, "SELECT COUNT(*) FROM documents WHERE doc_id=?",
                         (DOC,)) == 1, "抽取失败时 documents 行没有落库"
    cov = _fresh_scalar(settings, "SELECT pages_total FROM documents WHERE doc_id=?", (DOC,))
    assert int(cov or 0) == 0, "抽取失败的页覆盖字段没有落库（W87 看不到）"


# ---------------------------------------------------------------------------
# ④ 只读区间：文件零写 + 不泄漏（DB 沿用既有口径）
# ---------------------------------------------------------------------------

def test_readonly_interval_is_zero_file_write(settings):
    """`_writes.readonly()` 区间内：索引路径**不写任何文件**、区间不泄漏。

    只读区间约束的是**文件落盘**（侧车/块缓存/渲染缓存等写原语），不是索引写库；
    本用例同时锁住"区间在调用期间保持、退出后 depth 归零"（conftest 会检查泄漏）。
    """
    from zjnote.reading import _writes
    from zjnote.rag import index

    pdir = Path(settings.papers_dir) / "model-perf" / "2025-wang-moe-routing"
    before = _snapshot(pdir)
    assert before, "前置：论文目录不为空"
    assert not _writes.readonly_active(), "前置：不得已处于只读区间"

    with _writes.readonly():
        assert _writes.readonly_active(), "前置：只读区间没有生效"
        n = index.index_document(settings, DOC, with_pdf=False)
        assert _writes.readonly_active(), (
            "索引路径把只读区间提前退出了（depth 被改写）—— 调用方后续写原语会被放行")

    assert not _writes.readonly_active(), "只读区间退出后 depth 没有归零（泄漏到后续测试）"
    assert n >= 2
    assert _snapshot(pdir) == before, (
        "只读区间内发生了文件写（note/meta/PDF 的文件集合、size、mtime、sha256 必须全不变）")
    # DB 口径沿用既有：own 连接照常提交（只读区间不改变索引写库语义）
    assert len(_fresh_rows(settings, DOC)) == n


# ---------------------------------------------------------------------------
# ⑤ 只读（mode=ro）连接：可读错误，不许裸崩
# ---------------------------------------------------------------------------

def test_readonly_ro_connection_fails_readably(settings):
    """把 `store.connect(readonly=True)` 当共享连接传进来：报可读的 OperationalError。

    Lead 口径：要么正常、要么给出可读错误；`commit()` 对只读连接是空操作（不写），
    真正拒绝发生在第一条写语句，异常类型必须是 `sqlite3.OperationalError`
    （`attempt to write a readonly database`），不许 AttributeError/ProgrammingError 裸崩。
    """
    from zjnote.core import store
    from zjnote.rag import index

    ro = store.connect(settings, readonly=True)
    try:
        ro.commit()                                  # 空事务 commit 不得抛（不写库）
        with pytest.raises(sqlite3.OperationalError) as ei:
            index.index_document(settings, DOC, conn=ro, with_pdf=False)
    finally:
        ro.close()

    msg = str(ei.value).lower()
    assert "readonly" in msg or "只读" in msg, f"错误信息不可读（无法定位是只读连接）：{ei.value}"
