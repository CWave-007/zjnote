"""v1.53.4：对照/翻译机制回归（短源 realign、合并 spans、上标、carry 源门）。"""
from __future__ import annotations
from pathlib import Path

from zjnote.reading import merge as M
from zjnote.reading import translate as T
from zjnote.reading import pdfsrc


def test_realign_short_source_not_contained_match():
    assert T._similar("PP", "Overlapping strategy for a pair of individual forward and backward chunks") < 0.72
    assert T._similar("PP", "PP") == 1.0
    assert T._similar("Figure 4 caption long text", "Figure 4 caption long text") == 1.0


def test_combine_rebases_right_spans():
    b = {"text": "ABCDE", "_spans": [[0, 5, 1]], "line_ids": [1], "rect": {"x0": 0.1, "y0": 0.1, "x1": 0.4, "y1": 0.2}, "col": 0}
    n = {"text": "FGHIJ", "_spans": [[0, 5, 2]], "line_ids": [2], "rect": {"x0": 0.1, "y0": 0.2, "x1": 0.4, "y1": 0.3}, "col": 0}
    m = M._combine(b, n)
    assert m["text"] == "ABCDE FGHIJ"
    assert m["_spans"][0] == [0, 5, 1]
    assert m["_spans"][1][0] == 6 and m["_spans"][1][1] == 11
    # 连字符合并偏移 = len(left)-1
    b2 = {"text": "ABCD-", "_spans": [[0, 5, 1]], "line_ids": [1], "rect": {}, "col": 0}
    n2 = {"text": "EFG", "_spans": [[0, 3, 2]], "line_ids": [2], "rect": {}, "col": 0}
    m2 = M._combine(b2, n2)
    assert m2["text"] == "ABCDEFG"
    assert m2["_spans"][1][0] == 4 and m2["_spans"][1][1] == 7


def test_fitz_superscript_preserved_in_table_raw():
    root = Path(__file__).resolve().parents[1]
    pdf = root / "opensource/offline/demo/papers/ml.attention/1706.03762/paper.pdf"
    if not pdf.is_file() or not pdfsrc.fitz_available():
        import pytest
        pytest.skip("demo PDF/fitz unavailable")
    lines = pdfsrc.fitz_page_lines(str(pdf), 8)
    txt = "\n".join(l["t"] for l in lines)
    assert "10^{19}" in txt or "10^{20}" in txt or "10^{18}" in txt, txt[:400]
