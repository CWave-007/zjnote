"""第四十三轮回归：病理 PDF 的 **fitz 兜底**抽取（D33）。

背景：OFC 那批 3 页 slides（`optics.quantum/m3j.1` 等 6 篇）会让 pdfplumber/pdfminer 卡死，
`_extract_safe` 用 120 s 硬超时 kill 掉子进程后返回**零页**，于是：

- `page_layout` 里这些文档的 `lv` 永远是旧的（实测 18 页 / 6 篇），`tail` 门禁报"版面版本落后"；
- 重抽跑 100 遍也不会变（每次都超时），是"永远修不掉的尾巴"。

现在 `_extract_safe` 在**超时/零页**时改走 fitz 兜底（AGPL 只在 `pdfsrc` 一个点上），
用同一个 `_page_layout()` 吃 fitz 的词框 —— 不为兜底复制第二套版面算法。

本测试不依赖真 PDF（避免 CI 里的 9p/大文件问题）：直接把 fitz 词框喂给适配层与抽取函数。
"""
from __future__ import annotations


def _words():
    # 两行单栏文本（x0, y0, x1, y1, text），y 轴与 pdfplumber 的 top 同向
    return [(72.0, 100.0, 120.0, 112.0, "Hello"),
            (126.0, 100.0, 200.0, 112.0, "world"),
            (72.0, 120.0, 150.0, 132.0, "Second"),
            (156.0, 120.0, 230.0, 132.0, "line")]


def test_fitz_page_adapter_feeds_page_layout():
    """适配层给出的 lines 要能按 y 聚行、按 x 排序（否则兜底出来的版面是乱的）。"""
    from zjnote.rag.index import _FitzPage, _page_layout

    lines, cols = _page_layout(_FitzPage(600.0, 800.0, _words()))
    # `_page_layout` 的行结构是 {n, cs, ce, x0,y0,x1,y1(归一化), t(整行文本), size, c}
    assert len(lines) == 2, lines
    assert lines[0]["t"] == "Hello world" and lines[1]["t"] == "Second line"
    assert cols["kind"] == "one"                                  # 单栏词框 ⇒ 单栏
    assert lines[0]["y0"] <= lines[1]["y0"]                       # 行序自上而下


def test_extract_pages_fitz_builds_pages(monkeypatch):
    """`_extract_pages_fitz` 把 fitz 的逐页词框变成 `extract_pdf` 同构的 pages 结构。"""
    from zjnote.reading import pdfsrc
    from zjnote.rag import index as idx

    monkeypatch.setattr(pdfsrc, "fitz_available", lambda: True)
    monkeypatch.setattr(pdfsrc, "fitz_word_pages", lambda _p: [
        {"page": 1, "width": 600.0, "height": 800.0, "words": _words()},
        {"page": 2, "width": 600.0, "height": 800.0, "words": []},
    ])
    got = idx._extract_pages_fitz("/nonexistent.pdf")
    pages = got["pages"]
    assert [p["page"] for p in pages] == [1, 2]
    assert pages[0]["lines"] and pages[0]["cols"]["kind"] == "one"
    assert pages[1]["lines"] == [] and pages[1]["cols"]["kind"] == "one"
    assert got["warnings"] == []


def test_fallback_marks_warning_and_returns_pages(monkeypatch):
    """兜底必须**留痕**（warnings 里写明为什么切换），不能悄悄换后端。"""
    from zjnote.rag import index as idx

    monkeypatch.setattr(idx, "_extract_pages_fitz", lambda _p: {
        "pages": [{"page": 1, "width": 1.0, "height": 1.0, "lines": [], "cols": {"kind": "one"}}],
        "warnings": []})
    got = idx._fitz_fallback("/nonexistent.pdf", "extract 超时")
    assert got["pages"] and got["warnings"]
    assert "fitz-fallback" in got["warnings"][0] and "超时" in got["warnings"][0]
