"""v1.16.0（R14）新增的门禁内核单测：图卡同栏绑定 · 热区定位 · 版本与缓存纪律。

这三条对应用户报的三个真问题：
  · DDR5 p3「fig2 出现两次、fig1 不在它该在的位置」→ 绑定缺同栏约束；
  · 「悬停框与文字框连中点都对不上」「长文本配窄框」→ 热区全靠 VLM 估算；
  · 「看不到迭代痕迹」→ 静态资源没有 Cache-Control，旧 JS 一直在跑。
"""
from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw

from zjnote.reading import labels as L
from zjnote.reading import tables as T


# --------------------------------------------------------------- 图卡同栏绑定
def _caption(text: str, x0: float, x1: float, y0: float, y1: float) -> dict:
    return {"block_id": "b" + text[:3], "role": "caption", "text": text,
            "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1}, "col": 0 if x0 < 0.5 else 1,
            "_lines": []}


def test_bind_figure_units_requires_same_column(monkeypatch, tmp_path):
    """左栏题注不能被右栏那个"更大"的图区抢走（用户实测：Fig.1 卡里放的是 Fig.2 的图）。"""
    from zjnote.reading import figures as F

    regions = [
        {"x0": 0.52, "y0": 0.05, "x1": 0.92, "y1": 0.25, "reason": "vector_figure"},   # 右栏（更大）
        {"x0": 0.08, "y0": 0.05, "x1": 0.48, "y1": 0.22, "reason": "vector_figure"},   # 左栏
    ]
    monkeypatch.setattr(F, "detect_regions", lambda *a, **k: regions)
    monkeypatch.setattr(F, "crop_region", lambda *a, **k: tmp_path / "x.png")
    monkeypatch.setattr(F, "looks_like_figure", lambda *a, **k: (True, {"ink": 0.2}))
    (tmp_path / "x.png").write_bytes(b"png")

    blocks = [
        _caption("Fig. 1. left figure caption", 0.08, 0.48, 0.24, 0.25),
        _caption("Fig. 2. right figure caption", 0.56, 0.90, 0.26, 0.27),
    ]
    out = T.bind_figure_units(None, "d", 1, blocks)
    left, right = out[0], out[1]
    assert left["fig"]["x0"] == pytest.approx(0.08, abs=0.01), "Fig.1 必须绑左栏图区"
    assert right["fig"]["x0"] == pytest.approx(0.52, abs=0.01), "Fig.2 必须绑右栏图区"
    assert left["fig"]["idx"] != right["fig"]["idx"], "两个题注不能共用一个图区"


def test_bind_figure_units_prefers_smallest_gap(monkeypatch, tmp_path):
    """同栏两个候选图区时，取**紧挨着题注**的那个（gap 优先于面积）。"""
    from zjnote.reading import figures as F

    regions = [
        {"x0": 0.08, "y0": 0.02, "x1": 0.48, "y1": 0.10, "reason": "image"},   # 远（但一样大）
        {"x0": 0.08, "y0": 0.16, "x1": 0.48, "y1": 0.24, "reason": "image"},   # 紧挨题注
    ]
    monkeypatch.setattr(F, "detect_regions", lambda *a, **k: regions)
    monkeypatch.setattr(F, "crop_region", lambda *a, **k: tmp_path / "y.png")
    monkeypatch.setattr(F, "looks_like_figure", lambda *a, **k: (True, {"ink": 0.2}))
    (tmp_path / "y.png").write_bytes(b"png")
    blocks = [_caption("Fig. 3. nearest caption", 0.08, 0.48, 0.25, 0.26)]
    out = T.bind_figure_units(None, "d", 1, blocks)
    assert out[0]["fig"]["y0"] == pytest.approx(0.16, abs=0.01)


# ------------------------------------------------------------------ 热区定位
def _png_with_rows(rows: list[tuple[int, int, int]], *, w: int = 400, h: int = 200) -> bytes:
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    for (y, x0, x1) in rows:
        d.rectangle([x0, y, x1, y + 12], fill=0)
    import io
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_ink_boxes_find_text_rows():
    png = _png_with_rows([(30, 40, 160), (70, 40, 150), (120, 200, 300)])
    boxes = L.ink_boxes(png)
    assert len(boxes) >= 3
    ys = sorted(round(b["y0"]) for b in boxes)[:3]
    assert ys[0] < 40 and ys[-1] > 100


def test_match_prefers_near_center_for_repeated_labels():
    """同一个标签出现多次时，按"离 VLM 原框中心最近"各归各位（否则会全吸到第一个框）。"""
    boxes = [
        {"x0": 20, "y0": 20, "x1": 120, "y1": 40, "text": "Multi-head Attention", "score": 0.9},
        {"x0": 220, "y0": 120, "x1": 320, "y1": 140, "text": "Multi-head Attention", "score": 0.9},
    ]
    r, idx = L._best_match("Multi-head Attention", boxes, set(), vlm_center=(270, 130), diag=400)
    assert idx == [1] and r > 0.9
    r2, idx2 = L._best_match("Multi-head Attention", boxes, set(), vlm_center=(70, 30), diag=400)
    assert idx2 == [0]


# ------------------------------------------------------------- 版本与缓存纪律
def test_build_id_is_stable_and_short():
    from zjnote.api import app as app_mod
    a = app_mod.BUILD_ID
    assert isinstance(a, str) and 6 <= len(a) <= 16
    assert app_mod._build_id() == a, "同一份 web 目录两次计算必须一致（否则前端会反复刷新）"
