"""v1.54.0 内容管线 A2 回归：PDF 文本层污染（乱序/数字墙/图内幽灵文字）的通用修复。

背景（v1.53.11 严格验收 P0 · `ml.training/2611.11238#p3`）：
  PDF 页内的矢量 Figure XObject 自带另一套坐标系里的文字，pdfplumber/pdfminer 会把它们
  以**错误坐标**抽出来，和正文行叠在同一个基线/区域 → 块文本变成
  `waiting no longer on on its its …`、`1 2 3 4 1 2 3 4 …` 的乱序数字墙，
  正常公式/图也没有原图卡承载。

这里的测试只断言**通用机制**（不写死文件/页号/key）：
  1. 行污染检测：越界坐标（x1/y1 > 1.02）、LaTeXiT/base64 长 payload、大量相邻重复词
     + 同基线重叠行 → 判定为"文本层被污染"，需要干净重抽；
  2. 碎片区域兜底：高风险页（≥2 公式原图卡或大量隐藏图内块）里连续不可读碎块
     必须被隐藏，并由**原页区域裁图卡**承载（可回源）；
  3. 真实夹具页（acc-lib 存在时只读跑）：干净正文保留、无数字墙/重复词可见卡、
     公式/图区由原图卡承载。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# 合成页行（模拟 pdfplumber 抽出的被污染文本层）
# ---------------------------------------------------------------------------

def _line(n, x0, y0, x1, y1, t, *, size=10.0):
    return {"n": n, "cs": 0, "ce": len(t), "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "t": t, "size": size, "c": -1}


def _clean_lines():
    rows = [
        (0.176, 0.092, 0.824, 0.107, "Empirically, FRESCO improves asynchronous pipeline-parallel training across model scales and"),
        (0.176, 0.106, 0.824, 0.121, "pipeline depths, achieving lower loss than representative asynchronous baselines in an established"),
        (0.176, 0.258, 0.348, 0.278, "2 Problem analysis"),
        (0.176, 0.291, 0.826, 0.307, "We begin by presenting a detailed formulation of the parameter inconsistency problem in asyn-"),
        (0.176, 0.305, 0.661, 0.320, "chronous pipeline-parallel training and the forward-equivalence condition."),
        (0.176, 0.336, 0.824, 0.360, "Preliminary A pipeline-parallel training setup partitions a model F = fP across multiple"),
        (0.176, 0.828, 0.824, 0.845, "Forward-equivalence condition Attending to the gradient computation in (5), we identify the"),
        (0.176, 0.842, 0.824, 0.858, "inconsistency between the returned error signal e+ and the parameter state used in the local Jacobian"),
    ]
    return [_line(i, *r) for i, r in enumerate(rows)]


def _ghost_lines():
    """图内幽灵文字：越界（x1>1.02）、同基线覆盖正文、数字墙、重复词、LaTeXiT payload。"""
    rows = [
        (0.537, 0.030, 1.039, 0.037, "Stage 4 1 2 3 4 1 2 3 4 1 1 2 2 3 3 4 4 5 5 6"),
        (0.613, 0.029, 1.060, 0.036, "1 2 3 4 1 2 3 4 1 2 3 4 1 2 3 4"),
        (0.536, 0.031, 1.070, 0.040, "waiting no longer on on its its forming a proper asynchronous derivative chain"),
        (0.574, 0.106, 1.035, 0.121, "Stage 1 2 1 1 2 2 2 3 1 3 3 4 2 4 4 3 baselines 4"),
        (0.600, 0.120, 1.030, 0.135, "1 2 1 3 2 1 4 3 2 1 3 1 4 4 2 2 1 5 3 3 5 2 6 4 5 4 6 3 7 5 6"),
        (0.536, 0.087, 0.900, 0.097, 'Paramsteatteer <latexit sha1_base64="WL8tLovw+ZvLUJryYm2mFtCpTbM=">'
                                   + "A" * 160 + "</latexit>"),
        (0.919, 0.086, 1.068, 0.097, 'w <latexit sha1_base64="4mVzPtgSPqYAMvY0o1ZVAywrkEs=">'
                                     + "B" * 160 + "</latexit>"),
    ]
    return [_line(100 + i, *r) for i, r in enumerate(rows)]


def _block(bid, role, x0, y0, x1, y1, text, **kw):
    b = {"block_id": bid, "role": role, "text": text, "raw": text,
         "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
         "line_ids": [], "sentences": [], "order": 0, "size": 10.0}
    b.update(kw)
    return b


# ---------------------------------------------------------------------------
# 1. 行污染检测
# ---------------------------------------------------------------------------

def test_contamination_detector_clean_page_silent():
    from zjnote.reading import layout as lay
    reason = lay.lines_contamination_reason(_clean_lines())
    assert not reason, reason


def test_contamination_detector_flags_ghost_layer():
    from zjnote.reading import layout as lay
    lines = _clean_lines() + _ghost_lines()
    reason = lay.lines_contamination_reason(lines)
    assert reason, "越界/数字墙/重复词/LaTeXiT payload 页必须判定为文本层污染"
    # 理由可审计：至少点名一种特征
    assert re.search(r"oob|payload|latexit|repeat|overlap", reason, re.I), reason


def test_contamination_detector_not_fooled_by_clean_table_page():
    """正常数字表/坐标轴页（无越界、无 LaTeXiT、无重复词）不得触发重抽。"""
    from zjnote.reading import layout as lay
    rows = [
        (0.10, 0.20, 0.45, 0.22, "Generator / verifier"),
        (0.47, 0.20, 0.90, 0.22, "Best-of-4 Pair Guided Cost Best-of-4 Pair"),
        (0.10, 0.23, 0.45, 0.25, "GSM8K verifier"),
        (0.47, 0.23, 0.90, 0.25, "22.0 0.778 30.2 2.0 30.2 0.659"),
        (0.47, 0.26, 0.90, 0.28, "23.8 0.616 37.6 2.8 33.4 0.757"),
        (0.10, 0.40, 0.90, 0.42, "We evaluate the probability of final-answer success under the continuation policy."),
        (0.10, 0.43, 0.90, 0.45, "Every observed block boundary inherits that trajectory's outcome."),
    ]
    lines = [_line(i, *r) for i, r in enumerate(rows)]
    assert not lay.lines_contamination_reason(lines)


# ---------------------------------------------------------------------------
# 2. 碎片区域检测 + 原页区域裁图兜底
# ---------------------------------------------------------------------------

def _fragmentary_blocks():
    blocks = [
        _block("b0", "body", 0.10, 0.06, 0.90, 0.09,
               "Empirically, FRESCO improves asynchronous pipeline-parallel training across model scales."),
        _block("b1", "heading", 0.10, 0.10, 0.40, 0.12, "2 Problem analysis"),
        # 数字墙表块
        _block("b2", "table", 0.18, 0.14, 1.11, 0.19,
               "1 2 3 4 1 2 3 4 1 1 2 2 3 3 4 4 5 5 6 1 2 3 43 1 2 3 4",
               tbl={"rows": [["1 2 3 4 1 2 3 4"]], "cols": 3}),
        # 乱序/重复词 body
        _block("b3", "body", 0.18, 0.19, 1.11, 0.24,
               "waiting no longer on on its its forming a proper asynchronous derivative chain "
               "baselines with the at error"),
        _block("b4", "body", 0.51, 0.23, 1.04, 0.25,
               "FRESCO caches downstream downstream error error derivative signal signal after after chain reading reading"),
        _block("b5", "body", 0.51, 0.24, 1.07, 0.26,
               "81 only compact dominant feature spectra rather than full parameter copies, its memory overhead "
               "derivative derivative"),
        _block("b6", "junk", 0.51, 0.26, 1.07, 0.28, "1 2 3 4 1 2 3 4 1 2 3 4", junk=True),
        # 不可读 heading 数字行
        _block("b7", "heading", 0.51, 0.29, 1.04, 0.31, "1 2 3 4 1 2 3 4 1 2 3 4"),
        # 干净正文（必须保留）
        _block("b8", "body", 0.18, 0.72, 0.97, 0.81,
               "One property exposed by this formulation is how inconsistency becomes more severe for earlier pipeline stages."),
        _block("b9", "heading", 0.18, 0.83, 0.44, 0.85, "3 Method"),
    ]
    # 高风险页特征：3 张公式原图卡 + 大量隐藏图内块
    for i in range(3):
        blocks.append(_block(f"f{i}", "figure", 0.18, 0.42 + i * 0.08, 1.0, 0.50 + i * 0.08, "",
                             _formula_image=True,
                             fig={"idx": i, "x0": 0.18, "y0": 0.42 + i * 0.08,
                                  "x1": 1.0, "y1": 0.50 + i * 0.08,
                                  "kind": "formula_region", "formula_region": True}))
    for i in range(12):
        blocks.append(_block(f"h{i}", "figure_text", 0.2, 0.42, 0.5, 0.5,
                             f"ghost label {i}", _hidden_inside_figure=True))
    return blocks


def test_fragment_region_fallback_hides_unreadable_and_adds_region_card():
    from zjnote.reading import layout as lay
    blocks = _fragmentary_blocks()
    before_ids = {b["block_id"] for b in blocks}
    n = lay.fragment_region_fallback(blocks, settings=None, doc_id="test/doc", page=1)
    assert n >= 1, "高风险页的连续不可读碎片区域必须生成原图区域卡"
    # ① 碎片块被隐藏（图内承载；保留原文可回源）
    for bid in ("b2", "b3", "b4", "b5", "b7"):
        b = next(x for x in blocks if x["block_id"] == bid)
        assert b.get("_hidden_inside_figure") is True, (bid, b.get("role"))
        assert b.get("_fragment_absorbed") is True, bid
        assert (b.get("text") or "").strip(), "回源文本不得被删空"
    # ② 干净正文/标题保持可见
    for bid in ("b0", "b1", "b8", "b9"):
        b = next(x for x in blocks if x["block_id"] == bid)
        assert not b.get("_hidden_inside_figure"), bid
        assert b.get("role") in ("body", "heading"), (bid, b.get("role"))
        assert not b.get("junk"), bid
    # ③ 新区域原图卡：覆盖碎片块 y 区间，fig 可渲染/可回源
    cards = [b for b in blocks if b.get("_fragment_image")]
    assert cards, [b.get("block_id") for b in blocks]
    card = cards[0]
    assert card.get("role") == "figure" and isinstance(card.get("fig"), dict)
    f = card["fig"]
    assert f.get("idx") is not None
    assert str(f.get("kind") or "") == "fragment_region"
    assert f["y0"] <= 0.14 + 1e-6 and f["y1"] >= 0.31 - 1e-6, f
    # 新卡不动干净正文
    assert f["y1"] < 0.72 - 0.005, f
    # 原图卡不携带不可读文本（避免被当正文/翻译）
    assert not (card.get("text") or "").strip()
    # 新卡插在可见流里
    assert any(b["block_id"] not in before_ids for b in blocks if b.get("_fragment_image"))


def test_fragment_region_fallback_noop_on_normal_page():
    from zjnote.reading import layout as lay
    blocks = [
        _block("b0", "body", 0.10, 0.10, 0.90, 0.14, "A clean paragraph with normal prose and no repetition."),
        _block("b1", "body", 0.10, 0.16, 0.90, 0.20, "Another clean paragraph."),
        _block("b2", "figure", 0.10, 0.30, 0.90, 0.60, "", fig={"idx": 0, "x0": 0.1, "y0": 0.3,
                                                              "x1": 0.9, "y1": 0.6, "kind": "image"}),
    ]
    n = lay.fragment_region_fallback(blocks, settings=None, doc_id="test/doc", page=2)
    assert n == 0
    assert not any(b.get("_fragment_image") for b in blocks)
    assert all(not b.get("_hidden_inside_figure") for b in blocks)


def test_fragment_region_fallback_requires_high_risk_page():
    """只有"碎块"但无高风险特征（无公式卡、隐藏图内块少）→ 不触发整块图卡兜底。"""
    from zjnote.reading import layout as lay
    blocks = [
        _block("b0", "body", 0.10, 0.10, 0.90, 0.14, "waiting no longer on on its its forming a proper chain"),
        _block("b1", "body", 0.10, 0.16, 0.90, 0.20, "1 2 3 4 1 2 3 4 1 2 3 4"),
    ]
    n = lay.fragment_region_fallback(blocks, settings=None, doc_id="test/doc", page=3)
    assert n == 0
    assert not any(b.get("_hidden_inside_figure") for b in blocks)


# ---------------------------------------------------------------------------
# 3. 真实夹具（acc-lib 只读；没有夹具库时跳过）
# ---------------------------------------------------------------------------

ACC = Path(os.environ.get("ZJNOTE_V154_ACC_LIB", "/var/tmp/v15311-acc-lib"))
FIXTURE_DOC = "ml.training/2611.11238"


def _frag_ratio(text: str) -> tuple[float, float]:
    ws = text.split()
    if len(ws) < 3:
        return 0.0, 0.0
    toks = [w.strip(".,;:()[]").lower() for w in ws]
    rep = sum(1 for a, b in zip(toks, toks[1:]) if a == b)
    num = sum(1 for w in ws if re.fullmatch(r"[+\-−]?\d+(?:[.,]\d+)?%?", w))
    return rep / len(ws), num / len(ws)


@pytest.mark.real_library
def test_real_a2_page_clean_after_fix(monkeypatch):
    if not (ACC / "data" / "index.sqlite").is_file():
        pytest.skip("acc-lib 夹具库不存在")
    monkeypatch.setenv("ZJNOTE_HOME", str(ACC))
    # `.env` 的 ZJNOTE_DATA_DIR 优先级高于库根：前面 real_library 测试跑过 load_settings()
    # 后它可能留在 os.environ 里（指向 dev 库），必须清掉才能真正读 acc-lib 夹具。
    monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
    monkeypatch.setenv("ZJNOTE_BLOCKS_CACHE", "0")        # 强制按当前代码重算（只读）
    from zjnote.config import load_settings
    from zjnote.reading import layout as lay
    s = load_settings()
    # with_cont=False：本用例只验证 p3 内容修复；默认 with_cont=True 会连带冷算上一页 p2
    # （p2 自身也是污染页、约 4–5s），使单测冷启动翻倍且与 p3 修复无关。
    pb = lay.page_blocks(s, FIXTURE_DOC, 3, write=False, with_cont=False)
    blocks = pb["blocks"]
    assert blocks, "夹具页应产出块"
    visible = [b for b in blocks if not b.get("junk") and not b.get("_hidden_inside_figure")
               and str(b.get("role") or "") not in ("junk", "figure_text")]
    assert visible, "不能整页空白"

    # ① 不再有不可读碎片：数字墙 / 连续重复词 / LaTeXiT 垃圾
    for b in visible:
        t = str(b.get("text") or "")
        assert "<latexit" not in t, (b.get("block_id"), t[:80])
        rr, nr = _frag_ratio(t)
        if str(b.get("role")) not in ("table", "caption"):
            assert not (len(t.split()) >= 8 and rr >= 0.25), (b.get("block_id"), b.get("role"), t[:100])
            assert not (len(t.split()) >= 8 and nr >= 0.5), (b.get("block_id"), b.get("role"), t[:100])
        # 所有可见块不得越出页面（被污染坐标的典型特征）
        r = b.get("rect") or {}
        assert float(r.get("x1") or 0) <= 1.03 and float(r.get("y1") or 0) <= 1.03, (b.get("block_id"), r)

    # ② 正常正文保留（含被图卡相邻规则误吸的引导段）
    vis_text = "\n".join(str(b.get("text") or "") for b in visible)
    assert "Empirically, FRESCO improves asynchronous pipeline-parallel training" in vis_text
    assert "Forward-equivalence condition" in vis_text or "reverse-mode chain-rule" in vis_text
    assert "Problem analysis" in vis_text or "2 Problem analysis" in vis_text
    assert "A close look at asynchronous pipelining" in vis_text
    assert "where ∂sf" in vis_text or "reverse-mode chain-rule operations" in vis_text

    # ③ 公式/图区域由原图卡承载（不可读碎片不再冒充正文）：
    #    · 公式 (1)-(5)+Figure 3 图区：ink 原图区域卡；
    #    · 落在图卡下沿外的公式 (6) `∆= −U(g) ▷Compute update, (6)`：补出的公式原图卡。
    fig_cards = [b for b in blocks if isinstance(b.get("fig"), dict)]
    assert fig_cards, "p3 的公式/图区域必须有原图卡承载"
    assert any(
        float(b["fig"]["x1"]) >= 0.57 and float(b["fig"]["x0"]) <= 0.30
        and float(b["fig"]["y0"]) <= 0.56 and float(b["fig"]["y1"]) >= 0.64
        for b in fig_cards), "公式 (1)-(5)+Figure 3 图区应有原图卡覆盖"
    formula_cards = [b for b in fig_cards if b.get("_formula_image") or b.get("_fragment_image")]
    assert formula_cards, "图卡下沿外的公式 (6) 必须补原图卡，不能只隐藏"
    assert any(float(b["fig"]["y0"]) <= 0.66 and float(b["fig"]["y1"]) >= 0.67
               and float(b["fig"]["x0"]) <= 0.25 and float(b["fig"]["x1"]) >= 0.50
               for b in formula_cards), "公式 (6) 原图卡应覆盖 `∆= −U(g)` 与 `▷Compute update,`"
    # 题注文本干净（不再吞正文 / 不含图内幽灵 token）
    caps = [b for b in blocks if str(b.get("role") or "") == "caption"]
    assert caps, "Figure 3 题注应独立成块"
    assert any("Figure 3" in str(b.get("text") or "") and "Parameter-inconsistent" in str(b.get("text") or "")
               for b in caps), [b.get("text") for b in caps]
    assert all("where ∂sf" not in str(b.get("text") or "") for b in caps), "题注不得吞掉下一段正文"
    assert all("𝑡𝑡" not in str(b.get("text") or "") for b in visible)
