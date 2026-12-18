"""第四十五轮（v1.44.17）：band 内重排**不许动元信息带**（B-3 的安全闸）。

现场（2026-11-26 `low-power-edge-detection…` p1，`ZJNOTE_BAND_REORDER=1`）：
页脚那条 band 里每条行是一个机构（`1 Hangzhou Institute…` / `2 Faculty…` / `3 Research Center…`），
按栏重排后 3 条被 `group_lines` **并成一个块**，合并后的文本含 3 个句号 ⇒ 不再满足
`_role_of` 的 affiliation 判据（`句末标点 < 3`）⇒ 整块被标成 `body`。阅读器于是把
「机构行（不译）」渲染成普通正文段落，还要送翻译队列。

闸门判据：子带内**内容角色**（与 `_role_of` 同源）过半是 affiliation/contact/reference/
caption/title/heading ⇒ 该子带按 y/x 原序输出，不做左右栏重排。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.reading.layout import reorder_lines_in_band


def _line(text: str, y: float, x0: float, x1: float, *, size: float = 8.0) -> dict:
    return {"text": text, "y0": y, "y1": y + 0.008, "x0": x0, "x1": x1, "size": size}


def test_meta_band_is_not_reordered():
    """机构带（每行一个机构）必须保持原序 —— 否则会被并成一个 body 块。"""
    lines = [
        _line("1 Hangzhou Institute of Technology, Xidian University, Hangzhou 311231, China.", 0.90, 0.07, 0.45),
        _line("Center, Tsinghua University, Beijing 100084, China.", 0.91, 0.07, 0.45),
        _line("2 Faculty of Integrated Circuits, Xidian University, Xi'an 710071, China.", 0.92, 0.07, 0.45),
    ]
    out = reorder_lines_in_band(list(lines), 0.50, (0.88, 0.95))
    assert [l["text"] for l in out] == [l["text"] for l in lines]


def test_prose_band_is_still_reordered():
    """真双栏正文带仍按"整条左栏 → 整条右栏"重排（闸门不能把功能一起关掉）。"""
    left = [_line(f"left body line number {i} of the paragraph", 0.40 + i * 0.01, 0.08, 0.46)
            for i in range(4)]
    right = [_line(f"right body line number {i} of the paragraph", 0.40 + i * 0.01, 0.54, 0.90)
             for i in range(4)]
    mixed = [left[0], right[0], left[1], right[1], left[2], right[2], left[3], right[3]]
    out = reorder_lines_in_band([dict(x) for x in mixed], 0.50, (0.38, 0.46))
    xs = [l["x0"] for l in out]
    assert xs[:4] == [0.08] * 4, xs        # 先整条左栏
    assert xs[4:] == [0.54] * 4, xs        # 再整条右栏
