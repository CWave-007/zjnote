"""第四十五轮 ④b：粘连词按**字符间隙**拆回（`_deglue_words`，开关 `ZJNOTE_DEGLUE`）。

现场：`low-power-edge-detection…` p2 的行文本是
`Fig.1|ThecomparisonofthetypicaledgedetectorsandtheproposedMUSAN…`
——整行没有空格。根因在 `extract_words(x_tolerance=1.5)`：该页字形宽度有偏差，
**词内间隙 ≤0（重叠）、词间间隙只有 1.3–1.5pt**，刚好卡在阈值上。

修法只用几何：相邻字符间隙 ≥0.30pt 视为词边界（词内实测 ≤0.2pt）。
这里锁住三条纪律：① 只拆长连写词；② CJK 行不拆；③ 拆完"去掉空白后文本必须不变"。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.rag.index import _deglue_line_text, _deglue_lines


class _FakePage:
    def __init__(self, chars, width=612.0, height=792.0):
        self.chars = chars
        self.width = width
        self.height = height


def _chars(text: str, *, x0: float = 0.0, gap: float = 0.0, word_gap: float = 1.45,
           size: float = 8.0, breaks=()):
    """按字符宽度 5.0、词内间隙 `gap`、词间间隙 `word_gap` 造字符流（`breaks` 给词边界偏移）。"""
    out, x = [], x0
    for i, ch in enumerate(text):
        if i in breaks:
            x += word_gap
        else:
            x += gap
        out.append({"text": ch, "x0": x, "x1": x + 5.0, "top": 100.0, "bottom": 100.0 + size})
        x += 5.0
    return out


def _line(chars, text: str, *, w=612.0, h=792.0) -> dict:
    """按字符流造一条"整页归一化坐标"的行（`_deglue_line_text` 用 bbox 取字符）。"""
    return {"t": text,
            "x0": min(c["x0"] for c in chars) / w, "x1": max(c["x1"] for c in chars) / w,
            "y0": 100.0 / h, "y1": 108.0 / h}


def test_glued_word_is_split_by_gaps():
    """`Fig.1|Thecomparison…` 型：词间 1.45pt、词内 0 ⇒ 拆成多个词。"""
    text = "The comparison of typical edge detectors"
    chars = _chars(text, gap=0.0, word_gap=1.45, breaks=(3, 14, 17, 26))
    glued = text.replace(" ", "")
    page = _FakePage(chars)
    line = _line(chars, glued)
    new = _deglue_line_text(line, chars, w_page=page.width, h_page=page.height)
    assert new is not None and new == text, repr(new)
    assert new.replace(" ", "") == glued                               # 没有改字


def test_cjk_line_is_not_split():
    """CJK 行不拆（否则会把中文词拆成单字）。"""
    text = "图内文字识别"
    chars = _chars(text, gap=0.0, word_gap=1.45, breaks=(2, 4))
    line = _line(chars, text)
    assert _deglue_line_text(line, chars, w_page=612.0, h_page=792.0) is None


def test_lines_wrapper_only_touches_text(monkeypatch):
    """`_deglue_lines` 只改 `t`：行数、行序、词列表都不动（这是"只加空格"的结构保证）。"""
    monkeypatch.setenv("ZJNOTE_DEGLUE", "1")
    text = "The comparison of typical edge detectors"
    chars = _chars(text, gap=0.0, word_gap=1.45, breaks=(3, 14, 17, 26))
    glued = text.replace(" ", "")
    lines = [_line(chars, glued), _line(chars, "next line text here")]
    out = _deglue_lines(_FakePage(chars), lines)
    assert len(out) == 2 and out[1]["t"] == "next line text here"
    assert out[0]["t"].replace(" ", "") == glued and out[0]["t"] != glued


def test_short_word_untouched():
    """正常词（连写 <12 字母）一个都不碰。"""
    chars = _chars("detectors", gap=0.0)
    line = _line(chars, "detectors")
    assert _deglue_line_text(line, chars, w_page=612.0, h_page=792.0) is None


def test_no_char_loss_guard():
    """字符对不上（例如 bbox 里混进别的字）⇒ 原样返回，宁可漏修不许改字。"""
    text = "The comparison of typical edge detectors"
    chars = _chars(text, gap=0.0, word_gap=1.45, breaks=(3, 14, 17, 26))
    glued = text.replace(" ", "")
    line = _line(chars, glued + "EXTRA")         # 文本比字符流多 5 个字符
    assert _deglue_line_text(line, chars, w_page=612.0, h_page=792.0) is None
