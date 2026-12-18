"""r48 P1-4：几何单点化（`zjnote/reading/geom.py`）的永久回归测试。

覆盖：
  ① IoU 唯一实现的边界（相同/相离/半重叠/零面积/退化/`union <= EPS`/dict 与 4 元组等价）；
  ② **逐位等价**：与迁移前 11 处旧实现的公式副本对齐（`float.hex` 判等，任何"差不多"都会红）；
  ③ clamp01 / norm_rect / page_from_reg_box 的钳制、精度、size 分支；
  ④ region_id 反解健壮化（非法格式不再静默归 0）；
  ⑤ 迁移后的薄封装（figures._norm_rect / cropfit._clip / cropfit.iou / tables._iou / figfind._iou）
     仍与唯一实现等价；
  ⑥ 静态门：迁移过的文件里**不允许**再出现旧 IoU 公式指纹（防回退），前端 rail.js 必须锁定 EPS=1e-12。
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from zjnote.reading import geom

ROOT = Path(__file__).resolve().parents[1]


def _hex(v) -> str:
    return float(v).hex()


# ---------------------------------------------------------------------------
# ① IoU 语义
# ---------------------------------------------------------------------------
def test_iou_identical_rect_is_one():
    r = {"x0": 0.1, "y0": 0.2, "x1": 0.5, "y1": 0.6}
    assert geom.iou(r, r) == 1.0
    assert isinstance(geom.iou(r, r), float)


def test_iou_disjoint_is_zero():
    a = {"x0": 0.0, "y0": 0.0, "x1": 0.2, "y1": 0.2}
    b = {"x0": 0.5, "y0": 0.5, "x1": 0.7, "y1": 0.7}
    assert geom.iou(a, b) == 0.0
    assert geom.iou(b, a) == 0.0


def test_iou_half_overlap_exact():
    # a=[0,0.4]×[0,0.4]（面积 .16），b=[0.2,0.6]×[0,0.4]（面积 .16），交 .08
    a = {"x0": 0.0, "y0": 0.0, "x1": 0.4, "y1": 0.4}
    b = {"x0": 0.2, "y0": 0.0, "x1": 0.6, "y1": 0.4}
    assert geom.iou(a, b) == pytest.approx(1.0 / 3.0)


def test_iou_accepts_dict_and_tuple_equivalently():
    a = {"x0": 0.0, "y0": 0.0, "x1": 0.4, "y1": 0.4}
    b = {"x0": 0.2, "y0": 0.0, "x1": 0.6, "y1": 0.4}
    assert _hex(geom.iou(a, b)) == _hex(geom.iou((0.0, 0.0, 0.4, 0.4), (0.2, 0.0, 0.6, 0.4)))
    # int 入参也归一为 float 结果
    assert _hex(geom.iou((0, 0, 1, 1), (0, 0, 1, 1))) == _hex(1.0)


def test_iou_zero_area_and_inverted_rects():
    zero = {"x0": 0.3, "y0": 0.3, "x1": 0.3, "y1": 0.3}
    good = {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
    assert geom.iou(zero, good) == 0.0
    assert geom.iou(zero, zero) == 0.0
    inverted = {"x0": 0.8, "y0": 0.2, "x1": 0.1, "y1": 0.9}
    assert geom.iou(inverted, good) == 0.0


def test_iou_eps_boundary():
    """`union <= EPS` → 0.0；`union > EPS` → 正常比值（不许除零、也不许退化矩形给 1.0）。"""
    tiny = {"x0": 0.0, "y0": 0.0, "x1": 1e-6, "y1": 1e-6}     # 面积 1e-12
    assert geom.iou(tiny, tiny) == 0.0                        # union == 1e-12 == EPS
    a = {"x0": 0.0, "y0": 0.0, "x1": 2e-6, "y1": 1e-6}        # 面积 2e-12
    b = {"x0": 0.0, "y0": 0.0, "x1": 2e-6, "y1": 1e-6}
    assert geom.iou(a, b) == 1.0                              # union = 2e-12 > EPS
    # 自定义 eps 生效
    assert geom.iou(tiny, tiny, eps=1e-13) == 1.0


def test_iou_missing_key_raises_not_silent_zero():
    """缺键必须抛（旧部分实现用 `.get() or 0` 把坏矩形算成"在左上角"，那是幽灵卡同源问题）。"""
    with pytest.raises(KeyError):
        geom.iou({"x0": 0.0, "y0": 0.0, "x1": 0.1}, {"x0": 0.0, "y0": 0.0, "x1": 0.1, "y1": 0.1})


# ---------------------------------------------------------------------------
# ② 逐位等价：迁移前旧实现的公式副本
# ---------------------------------------------------------------------------
def _legacy_figures_iou(a, b):          # figures.py:289 / qa/figalign.py:18（迁移前）
    x0, y0 = max(a["x0"], b["x0"]), max(a["y0"], b["y0"])
    x1, y1 = min(a["x1"], b["x1"]), min(a["y1"], b["y1"])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    ua = (a["x1"] - a["x0"]) * (a["y1"] - a["y0"])
    ub = (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])
    return inter / max(1e-9, ua + ub - inter)


def _legacy_clamped_union_iou(a, b):    # figures.py:420（迁移前，union 无下限）
    ix = max(0.0, min(float(a["x1"]), float(b["x1"])) - max(float(a["x0"]), float(b["x0"])))
    iy = max(0.0, min(float(a["y1"]), float(b["y1"])) - max(float(a["y0"]), float(b["y0"])))
    inter = ix * iy
    ua = ((float(a["x1"]) - float(a["x0"])) * (float(a["y1"]) - float(a["y0"]))
          + (float(b["x1"]) - float(b["x0"])) * (float(b["y1"]) - float(b["y0"])) - inter)
    return inter / ua if ua > 0 else 0.0


def _legacy_layout_iou(a, b):           # layout.py:1521（迁移前，union 下限 1e-12）
    ix = max(0.0, min(float(a["x1"]), float(b["x1"])) - max(float(a["x0"]), float(b["x0"])))
    iy = max(0.0, min(float(a["y1"]), float(b["y1"])) - max(float(a["y0"]), float(b["y0"])))
    inter = ix * iy
    aa = (float(a["x1"]) - float(a["x0"])) * (float(a["y1"]) - float(a["y0"]))
    bb = (float(b["x1"]) - float(b["x0"])) * (float(b["y1"]) - float(b["y0"]))
    return inter / max(1e-12, aa + bb - inter)


# 覆盖：常规/贴边/相离/包含/退化到 EPS 附近/极小但合法 —— 正域网格
_GRID = [0.0, 1e-6, 0.05, 0.2, 0.4999, 0.5, 0.7, 0.9999, 1.0]


def _rects():
    out = []
    for x0 in _GRID:
        for x1 in _GRID:
            if x1 <= x0:
                continue
            out.append((x0, 0.1, x1, 0.9))
    out.append((0.2, 0.2, 0.2, 0.2))     # 零面积
    out.append((0.2, 0.5, 0.8, 0.1))     # 反向（y）
    return [{"x0": a, "y0": b, "x1": c, "y1": d} for a, b, c, d in out]


def test_iou_bit_identical_to_legacy_formulas():
    """对**全部**网格对（含边界）逐位相等：max|Δ|=0，且 `float.hex` 完全一致。"""
    rects = _rects()
    n = 0
    for a in rects:
        for b in rects:
            new = geom.iou(a, b)
            n += 1
            for legacy in (_legacy_figures_iou, _legacy_clamped_union_iou, _legacy_layout_iou):
                old = legacy(a, b)
                assert _hex(new) == _hex(old), (a, b, legacy.__name__, new, old)
    assert n > 1000


# ---------------------------------------------------------------------------
# ③ clamp / norm
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("v,expect", [(-1.5, 0.0), (-1e-12, 0.0), (0.0, 0.0), (0.5, 0.5),
                                      (1.0, 1.0), (1.0000001, 1.0), (2.0, 1.0)])
def test_clamp01(v, expect):
    assert geom.clamp01(v) == expect
    assert isinstance(geom.clamp01(v), float)


def test_norm_rect_size_clamp_round():
    out = geom.norm_rect((-59.5, 84.2, 595.3, 700.0), size=(595.28, 841.89))
    assert out == {"x0": 0.0, "y0": 0.1, "x1": 1.0, "y1": 0.8315}
    # 精度：4 位小数（round 语义与旧 `_norm_rect` 相同）
    out2 = geom.norm_rect((1.0, 2.0, 3.0, 4.0), size=(7.0, 9.0))
    assert out2 == {"x0": 0.1429, "y0": 0.2222, "x1": 0.4286, "y1": 0.4444}


def test_norm_rect_ndigits_none_keeps_full_precision():
    out = geom.norm_rect({"x0": 0.123456789, "y0": 0.2, "x1": 0.9, "y1": 1.1}, ndigits=None)
    assert out["x0"] == 0.123456789
    assert out["y1"] == 1.0                     # clamp 仍生效
    assert out["y1"] == 1.0


def test_norm_rect_clamp_false_keeps_out_of_range():
    out = geom.norm_rect({"x0": -0.1, "y0": 0.0, "x1": 1.2, "y1": 1.0}, clamp=False, ndigits=None)
    assert out == {"x0": -0.1, "y0": 0.0, "x1": 1.2, "y1": 1.0}


def test_norm_rect_bit_identical_to_legacy_norm_and_clip():
    """旧 `figures._norm_rect`（size+round4）与 `cropfit._clip`（无 size、无 round）逐位对齐。"""
    import random
    rnd = random.Random(48)
    for _ in range(300):
        w, h = rnd.uniform(400.0, 900.0), rnd.uniform(400.0, 900.0)
        x0, x1 = sorted((rnd.uniform(-0.1, 1.1) * w, rnd.uniform(-0.1, 1.1) * w))
        y0, y1 = sorted((rnd.uniform(-0.1, 1.1) * h, rnd.uniform(-0.1, 1.1) * h))
        legacy = {"x0": round(max(0.0, min(1.0, x0 / w)), 4),
                  "y0": round(max(0.0, min(1.0, y0 / h)), 4),
                  "x1": round(max(0.0, min(1.0, x1 / w)), 4),
                  "y1": round(max(0.0, min(1.0, y1 / h)), 4)}
        new = geom.norm_rect((x0, y0, x1, y1), size=(w, h))
        assert {k: _hex(v) for k, v in new.items()} == {k: _hex(v) for k, v in legacy.items()}


# ---------------------------------------------------------------------------
# ④ region_id 反解
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rid,expect", [
    ("r0", 0), ("r1", 1), ("r100", 100), ("r007", 7),
    ("", None), (None, None), ("r", None), ("R1", None), ("r-1", None), ("r1.5", None),
    ("1", None), ("rr1", None), ("r 1", None), ("r1\n", None),
])
def test_region_idx_strict(rid, expect):
    assert geom.region_idx(rid) == expect


def test_region_idx_trailing_newline_is_not_silently_accepted():
    """`\\Z` 锚 + fullmatch：带换行/空白的 id 必须判非法（`$` 会放过 `r1\\n`，旧实现静默归 0）。"""
    assert geom.region_idx("r1\n") is None


# ---------------------------------------------------------------------------
# ⑤ 迁移后的薄封装 / 调用点
# ---------------------------------------------------------------------------
def test_wrappers_delegate_to_geom():
    from zjnote.reading import cropfit, figures, tables
    a = {"x0": 0.1, "y0": 0.1, "x1": 0.6, "y1": 0.6}
    b = {"x0": 0.3, "y0": 0.2, "x1": 0.8, "y1": 0.9}
    expect = _hex(geom.iou(a, b))
    assert _hex(figures._norm_rect(0.1 * 100, 0.1 * 200, 0.6 * 100, 0.6 * 200, 100, 200, "image")["x0"]) \
        == _hex(geom.norm_rect((0.1, 0.1, 0.6, 0.6))["x0"])
    assert _hex(cropfit.iou(a, b)) == expect
    assert _hex(tables._iou(a, b)) == expect
    assert {k: _hex(v) for k, v in cropfit._clip(a).items()} == \
        {k: _hex(v) for k, v in geom.norm_rect(a, ndigits=None).items()}


def test_figures_to_page_coords_clamps_out_of_range():
    from zjnote.reading import figures
    reg = {"x0": 0.2, "y0": 0.1, "x1": 0.8, "y1": 0.9}
    assert figures._to_page_coords([-1.0, 0.1, 2.0, 1.2], reg) == [0.0, 0.18, 1.0, 1.0]
    # 在域内：与旧公式逐位一致（round4）
    assert figures._to_page_coords([0.1, 0.2, 0.3, 0.4], reg) == [
        round(0.2 + 0.1 * 0.6, 4), round(0.1 + 0.2 * 0.8, 4),
        round(0.2 + 0.3 * 0.6, 4), round(0.1 + 0.4 * 0.8, 4)]


def test_figures_fig_idx_validation_reports_and_falls_back(capsys):
    from zjnote.reading import figures
    assert figures._fig_idx_of({"idx": 3}, doc_id="d/p", page=1) == 3
    assert figures._fig_idx_of({"idx": True}, doc_id="d/p", page=1) == 0     # bool 不是合法 idx
    assert figures._fig_idx_of({}, doc_id="d/p", page=2) == 0
    err = capsys.readouterr().err
    assert "图卡 idx 非法" in err


def test_dedupe_regions_invalid_region_id_keeps_last_without_crash():
    """`region_id` 非法时不去反解成 0 号（旧实现 `"r"`→0 会取 0 号图卡当基准）。"""
    from zjnote.reading import figures
    regions = [{"region_id": "r", "crop_rect": {"x0": 0.0, "y0": 0.0, "x1": 0.2, "y1": 0.2}},
               {"region_id": "r", "crop_rect": {"x0": 0.5, "y0": 0.5, "x1": 0.9, "y1": 0.9}}]
    pairs = {0: {"x0": 0.0, "y0": 0.0, "x1": 0.2, "y1": 0.2}}
    dropped = figures._dedupe_regions(regions, pairs)
    assert dropped == 1
    assert len(regions) == 1                      # 保留最后一份（无可信 idx 时的确定性规则）
    assert regions[0]["crop_rect"]["x0"] == 0.5


# ---------------------------------------------------------------------------
# ⑥ 静态门：禁止回退（旧公式指纹 / 前端 EPS）
# ---------------------------------------------------------------------------
_MIGRATED = ["zjnote/reading/figures.py", "zjnote/reading/cropfit.py", "zjnote/reading/layout.py",
             "zjnote/reading/tables.py", "zjnote/reading/figfind.py",
             "zjnote/qa/figalign.py", "zjnote/qa/figbench.py"]
# 旧 IoU 公式指纹：迁移后这些写法只允许出现在 geom.py（以及 P1-4b 的 figtruth/figbind）
_FINGERPRINTS = [
    "max(1e-9, ua + ub - inter)",
    "max(1e-9, ua)",
    "max(1e-9, aa + bb - inter)",
    "inter / ua if ua > 0 else 0.0",
    "return inter / (aa + bb - inter)",
]


@pytest.mark.parametrize("rel", _MIGRATED)
def test_no_legacy_iou_formula_left(rel):
    src = (ROOT / rel).read_text(encoding="utf-8")
    for fp in _FINGERPRINTS:
        assert fp not in src, f"{rel} 又出现了旧 IoU 公式：{fp}"


def test_rail_js_iou_locked_to_geom():
    src = (ROOT / "web/js/reader/rail.js").read_text(encoding="utf-8")
    assert "zjnote/reading/geom.py" in src, "前端 _iou 必须注释锁定与后端 geom.iou 同源"
    assert "ua > 1e-12" in src, "前端 _iou 的 epsilon 必须与 geom.EPS(1e-12) 一致"
