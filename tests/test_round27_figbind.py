"""v1.27.0 几何层规则单测（纯合成数据，不碰 PDF / 不碰 LLM / 不碰数据库）。

锁住 `zjnote/reading/figbind.py` 里五条"卡几何"规则与两个开关：
  · `_prose_ratio`        卡内正文覆盖率（所有方向性判据的基础）
  · `clamp_cards_out_of_prose`   盖在正文上的卡夹到墨迹带（需墨迹掩码 → 用假掩码）
  · `drop_cards_that_are_text`   与 body 块 IoU>0.6 的"假图卡"撤掉
  · `clip_cards_at_caption`      卡不许越过自己的题注
  · `expand_pixel_cards`         贴边外扩（**默认关**，必须显式开关才动）
  · `assign_captions_one_to_one` 同页多图一对一分配（**默认关**）
  · `rebind_cards_from_proposals` 像素重绑（"候选必须包住题注"这一条是关键判据）
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.reading import figbind as FB       # noqa: E402


def blk(role: str, x0: float, y0: float, x1: float, y1: float, text: str = "") -> dict:
    return {"role": role, "text": text, "col": 0,
            "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1}}


def card(role: str, rect: dict, *, idx: int = 100, kind: str = "caption_anchor:junk",
         mode: str = "expand", text: str = "Figure 1: example") -> dict:
    b = blk(role, rect["x0"], rect["y0"], rect["x1"], rect["y1"], text)
    b["unit"] = "figure"
    b["fig"] = {**rect, "idx": idx, "kind": kind, "crop_mode": mode}
    return b


def R(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("ZJNOTE_FIG_GEOM", "ZJNOTE_FIG_EXPAND", "ZJNOTE_FIG_ASSIGN"):
        monkeypatch.delenv(k, raising=False)
    yield


# ---------------------------------------------------------------- _prose_ratio
def test_prose_ratio_counts_body_overlap_only() -> None:
    blocks = [blk("body", 0.0, 0.0, 1.0, 0.5), blk("junk", 0.0, 0.5, 1.0, 1.0)]
    assert FB._prose_ratio(R(0.0, 0.0, 1.0, 0.5), blocks) == pytest.approx(1.0)
    assert FB._prose_ratio(R(0.0, 0.5, 1.0, 1.0), blocks) == pytest.approx(0.0)
    assert FB._prose_ratio(R(0.0, 0.25, 1.0, 0.75), blocks) == pytest.approx(0.5, abs=0.01)


# ---------------------------------------------------------------- 撤卡
def test_drop_card_that_is_a_body_block() -> None:
    body = blk("body", 0.1, 0.3, 0.9, 0.6, "一段正文")
    c = card("caption", R(0.1, 0.3, 0.9, 0.6), idx=100)
    n = FB.drop_cards_that_are_text([c, body])
    assert n == 1 and "fig" not in c


def test_drop_keeps_real_figure_card() -> None:
    body = blk("body", 0.1, 0.7, 0.9, 0.9, "另一段")
    c = card("caption", R(0.1, 0.05, 0.9, 0.3), idx=100)
    assert FB.drop_cards_that_are_text([c, body]) == 0 and c.get("fig")


def test_drop_never_touches_pixel_cards() -> None:
    body = blk("body", 0.1, 0.3, 0.9, 0.6, "正文")
    c = card("caption", R(0.1, 0.3, 0.9, 0.6), idx=300, kind="pixel:ink")
    assert FB.drop_cards_that_are_text([c, body]) == 0


# ---------------------------------------------------------------- 题注夹边
def test_clip_card_at_caption_below() -> None:
    """题注在卡内偏下 ⇒ 卡底夹到题注顶（p3 现场：0.073–0.300 → 0.073–0.237）。

    注意：生产里**卡块本身就是题注块**（`fig` 挂在题注块上），所以块的 `rect` 是题注矩形、
    `fig` 才是卡矩形。测试必须照这个形状造，否则规则的前置条件不成立。
    """
    c = card("caption", R(0.505, 0.073, 0.921, 0.300), idx=100)
    c["rect"] = R(0.515, 0.239, 0.920, 0.263)        # 题注块自身
    assert FB.clip_cards_at_caption([c]) == 1
    assert c["fig"]["y1"] == pytest.approx(0.237, abs=0.002)


def test_clip_skips_when_caption_outside() -> None:
    c = card("caption", R(0.505, 0.073, 0.921, 0.300), idx=100)
    c["rect"] = R(0.5, 0.6, 0.92, 0.62)              # 题注在卡外
    before = dict(c["fig"])
    assert FB.clip_cards_at_caption([c]) == 0
    assert c["fig"]["y1"] == before["y1"]


def test_clip_gives_up_if_too_aggressive() -> None:
    """夹完还剩不到 40% 高度 ⇒ 放弃（宁可不改）。

    造法：卡只有 0.077 高（0.073–0.150），题注 0.105–0.125 落在卡的**下半** →
    卡底会被夹到 0.103，只剩 0.030 = 39% < 40% → 必须放弃。
    """
    c = card("caption", R(0.505, 0.073, 0.921, 0.150), idx=100)
    c["rect"] = R(0.5, 0.105, 0.92, 0.125)
    assert FB.clip_cards_at_caption([c]) == 0


# ---------------------------------------------------------------- 外扩（默认关）
def test_expand_disabled_by_env(monkeypatch) -> None:
    """v1.27.0：外扩**默认开**（用户"质量第一"指示），`ZJNOTE_FIG_EXPAND=0` 可一键关（回滚开关）。"""
    monkeypatch.setenv("ZJNOTE_FIG_EXPAND", "0")
    c = card("caption", R(0.1, 0.1, 0.9, 0.3), idx=300, kind="pixel:ink", mode="asis")
    c["rect"] = R(0.1, 0.31, 0.9, 0.33)
    before = dict(c["fig"])
    assert FB.expand_pixel_cards([c]) == 0
    assert c["fig"] == before


def test_expand_runs_when_enabled(monkeypatch) -> None:
    """默认开：不设任何环境变量也会外扩（题注在下方，不会挡住上边扩张）。"""
    c = card("caption", R(0.1, 0.1, 0.9, 0.3), idx=300, kind="pixel:ink", mode="asis")
    c["rect"] = R(0.1, 0.31, 0.9, 0.33)              # 题注在卡**下方**，不会挡住上边扩张
    assert FB.expand_pixel_cards([c]) == 1
    assert c["fig"]["y0"] < 0.1


def test_expand_blocked_by_prose(monkeypatch) -> None:
    """正文紧贴卡下沿时不许外扩（+5% 正文覆盖的硬闸）。"""
    monkeypatch.setenv("ZJNOTE_FIG_EXPAND", "1")
    c = card("caption", R(0.1, 0.1, 0.9, 0.3), idx=300, kind="pixel:ink", mode="asis")
    c.pop("unit")
    prose = blk("body", 0.1, 0.30, 0.9, 0.6, "正文紧贴卡下沿")
    assert FB.expand_pixel_cards([c, prose]) == 0


# ---------------------------------------------------------------- 一对一分配（默认关）
def test_assign_respects_env_off(monkeypatch) -> None:
    """一对一分配默认开；`ZJNOTE_FIG_ASSIGN=0` 关掉后连"单卡"都直接返回 0。"""
    monkeypatch.setenv("ZJNOTE_FIG_ASSIGN", "0")
    c = card("caption", R(0.1, 0.35, 0.9, 0.6), idx=100)
    assert FB.assign_captions_one_to_one(None, "d", 1, [c]) == 0


# ---------------------------------------------------------------- 重绑：候选必须包住题注
def test_rebind_requires_candidate_to_contain_caption() -> None:
    """p3 的正解候选（0.073–0.300 包住题注 0.239–0.263）被接受；
    `2609.34244 p10` 那种"包不住题注"的候选被拒绝。"""
    c = card("caption", R(0.505, 0.263, 1.0, 0.602), idx=100)   # 脏卡（盖在正文上）
    c["rect"] = R(0.515, 0.239, 0.920, 0.263)                   # 题注块自身
    prose = blk("body", 0.51, 0.32, 1.0, 0.75, "正文正文正文")    # 正文在题注下方
    good = {"src": "inkband", **R(0.516, 0.073, 0.921, 0.300)}  # 包住题注 ✔
    bad = {"src": "inkband", **R(0.088, 0.336, 0.912, 0.514)}   # 包不住题注 ✘
    n = FB.rebind_cards_from_proposals(None, "d", 1, [c, prose], props=[good, bad])
    assert n == 1
    assert c["fig"]["y0"] == pytest.approx(0.073, abs=0.002)
    assert c["fig"]["rebind_src"] == "inkband"
