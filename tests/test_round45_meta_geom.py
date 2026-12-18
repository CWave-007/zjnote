"""第四十五轮：**并块必须并行号/几何**（否则 rect 被缩成单行）。

现场（`ic.general/intelligent-computing… p1`）：作者带几块被 `merge_head_rows` 并成一块，
文本 150 字、`rect_claimed` 是整条作者带（0.083–0.904），但 `line_ids` 只留了第一块的 1 条；
随后 `repair_geometry()` 按那 1 行重算 ⇒ rect 被缩成 0.083–0.150（"150 字塞进 0.066 页宽"）。
全库同族（文本 ≥80 字但宽 <0.12 页）实测过百块。

两条断言：
1. `merge_head_rows()` 并块后，`line_ids` 必须是**各块之和**、rect 必须是并集；
2. `repair_geometry()` 对"只拥有 1 行且会把宽度缩掉一大半"的块**不许缩**（保留 claimed）。
开关 `ZJNOTE_META_GEOM`（默认开）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.reading.layout import merge_head_rows, repair_geometry


def _block(bid, role, x0, y0, x1, y1, text, ids, size=10.0):
    return {"block_id": bid, "role": role, "text": text, "line_ids": ids,
            "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1}, "size": size, "col": 0}


def _lines(n=40, *, wide=True):
    out = []
    for i in range(n):
        out.append({"n": i, "t": f"line {i}", "x0": 0.08, "x1": 0.9 if wide else 0.15,
                    "y0": 0.10 + i * 0.01, "y1": 0.10 + i * 0.01 + 0.008, "size": 10.0})
    return out


def test_head_merge_unions_line_ids_and_rect(monkeypatch):
    monkeypatch.setenv("ZJNOTE_META_GEOM", "1")
    b1 = _block("b0", "affiliation", 0.083, 0.112, 0.150, 0.127, "REVIEW", [0])
    b2 = _block("b1", "affiliation", 0.500, 0.112, 0.903, 0.127, "Shiqiang Zhu 1*", [1])
    b3 = _block("b2", "contact", 0.083, 0.200, 0.900, 0.220, "zhusq@x.com", [2])
    out = merge_head_rows([b1, b2, b3])
    assert len(out) == 1, out
    keep = out[0]
    assert sorted(keep["line_ids"]) == [0, 1, 2], keep["line_ids"]
    assert keep["rect"]["x1"] - keep["rect"]["x0"] > 0.75, keep["rect"]     # 并集是整条作者带


def test_repair_geometry_does_not_shrink_single_line_block(monkeypatch):
    monkeypatch.setenv("ZJNOTE_META_GEOM", "1")
    lines = _lines(8, wide=True)
    lines[0].update({"x0": 0.083, "x1": 0.150})       # 只拥有的那一行是**窄**的
    # 块声称宽矩形，但只拥有这 1 行 ⇒ 不许缩成那一行
    blk = _block("b0", "affiliation", 0.083, 0.112, 0.903, 0.130,
                 "REVIEW Shiqiang Zhu 1*† , Ting Yu 1† , Tao Xu 1† " * 3, [0])
    out = repair_geometry([blk], lines)
    w = out[0]["rect"]["x1"] - out[0]["rect"]["x0"]
    assert w > 0.6, out[0]["rect"]
    assert out[0].get("rect_keep_claimed") is True


def test_switch_off_restores_old_behaviour(monkeypatch):
    monkeypatch.setenv("ZJNOTE_META_GEOM", "0")
    b1 = _block("b0", "affiliation", 0.083, 0.112, 0.150, 0.127, "REVIEW", [0])
    b2 = _block("b1", "affiliation", 0.500, 0.112, 0.903, 0.127, "Shiqiang Zhu", [1])
    out = merge_head_rows([b1, b2])
    assert out[0]["line_ids"] == [0], out[0]["line_ids"]      # 旧行为：只留首块行号
