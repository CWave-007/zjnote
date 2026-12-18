"""v1.27.0 版面口径 v22 的离线单测（不碰 PDF、不碰 LLM）。

锁住这一轮修的三条规则（真因与实测见
`notes/plans/2026-11-08-第二十六轮-v1.27.0-…-规划.md` §14）：

1. `_line_size`：行字号取**词字号中位数**。IEEE 小型大写的首字（"SATELLITES" 的 S）是另一套
   字体（28.7pt vs 10pt），取首词字号会把一句引言判成 heading、劈成两块。
2. `_row_flows_across`：两栏页的"通栏行"必须整行归属。SCORAS 首页标题 23.9pt、词距 8.4pt，
   是真文字流；而左右两栏同基线的两段文字，缝处间隙≈整条栏缝宽（40–60pt）。
3. `_cluster_lines_v2` 的表格行切分阈值随字号缩放：24pt 行 8.4pt 词距不是列缝；
   10pt 行的 12pt 间隙是列缝（表格单元格）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.rag.index import (                       # noqa: E402
    _cluster_lines_v2, _line_size, _row_flows_across,
)
from zjnote.reading.layout import _looks_author_row   # noqa: E402

W = 612.0     # letter 页宽（pt）


def word(text: str, x0: float, x1: float, top: float = 100.0, size: float = 10.0,
         height: float | None = None) -> dict:
    h = size if height is None else height
    return {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": top + h,
            "size": size, "fontname": "NimbusRomNo9L-Regu", "upright": True}


def row(*spans: tuple[str, float, float], **kw) -> list[dict]:
    return [word(t, a, b, **kw) for t, a, b in spans]


# ---------------------------------------------------------------- 1) 行字号中位数
def test_line_size_ignores_dropcap_outlier() -> None:
    """小型大写首字 28.7pt + 其余 10pt ⇒ 行字号 10（而不是 28.7）。"""
    ws = [word("S", 49.0, 66.0, size=28.7)] + [word("ATELLITES", 66.4, 125.0)]
    assert _line_size(ws) == 10.0


def test_line_size_uniform_keeps_value() -> None:
    ws = [word("Title", 100.0, 200.0, size=23.9), word("Here", 210.0, 300.0, size=23.9)]
    assert _line_size(ws) == 23.9


def test_line_size_empty_is_zero() -> None:
    assert _line_size([]) == 0.0


# ---------------------------------------------------------------- 2) 通栏行判定
def test_row_flows_across_justified_title() -> None:
    """SCORAS 首页标题行：23.9pt、词距 8.4pt、中间有词跨过栏缝 ⇒ 一条文字流。"""
    gx = 0.5 * W
    r = row(("SCORAS-MoE:", 112.0, 267.0, ), ("Joint", 243.0, 370.0), ("Compression", 378.0, 470.0),
            ("and", 478.0, 500.0), size=23.9)
    assert _row_flows_across(r, gx) is True


def test_row_flows_across_two_columns_is_false() -> None:
    """左右两栏各一段同基线文字：缝处 40pt（≈整条栏缝宽）⇒ 不是一条流。"""
    gx = 0.5 * W
    left = row(("This", 50.0, 90.0), ("ends", 95.0, 130.0), ("here.", 135.0, 170.0))
    right = row(("Right", 360.0, 400.0), ("starts", 405.0, 440.0), size=10.0)
    for w in right:
        w["top"] = left[0]["top"]
        w["bottom"] = left[0]["bottom"]
    # 无跨缝词：整行不判通栏
    assert _row_flows_across(left + right, gx) is False


def test_row_flows_across_seam_too_wide_for_font() -> None:
    """图内标签 + 正文同基线（MegaBlocks p4）：10pt 行缝处 18pt > 0.6×10 ⇒ 不整行合并。"""
    gx = 0.5 * W
    r = row(("Expert-0", 107.0, 150.0), ("Expert-1", 155.0, 250.0), ("Expert-2", 255.0, 300.0),
            ("model", 318.0, 350.0), ("can", 355.0, 380.0), size=10.0)
    assert _row_flows_across(r, gx) is False


def test_row_flows_across_single_word_is_false() -> None:
    assert _row_flows_across(row(("Alone", 100.0, 200.0)), 0.5 * W) is False


# ---------------------------------------------------------------- 3) 表格行切分阈值
def _title_row_words() -> list[dict]:
    """一行 23.9pt 标题，词距 8.4pt（>1.2% 页宽 = 7.32pt，旧阈值会切成 3 段）。"""
    out, x = [], 112.0
    for t in ("SCORAS-MoE:", "Joint", "Compression", "and"):
        out.append(word(t, x, x + 60.0, top=100.0, size=23.9))
        x += 60.0 + 8.4
    return out


def test_title_row_not_split_by_gap_threshold() -> None:
    lines, _ = _cluster_lines_v2(_title_row_words(), W, 792.0)
    assert len(lines) == 1, [l["t"] for l in lines]
    assert lines[0]["t"].startswith("SCORAS-MoE:")
    assert lines[0].get("g") is None            # 不是表格行


def test_body_row_with_cell_gaps_is_split() -> None:
    """10pt 行、单元格间隙 14pt（>0.5×10=5pt，也 >1.2% 页宽）⇒ 仍按列切开。"""
    ws = [word("BQPhy", 50.0, 90.0), word("1.92", 104.0, 130.0),
          word("238", 144.0, 170.0), word("1", 184.0, 190.0)]
    lines, _ = _cluster_lines_v2(ws, W, 792.0)
    assert len(lines) >= 2, [l["t"] for l in lines]


# ---------------------------------------------------------------- 4) 作者行不是表格
def test_author_row_detected() -> None:
    txt = ("Tong Quan, Yuanlong Wan, Huasen He, Member, IEEE, Yunpeng Hou, "
           "Shuangwu Chen, Xiaofeng Jiang, Jian Yang, Senior Member, IEEE")
    assert _looks_author_row({"rect": {"y0": 0.186}}, txt) is True


def test_author_row_needs_top_of_page() -> None:
    txt = "Tong Quan, Yuanlong Wan, Huasen He, Yunpeng Hou, Shuangwu Chen"
    assert _looks_author_row({"rect": {"y0": 0.55}}, txt) is False


def test_table_row_not_author() -> None:
    txt = "Mode Target Parallelism Model, 1 CPU Single-core, 2 GPU Multi-core, 3"
    assert _looks_author_row({"rect": {"y0": 0.10}}, txt) is False


# ---------------------------------------------------------------- 5) 通栏段窄续行合并（W32）
def test_merge_span_continuation_joins_short_tail() -> None:
    """通栏摘要 + 紧随其后的窄续行（首字母小写、y 在段内）必须并回一块（DDR5 p1 现场）。"""
    from zjnote.reading.merge import merge_span_continuation
    span = {"role": "body", "col": -1, "text": "RTL against a third-party DUT's registers, while a custom",
            "rect": {"x0": 0.103, "y0": 0.172, "x1": 0.897, "y1": 0.436}}
    tail = {"role": "body", "col": 0, "text": "and Memory Controller configurations.",
            "rect": {"x0": 0.103, "y0": 0.384, "x1": 0.378, "y1": 0.396}}
    out = merge_span_continuation([span, tail])
    assert len(out) == 1
    assert out[0]["text"].endswith("configurations.")


def test_merge_span_continuation_keeps_next_paragraph() -> None:
    """下一段（y 在通栏段之外 / 首字母大写 / 不开口）不许并进来。"""
    from zjnote.reading.merge import merge_span_continuation
    span = {"role": "body", "col": -1, "text": "Abstract — text ends here.",
            "rect": {"x0": 0.10, "y0": 0.17, "x1": 0.90, "y1": 0.40}}
    nxt = {"role": "body", "col": 0, "text": "Index Terms —satellite, edge.",
           "rect": {"x0": 0.10, "y0": 0.41, "x1": 0.40, "y1": 0.42}}
    out = merge_span_continuation([span, nxt])
    assert len(out) == 2
