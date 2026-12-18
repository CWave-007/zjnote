"""第四十五轮：`cont_cross` 标记补齐（`_mark_cont_cross`，开关 `ZJNOTE_CONT_CROSS_MARK`）。

为什么：`group_lines` 只在"分组时就认出续排"的块上打 `cont_cross`；
`merge_span_continuation` / `merge_open_body_continuation` 再并出来的跨栏块没有标记，
下游 `split_cross_gutter_blocks` 就少了"这是续排、别拆"的强信号（全库实测仍有 10 页）。

判据必须是**可测的四条**：col=-1 / 有整行在左半也有整行在右半 / 左半在右半下方 /
左末行不以句号收尾且右首行小写开头。只打标记，不动文本与几何。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.reading.layout import _mark_cont_cross


def _line(t, x0, y0, w, size=10.0, n=0):
    return {"n": n, "t": t, "x0": x0, "x1": x0 + w, "y0": y0, "y1": y0 + 0.01, "size": size}


def test_marks_bottom_left_to_top_right_continuation():
    left = [_line("the key insight of our method is that mixing", 0.08, 0.80, 0.40, n=1),
            _line("prefill and decode requests in a single batch can", 0.08, 0.82, 0.40, n=2)]
    right = [_line("enable uniformly high compute utilization across", 0.52, 0.10, 0.40, n=3),
             _line("the whole serving stack", 0.52, 0.12, 0.40, n=4)]
    blk = {"role": "body", "col": -1, "_lines": left + right, "text": "x"}
    _mark_cont_cross([blk], None)
    assert blk.get("cont_cross") is True, blk


def test_does_not_mark_when_left_ends_with_period():
    left = [_line("A complete sentence ends here.", 0.08, 0.80, 0.40, n=1)]
    right = [_line("a new paragraph starts here", 0.52, 0.10, 0.40, n=2)]
    blk = {"role": "body", "col": -1, "_lines": left + right, "text": "x"}
    _mark_cont_cross([blk], None)
    assert not blk.get("cont_cross"), blk


def test_does_not_mark_side_by_side():
    """左半不在右半下方（并排）⇒ 不是续排，不许标。"""
    left = [_line("left column text tail without stop", 0.08, 0.10, 0.40, n=1)]
    right = [_line("right column text at same height", 0.52, 0.11, 0.40, n=2)]
    blk = {"role": "body", "col": -1, "_lines": left + right, "text": "x"}
    _mark_cont_cross([blk], None)
    assert not blk.get("cont_cross"), blk
