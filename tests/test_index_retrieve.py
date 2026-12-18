"""索引与检索测试：版面锚点、FTS 检索、引用定位（高亮 rects）。"""
from __future__ import annotations


def test_index_build_and_verify(indexed):
    settings, stats = indexed
    from zjnote.rag import index
    assert stats["documents"] == 2
    assert stats["chunks"] > 0
    assert stats["pages"] == 2
    r = index.verify(settings, sample=5)
    assert r["ok"], r


def test_anchor_points_to_page_text(indexed):
    """chunk 的 char_start/char_end 必须落在该页行区间的范围内（引用可回溯的前提）。"""
    from zjnote.core import store
    settings, _ = indexed
    conn = store.connect(settings)
    rows = conn.execute("SELECT doc_id, page, char_start, char_end FROM chunks"
                        " WHERE source_type='pdf'").fetchall()
    assert rows
    for r in rows:
        lines = conn.execute("SELECT lines_json FROM page_layout WHERE doc_id=? AND page=?",
                             (r["doc_id"], r["page"])).fetchone()
        import json
        ls = json.loads(lines["lines_json"])
        assert ls
        assert 0 <= r["char_start"] < r["char_end"] <= max(l["ce"] for l in ls) + 1
    conn.close()


def test_search_finds_paper_by_title(indexed):
    from zjnote.rag import retrieve
    settings, _ = indexed
    hits = retrieve.search(settings, "co-packaged optics engine 51.2T switches", limit=5)
    assert hits, "检索无结果"
    assert hits[0]["doc_id"] == "optical-interconnect/2024-chen-cpo-engine"
    assert hits[0]["source_type"] in ("pdf", "note_llm", "meta")
    assert hits[0]["score"] > 0


def test_search_cjk(indexed):
    from zjnote.rag import retrieve
    settings, _ = indexed
    hits = retrieve.search(settings, "共封装光学引擎", limit=5)
    assert hits, "中文检索无结果（trigram/LIKE 兜底失效）"


def test_weights_favor_pdf_over_meta(indexed):
    from zjnote.rag import retrieve
    settings, _ = indexed
    hits = retrieve.search(settings, "co-packaged optics", limit=10, per_doc=3)
    types = [h["source_type"] for h in hits]
    assert "pdf" in types


def test_locator_returns_exact_rects(indexed):
    from zjnote.core import store
    from zjnote.reading import locator
    settings, _ = indexed
    conn = store.connect(settings)
    row = conn.execute("SELECT doc_id, page, char_start, char_end, text FROM chunks"
                       " WHERE source_type='pdf' LIMIT 1").fetchone()
    loc = locator.locate(settings, row["doc_id"], row["page"], row["char_start"],
                         row["char_end"], conn=conn)
    assert loc["confidence"] == "exact"
    assert loc["rects"], "高亮矩形为空"
    for r in loc["rects"]:
        assert 0 <= r["x0"] < r["x1"] <= 1.0
        assert 0 <= r["y0"] < r["y1"] <= 1.0
    assert loc["quote"], "应能回读引文"
    conn.close()


def test_locator_quote_fallback(indexed):
    """给一段该页存在的引文但没有正确偏移时，应能走 matched 兜底。"""
    from zjnote.core import store
    from zjnote.reading import locator
    settings, _ = indexed
    conn = store.connect(settings)
    row = conn.execute("SELECT doc_id, page FROM chunks WHERE source_type='pdf' LIMIT 1").fetchone()
    loc = locator.locate(settings, row["doc_id"], row["page"], 10_000, 10_100,
                         quote="lower power for 51.2T datacenter switches", conn=conn)
    assert loc["confidence"] in ("matched", "page_only")
    if loc["confidence"] == "matched":
        assert loc["rects"]
    conn.close()


def test_page_blocks_grouping(indexed):
    from zjnote.reading import layout
    settings, _ = indexed
    pb = layout.page_blocks(settings, "optical-interconnect/2024-chen-cpo-engine", 1)
    assert pb["blocks"], "版面块为空"
    assert all(b["char_end"] > b["char_start"] for b in pb["blocks"])
    assert pb["width"] > 0 and pb["height"] > 0


def test_two_column_page_not_mixed(tmp_path):
    """双栏论文：左右栏不能被拼进同一行（这是翻译/高亮串行的根因）。"""
    from conftest import make_pdf_items
    from zjnote.rag import index

    items = []
    for i in range(24):                       # 左栏 72pt 起，右栏 330pt 起
        y = 720 - i * 16
        items.append((72, y, f"LEFTCOL line {i:02d} about silicon photonics"))
        items.append((330, y, f"RIGHTCOL line {i:02d} about datacenter fabric"))
    items.append((72, 760, "A TWO COLUMN TEST PAPER TITLE SPANNING BOTH COLUMNS"))
    pdf = make_pdf_items(items, tmp_path / "twocol.pdf")

    import pdfplumber
    with pdfplumber.open(str(pdf)) as doc:
        page = doc.pages[0]
        gx = index._gutter_x(page.extract_words(), float(page.width))
        assert gx is not None, "未检测到栏缝"
        lines = index._page_lines(page)

    texts = [l["t"] for l in lines]
    mixed = [t for t in texts if "LEFTCOL" in t and "RIGHTCOL" in t]
    assert not mixed, f"左右栏被拼行: {mixed[:2]}"
    left_idx = [i for i, t in enumerate(texts) if "LEFTCOL" in t]
    right_idx = [i for i, t in enumerate(texts) if "RIGHTCOL" in t]
    assert left_idx and right_idx
    assert max(left_idx) < min(right_idx), "阅读顺序应为：标题 → 左栏到底 → 右栏"


def test_two_column_blocks_not_merged(tmp_path):
    """双栏页面的"段落块"也不能跨栏合并（否则一屏就一个巨块，排版全乱）。"""
    from conftest import make_pdf_items
    from zjnote.reading import layout as layout_mod

    items = []
    for i in range(20):
        y = 720 - i * 16
        items.append((72, y, f"LEFTCOL body line {i:02d} of the left column paragraph"))
        items.append((330, y, f"RIGHTCOL body line {i:02d} of the right column paragraph"))
    pdf = make_pdf_items(items, tmp_path / "twocol_blocks.pdf")

    import pdfplumber
    from zjnote.rag import index
    with pdfplumber.open(str(pdf)) as doc:
        lines = index._page_lines(doc.pages[0])
    blocks = layout_mod.group_lines(lines)
    assert blocks, "没有生成块"
    for b in blocks:
        assert not ("LEFTCOL" in b["text"] and "RIGHTCOL" in b["text"]), \
            f"跨栏合并: {b['text'][:80]}"
    assert any("LEFTCOL" in b["text"] for b in blocks)
    assert any("RIGHTCOL" in b["text"] for b in blocks)
