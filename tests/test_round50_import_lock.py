"""r50 / B1-01：`index_document(with_pdf=True)` 的写事务拆分回归测试。

背景（第四十九轮 §2.1，实测见 `.work/r49/analysis/import-ux-startup.md`）：
旧实现顺序 `DELETE FROM chunks`（隐式 BEGIN → 拿 SQLite 写锁）→ `extract_pdf()`
（上限 120 s）→ 最后 commit —— 写锁被持有整段抽取时间（72 页 8.0–9.7 s），
期间任何写（`jobs.submit/progress`）都被挡住；真库撞满 30 s → `database is locked`。

本文件钉四件事：
  ① 慢抽取（sleep 9 s）期间，外部写者（与 `jobs._persist` 同一条 INSERT）等待 <1 s；
  ② 抽取结束后的**写窗口** <0.3 s（短事务，抽取确实在事务之外）；
  ③ 抽取失败时**旧 chunks 原样保留**（不删旧数据），但 `documents` 行仍在 + `EXTRACT_FAILURES` 可见；
  ④ **没有 PDF 文件**时（`with_pdf=True` 但 `pdf is None`）note/meta 块仍刷新并落库；
  ⑤ 并发两次 `index_document` 不产生重复块（chunk_id 确定性 + INSERT OR REPLACE）。

全部离线、只写 tmp 库（`settings` fixture）。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

DOC = "model-perf/2025-wang-moe-routing"


def _counts(settings) -> dict:
    conn = sqlite3.connect(str(settings.db_path))
    try:
        total = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?", (DOC,)).fetchone()[0]
        pdf = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=? AND source_type='pdf'",
                           (DOC,)).fetchone()[0]
        note = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?"
                            " AND source_type='note_llm'", (DOC,)).fetchone()[0]
    finally:
        conn.close()
    return {"total": total, "pdf": pdf, "note": note}


def test_slow_extract_does_not_block_writers(settings, monkeypatch):
    """抽取（9 s）期间外部写者必须能立刻写入；抽取之后的写窗口 <0.3 s。

    旧实现下这两条都会红：写锁从 DELETE 一直持到 commit（整个抽取期间），
    外部 INSERT 实测被挡 6.5–8.2 s。
    """
    from zjnote.rag import index

    # 先真建一次（拿到旧 chunks 的基线，也让 documents 行存在）
    assert index.index_document(settings, DOC, with_pdf=True) > 0
    db = str(settings.db_path)
    real_extract = index.extract_pdf
    started = threading.Event()
    probe: dict = {}

    def _slow_extract(pdf_path, timeout=120):
        res = real_extract(pdf_path, timeout)      # 真实抽取（1 页小 PDF，毫秒级）
        started.set()
        time.sleep(9.0)                            # 模拟"慢抽取/冷启动大 PDF"
        probe["extract_end"] = time.time()
        return res

    monkeypatch.setattr(index, "extract_pdf", _slow_extract)

    def _outside_writer() -> None:
        """复刻 `jobs._persist` 的那条 INSERT（外部进程/线程，timeout=5）。"""
        started.wait(timeout=15)
        t0 = time.time()
        conn = sqlite3.connect(db, timeout=5)
        try:
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                         ("r50-b1-01-probe", "1"))
            conn.commit()
            probe["ok"] = True
        except Exception as e:                                     # noqa: BLE001
            probe["err"] = f"{type(e).__name__}: {e}"
        finally:
            conn.close()
        probe["wait_s"] = time.time() - t0

    th = threading.Thread(target=_outside_writer, name="r50-outside-writer")
    th.start()
    t0 = time.time()
    n = index.index_document(settings, DOC, with_pdf=True)
    elapsed = time.time() - t0
    th.join(timeout=25)

    assert n > 0
    assert elapsed >= 8.5, f"慢抽取没有被真正跑完（{elapsed:.2f}s）"
    assert probe.get("ok") is True, f"外部写者失败：{probe.get('err')}"
    assert probe["wait_s"] < 1.0, (
        f"抽取期间外部写者被挡住 {probe['wait_s']:.2f}s —— 写事务没有移出抽取区间")
    write_window = time.time() - float(probe["extract_end"])
    assert write_window < 0.3, f"抽取后的写窗口 {write_window:.3f}s 超过 0.3s（事务不够短）"


def test_extract_failure_keeps_old_chunks(settings, monkeypatch):
    """抽取失败（`extract_pdf` 返回空 pages）时：不删旧 chunks，但 documents 行仍要补。

    `extract_pdf` 自己吞异常/超时后返回 `{"pages": [], "warnings": [...]}`（不抛），
    旧实现在这种情况下会照样 DELETE+提交 note/meta 块；v1.47.0 起先判定失败 → 一个字节都不写。
    """
    from zjnote.rag import index

    assert index.index_document(settings, DOC, with_pdf=True) > 0
    before = _counts(settings)
    assert before["pdf"] > 0 and before["note"] > 0

    conn = sqlite3.connect(str(settings.db_path))
    try:
        rows_before = conn.execute(
            "SELECT chunk_id, text FROM chunks WHERE doc_id=? ORDER BY chunk_id",
            (DOC,)).fetchall()
        conn.execute("DELETE FROM documents WHERE doc_id=?", (DOC,))
        conn.commit()
    finally:
        conn.close()

    # v1.47.0（B2-06）：`index_document` 的抽取入口改成 `extract_for_index`
    # （= pdfplumber → 页覆盖校验 → pypdfium2/OCR 兜底）。**不能再 patch `extract_pdf`**：
    # 那样只是"pdfplumber 零页"，新兜底会用 pypdfium2 把这一页救回来（正是 B2-06 想要的），
    # 于是"抽取失败"根本造不出来。这里 patch 统一入口，语义仍是"整条链路失败"。
    monkeypatch.setattr(index, "extract_for_index",
                        lambda settings, doc_id, pdf_path, timeout=120: {
                            "pages": [], "warnings": ["模拟超时"],
                            "coverage": {"pages_total": 0, "pages_indexed": 0,
                                         "partial_pages": [], "extract_failed": True}})
    n = index.index_document(settings, DOC, with_pdf=True)
    assert n == 0, "抽取失败时不许报出块数（什么都没写）"
    from zjnote.rag import index as _idx
    assert _idx.EXTRACT_FAILURES.get(DOC, 0) >= 1, "抽取失败没有任何可观测信号（静默）"
    after = _counts(settings)
    assert after == before, f"抽取失败却改动了旧 chunks：{before} → {after}"
    conn = sqlite3.connect(str(settings.db_path))
    try:
        rows_after = conn.execute(
            "SELECT chunk_id, text FROM chunks WHERE doc_id=? ORDER BY chunk_id", (DOC,)).fetchall()
        doc_row = conn.execute("SELECT COUNT(*) FROM documents WHERE doc_id=?",
                               (DOC,)).fetchone()[0]
    finally:
        conn.close()
    assert rows_after == rows_before, "抽取失败时旧 chunks 被改写/删除了"
    assert doc_row == 1, "抽取失败时 documents 行没有补写（文献池/分类会看不到这篇）"


def test_no_pdf_file_still_refreshes_note_and_meta_chunks(settings):
    """分支②：`with_pdf=True` 但**没有 PDF 文件** → note/meta 块必须刷新并落库。

    旧实现在 `own` 连接下少了这次 commit（DELETE+INSERT 随 close 回滚），属于历史缺陷；
    v1.47.0 按"功能不损失"补齐：没有 PDF 不该影响笔记块的索引刷新（Zotero 元数据条目 /
    meta-only 文档的笔记更新走的就是这条）。
    """
    import json as _json
    from pathlib import Path as _P

    from zjnote.rag import index

    root = _P(settings.library_root)
    pdir = root / "papers" / "model-perf" / "r50-nopdf"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "meta.json").write_text(_json.dumps({
        "id": "r50-nopdf", "title": "No PDF Note Refresh Probe", "authors": ["Probe Author"],
        "year": 2026, "venue": "Test Venue"}, ensure_ascii=False), encoding="utf-8")
    (pdir / "note.md").write_text("---\ntitle: x\n---\n\n## TL;DR\n这是一条没有 PDF 的笔记。\n",
                                  encoding="utf-8")
    doc = "model-perf/r50-nopdf"
    assert index.F.pdf_path(settings, "model-perf", "r50-nopdf") is None

    n = index.index_document(settings, doc, with_pdf=True)
    assert n >= 2, f"没有 PDF 时 note/meta 块没有刷新（返回 {n}）"
    conn = sqlite3.connect(str(settings.db_path))
    try:
        rows = conn.execute("SELECT source_type, text FROM chunks WHERE doc_id=?",
                            (doc,)).fetchall()
    finally:
        conn.close()
    kinds = {r[0] for r in rows}
    assert "note_llm" in kinds and "meta" in kinds, f"没有 PDF 时块没有落库：{kinds}"
    assert any("没有 PDF 的笔记" in r[1] for r in rows)


def test_with_pdf_false_path_still_returns_note_chunks(settings):
    """`with_pdf=False` 路径不变：不抽 PDF、不抛，返回 note/meta 块数。"""
    from zjnote.rag import index

    n = index.index_document(settings, DOC)          # 默认 with_pdf=False
    assert n >= 1                                    # 至少一条 note 块


def test_concurrent_index_document_has_no_duplicate_chunks(settings, monkeypatch):
    """并发两次单篇索引：chunk_id 确定性 + INSERT OR REPLACE ⇒ 不产生重复块。"""
    from zjnote.rag import index

    assert index.index_document(settings, DOC, with_pdf=True) > 0
    one = _counts(settings)

    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(index.index_document, settings, DOC, **{"with_pdf": True})
                for _ in range(2)]
        for f in futs:
            f.result(timeout=120)

    two = _counts(settings)
    assert two == one, f"并发索引产生了重复/多余的块：{one} → {two}"
    conn = sqlite3.connect(str(settings.db_path))
    try:
        total = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?", (DOC,)).fetchone()[0]
        distinct = conn.execute("SELECT COUNT(DISTINCT chunk_id) FROM chunks WHERE doc_id=?",
                                (DOC,)).fetchone()[0]
    finally:
        conn.close()
    assert total == distinct
