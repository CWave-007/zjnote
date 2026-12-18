"""第四十九轮 / B2-06：**PDF 页覆盖校验 + 兜底链**（MC-02 / 真库 CNKI 案例）。

钉住 task-52 的五组验收（全部离线、只写 tmp 库、不碰真库）：

1. **88 页合成件**（前 28 页有真实文本层、后 60 页图像型）：
   pdfplumber 只认 28 页有文本 → 覆盖 31.8% < 98% ⇒ 必须进兜底；
   兜底链 = pypdfium2 文本层 → 渲染 + OCR（**FakeOCR**，不调真模型）
   ⇒ 最终 `pages_indexed/pages_total ≥ 98%`、`partial_pages` 为空；
2. **坏 PDF 可见失败**：不静默 —— `coverage.extract_failed=True` + 日志 + `EXTRACT_FAILURES`
   + `documents` 覆盖字段（`pages_total=0/pages_indexed=0`）；
3. **正常 PDF 不触发兜底**：覆盖 100% 时 `pages` 与 `extract_pdf()` **逐字节一致**、
   `triggered=False`，且 pypdfium2 兜底函数**一次都不被调用**（性能不退化，给出耗时对照）；
4. **索引态可观测**：`documents.pages_total/pages_indexed/partial_pages` 落库，
   `page_layout`/`chunks` 覆盖到图像页（= 检索得到）；
5. **`qa tasks` W87 全库页覆盖**：28/88 的文献被点名；修复后该篇转绿；门是只读的。

预算：单篇兜底 120 s 硬上限（测试里用 `deadline_s` 缩到 1 ms 验证 `budget_hit` +
`partial_pages` 可见，不静默）。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest
from conftest import make_pdf

# ---------------------------------------------------------------------------
# 合成 PDF：文本层页 / 图像型页 / 白页 混排（手写 PDF，无需 reportlab）
# ---------------------------------------------------------------------------


def make_pages_pdf(path: Path, *, text_pages: int = 0, image_pages: int = 0,
                   blank_pages: int = 0) -> Path:
    """造一个多页 PDF：每页按类别给内容流。

    - 文本页：Helvetica 两行真实文本（pdfplumber/pypdfium2 都能抽到文本层）；
    - 图像页：整页画一张 32×32 的彩色位图（**没有文本层**，只能 OCR）；
    - 白页：空内容流（渲染 std≈0，用来验证"白页不算失败、不浪费 OCR"）。
    """
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    # 图像 XObject（原始 RGB，无 filter）：颜色随坐标变化 ⇒ 渲染后 std 明显 > 0（非白页）
    w = h = 32
    px = bytearray()
    for y in range(h):
        for x in range(w):
            px += bytes(((x * 8) % 256, (y * 8) % 256, ((x + y) * 5) % 256))
    img = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d"
              b" /ColorSpace /DeviceRGB /BitsPerComponent 8 /Length %d >>\nstream\n"
              % (w, h, len(px)) + bytes(px) + b"\nendstream")

    text_cmds = "\n".join([
        "BT", "/F1 12 Tf", "72 760 Td",
        "(TEXT LAYER PAGE: this page carries a real text layer) Tj",
        "0 -18 Td", "(second line of extractable text for coverage probe) Tj", "ET",
    ]).encode("latin-1")
    text_stream = add(b"<< /Length %d >>\nstream\n" % len(text_cmds) + text_cmds + b"\nendstream")

    img_cmds = b"q 595 0 0 842 0 0 cm /Im0 Do Q"
    img_stream = add(b"<< /Length %d >>\nstream\n" % len(img_cmds) + img_cmds + b"\nendstream")

    empty_stream = add(b"<< /Length 0 >>\nstream\n\nendstream")

    # 预留 /Pages 对象号（先占位，后面按 kids 回填 —— 手写 PDF 的标准做法）
    pages_id = len(objs) + 1
    add(b"<< >>")
    kids: list[int] = []
    contents = ([text_stream] * text_pages + [img_stream] * image_pages
                + [empty_stream] * blank_pages)
    for cid in contents:
        kids.append(add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] /Contents %d 0 R"
            b" /Resources << /Font << /F1 %d 0 R >> /XObject << /Im0 %d 0 R >> >> >>"
            % (pages_id, cid, font, img)))
    objs[pages_id - 1] = (b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % k for k in kids)
                          + b"] /Count %d >>" % len(kids))
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref_pos = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += b"%010d 00000 n \n" % off
    out += (b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objs) + 1, catalog, xref_pos))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


class FakeOCR:
    """假整页 OCR：断言喂进来的是 PNG，返回可检索的中文文本（**不调真模型**）。"""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, page: int, png: bytes) -> str:
        self.calls.append(int(page))
        assert png[:8] == b"\x89PNG\r\n\x1a\n", "OCR 拿到的不是 PNG"
        return f"OCR 图像页第 {page} 页\n识别出的第二行文本 page={page}"


def _add_paper(settings, paper_id: str, pdf_builder) -> str:
    """在 tmp 库里造一篇文献（meta.json + paper.pdf），返回 doc_id。"""
    pdir = Path(settings.papers_dir) / "unclassified" / paper_id
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "meta.json").write_text(json.dumps({
        "id": paper_id, "type": "paper", "title": f"Page coverage probe {paper_id}",
        "authors": ["Probe"], "year": 2026, "venue": "", "doi": "", "arxiv": "",
        "pdf": "paper.pdf",
    }, ensure_ascii=False), encoding="utf-8")
    pdf_builder(pdir / "paper.pdf")
    return f"unclassified/{paper_id}"


# ---------------------------------------------------------------------------
# 1) 88 页合成件：28 页文本层 + 60 页图像型 → 兜底后 ≥98%
# ---------------------------------------------------------------------------

def test_88page_fallback_reaches_98_with_fake_ocr(tmp_path, capsys):
    from zjnote.rag import index

    pdf = make_pages_pdf(tmp_path / "p88.pdf", text_pages=28, image_pages=60)
    raw = index.extract_pdf(str(pdf))
    assert len(raw["pages"]) == 88, "合成件本身必须是 88 页"
    text_pages = [p for p in raw["pages"] if any(l.get("t") for l in p["lines"])]
    assert len(text_pages) == 28, f"pdfplumber 只该认出 28 页文本，实际 {len(text_pages)}"

    fake = FakeOCR()
    t0 = time.time()
    res = index.extract_pdf_with_fallback(str(pdf), ocr=fake)
    dt = time.time() - t0
    cov = res["coverage"]

    assert cov["triggered"] is True, "31.8% 覆盖必须触发兜底"
    assert cov["pages_total"] == 88
    assert cov["pages_indexed"] / cov["pages_total"] >= 0.98, cov
    assert cov["pages_indexed"] == 88 and cov["partial_pages"] == [], cov
    assert cov["sources"]["pdfium"] == 0, "图像页没有文本层，不该由 pdfium 文本层救回"
    assert cov["sources"]["ocr"] == 60
    assert len(fake.calls) == 60
    assert cov["elapsed_s"] <= 120.0
    pages = res["pages"]
    assert [p["page"] for p in pages] == list(range(1, 89))
    # 前 28 页保留 pdfplumber 的原始抽取（正常路径优先），后 60 页来自 OCR
    assert all(p.get("source") is None for p in pages[:28])
    assert all(p.get("source") == "ocr" for p in pages[28:])
    assert "TEXT LAYER" in "".join(l["t"] for l in pages[0]["lines"])
    assert "OCR 图像页第 29 页" in "\n".join(l["t"] for l in pages[28]["lines"])
    log = capsys.readouterr().out
    assert "页覆盖兜底" in log, "兜底必须有日志（不许静默）"
    assert dt <= 120.0


# ---------------------------------------------------------------------------
# 2) 正常 PDF：覆盖 100% ⇒ 不触发兜底、pages 逐字节一致、性能对照
# ---------------------------------------------------------------------------

def test_normal_pdf_100pct_no_fallback_byte_identical(tmp_path, monkeypatch):
    from zjnote.rag import index
    from zjnote.reading import pdfsrc

    pdf = make_pdf(["A perfectly normal one-page paper with a text layer.",
                    "Second line: coverage is 1/1 = 100 percent."], tmp_path / "normal.pdf")

    def _boom(*a, **k):
        raise AssertionError("覆盖 100% 时不该调用 pypdfium2 兜底")

    monkeypatch.setattr(pdfsrc, "pdfium_text_pages", _boom)
    monkeypatch.setattr(pdfsrc, "pdfium_render_page", _boom)
    monkeypatch.setattr(index, "OCR_PAGE", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("覆盖 100% 时不该调 OCR")))

    t0 = time.time()
    raw = index.extract_pdf(str(pdf))
    t_raw = time.time() - t0
    t0 = time.time()
    checked = index.extract_pdf_with_fallback(str(pdf))
    t_checked = time.time() - t0

    cov = checked["coverage"]
    assert cov["triggered"] is False and cov["partial_pages"] == []
    assert cov["pages_total"] == 1 and cov["pages_indexed"] == 1
    assert json.dumps(raw["pages"], sort_keys=True) == json.dumps(checked["pages"],
                                                                 sort_keys=True), \
        "正常路径 pages 必须逐字节一致"
    assert raw["warnings"] == checked["warnings"]
    # 性能对照：多出的只是一次页数读取（毫秒级），不是重新抽取
    assert t_checked - t_raw < 2.0, f"覆盖校验开销过大：{t_raw:.3f}s → {t_checked:.3f}s"


# ---------------------------------------------------------------------------
# 3) 坏 PDF：可见失败（不静默）
# ---------------------------------------------------------------------------

def test_bad_pdf_visible_failure(settings, capsys):
    from zjnote.core import store
    from zjnote.rag import index

    doc = _add_paper(settings, "bad-pdf-probe",
                     lambda p: p.write_bytes(b"%PDF-1.4\nthis is not a parseable pdf\n"))
    index.EXTRACT_FAILURES.clear()
    n = index.index_document(settings, doc, with_pdf=True)
    assert n == 0
    assert index.EXTRACT_FAILURES.get(doc) == 1, "坏 PDF 必须记 EXTRACT_FAILURES（不静默）"
    out = capsys.readouterr().out
    assert "抽取失败" in out

    conn = store.connect(settings)
    try:
        row = conn.execute("SELECT pages_total, pages_indexed, partial_pages FROM documents "
                           "WHERE doc_id=?", (doc,)).fetchone()
    finally:
        conn.close()
    assert row is not None, "坏 PDF 也要有 documents 行（覆盖字段可见）"
    assert int(row["pages_total"] or 0) == 0 and int(row["pages_indexed"] or 0) == 0


# ---------------------------------------------------------------------------
# 4) 索引态可观测：page_layout/chunks/documents 覆盖到图像页
# ---------------------------------------------------------------------------

def test_index_document_persists_coverage(settings, monkeypatch, capsys):
    from zjnote.core import store
    from zjnote.rag import index

    fake = FakeOCR()
    monkeypatch.setattr(index, "OCR_PAGE",
                        lambda _s, _doc, page, png: fake(page, png))
    doc = _add_paper(settings, "coverage-88",
                     lambda p: make_pages_pdf(p, text_pages=28, image_pages=60))
    n = index.index_document(settings, doc, with_pdf=True)
    assert n > 0, "索引必须写入 chunks"
    log = capsys.readouterr().out
    assert "页覆盖兜底" in log

    conn = store.connect(settings)
    try:
        pages = conn.execute("SELECT COUNT(DISTINCT page) FROM page_layout WHERE doc_id=?",
                             (doc,)).fetchone()[0]
        row = conn.execute("SELECT pages_total, pages_indexed, partial_pages FROM documents "
                           "WHERE doc_id=?", (doc,)).fetchone()
        chunk_pages = [r[0] for r in conn.execute(
            "SELECT DISTINCT page FROM chunks WHERE doc_id=? AND source_type='pdf'",
            (doc,)).fetchall()]
    finally:
        conn.close()
    assert pages == 88, f"page_layout 应覆盖 88 页，实际 {pages}"
    assert int(row["pages_total"]) == 88
    assert int(row["pages_indexed"]) / int(row["pages_total"]) >= 0.98
    assert json.loads(row["partial_pages"] or "[]") == []
    assert 29 in chunk_pages and 88 in chunk_pages, "图像页的 OCR 文本必须进 chunks（可检索）"


# ---------------------------------------------------------------------------
# 5) 白页：算"覆盖"、不进 OCR（不浪费预算）
# ---------------------------------------------------------------------------

def test_blank_pages_counted_without_ocr(tmp_path, monkeypatch):
    from zjnote.rag import index

    pdf = make_pages_pdf(tmp_path / "blank.pdf", text_pages=8, blank_pages=2)
    monkeypatch.setattr(index, "OCR_PAGE", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("白页不该调 OCR")))
    res = index.extract_pdf_with_fallback(str(pdf))
    cov = res["coverage"]
    assert cov["triggered"] is True, "8/10=80% < 98% ⇒ 触发覆盖校验"
    assert cov["blank_pages"] == [9, 10], cov
    assert cov["pages_indexed"] == 10 and cov["partial_pages"] == []
    assert cov["sources"]["ocr"] == 0


# ---------------------------------------------------------------------------
# 6) 预算：兜底超时 → budget_hit + partial_pages 可见（不静默）
# ---------------------------------------------------------------------------

def test_fallback_budget_hit_marks_partial(tmp_path, capsys):
    from zjnote.rag import index

    pdf = make_pages_pdf(tmp_path / "budget.pdf", text_pages=2, image_pages=6)
    res = index.extract_pdf_with_fallback(str(pdf), ocr=FakeOCR(), deadline_s=0.001)
    cov = res["coverage"]
    assert cov["triggered"] is True
    assert cov["budget_hit"] is True
    assert cov["partial_pages"], "预算耗尽必须留下 partial_pages（不许静默）"
    assert cov["pages_indexed"] / cov["pages_total"] < 0.98
    out = capsys.readouterr().out
    assert "页覆盖兜底" in out and "仍不足" in out


# ---------------------------------------------------------------------------
# 7) qa tasks W87：全库页覆盖（28/88 点名 → 修复后转绿；只读）
# ---------------------------------------------------------------------------

def test_w87_flags_undercoverage_then_green(settings, monkeypatch):
    from zjnote.core import store
    from zjnote.qa import tasks
    from zjnote.rag import index

    fake = FakeOCR()
    monkeypatch.setattr(index, "OCR_PAGE", lambda _s, _doc, page, png: fake(page, png))
    doc = _add_paper(settings, "w87-under",
                     lambda p: make_pages_pdf(p, text_pages=28, image_pages=60))
    # 模拟"修复前"的唯一真库状态：documents 有行、page_layout 只 28 页
    pdir = Path(settings.papers_dir) / "unclassified" / "w87-under"
    conn = store.connect(settings)
    try:
        index.ensure_document_row(settings, doc, conn=conn)
        for pno in range(1, 29):
            index._write_page(conn, doc, {"page": pno, "width": 595, "height": 842,
                                          "lines": [{"n": 0, "cs": 0, "ce": 4, "x0": 0.1,
                                                     "y0": 0.1, "x1": 0.9, "y1": 0.12,
                                                     "t": "text", "size": 12, "c": -1}],
                                          "cols": index._ONE_COLS})
        conn.commit()
    finally:
        conn.close()

    rows, failures = tasks.w87_check(settings)
    assert any(r.get("gate") == "W87" for r in rows)
    assert rows[0]["under_98"] >= 1
    assert any(doc in f for f in failures), failures
    # 只读：调用后 documents/page_layout 不应被改写
    conn = store.connect(settings)
    try:
        before = conn.execute("SELECT COUNT(*) FROM page_layout").fetchone()[0]
    finally:
        conn.close()
    tasks.w87_check(settings)
    conn = store.connect(settings)
    try:
        after = conn.execute("SELECT COUNT(*) FROM page_layout").fetchone()[0]
    finally:
        conn.close()
    assert before == after

    # 修复：正常索引（兜底 + FakeOCR）→ 88/88 → 该篇转绿
    index.index_document(settings, doc, with_pdf=True)
    rows2, failures2 = tasks.w87_check(settings)
    assert not any(doc in f for f in failures2), failures2
    assert all(r.get("under_98", 0) == 0 for r in rows2 if r.get("gate") == "W87")
    assert pdir.is_dir()
