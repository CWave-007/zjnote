"""v1.37.0 续修：正文区栏缝 / 行切分 / 图内文字识别（2026-11-17）。

每个用例都对应一个**实测过的病灶**（不是编的例子）：

  · ① 《AgentSSL》p1：`body_gutter` 旧判据在**六个滑动窗全部通过**（含通栏摘要段），
        于是切分用错了区间；正文行与图注行互相粘连 → 阅读器里 Introduction 与 Figure 1
        题注交替出现。新判据要求"两栏都排到缝边"，摘要段不成立。
  · ② `_split_row_at_gutter` 要求间隙 ≥2% 页宽 → 该页 1.47% 的窄栏缝一行都切不开。
  · ③ 图内标签夹在正文行末尾（只有一个词、且在栏缝右侧）时必须切开。
  · ④ `_extract_safe` 先 join 再取队列 → 子进程写满管道阻塞 → **全库重抽一篇也写不进**。
  · ⑤ VLM 输出撞 6000 token 上限 → JSON 被截断，尾部（图下半部分）静默丢失。
  · ⑥ 缩写被 OCR 读坏大小写（`SSL` → `sSL`）→ 对不上术语表。
"""
from __future__ import annotations

import json
import sqlite3

import pytest


def _w(x0, y0, x1, y1, text="w", size=10.0):
    """构造一个 pdfplumber 风格的词（坐标是磅）。"""
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "top": y0, "bottom": y1,
            "text": text, "size": size, "fontname": "F1", "upright": True}


# ---------------------------------------------------------------- ① 栏缝检测
def test_body_window_gutter_rejects_justified_single_column():
    """**通栏两端对齐**的正文不许被判出栏缝（旧判据在这里六个窗口全部误通过）。"""
    from zjnote.rag.index import _body_window_gutter

    W, H = 600.0, 800.0
    words = []
    # 单栏正文：每行从 110 排到 490（页面中部），行内词间距均匀
    y = 200.0
    for i in range(24):
        x = 110.0
        while x < 470:
            words.append(_w(x, y, x + 28, y + 12, f"t{i}_{int(x)}"))
            x += 32
        y += 16
    assert _body_window_gutter(words, W, H, want_band=True) is None


def test_body_window_gutter_finds_two_column_band():
    """两栏都**排到缝边**（左栏右缘齐、右栏左缘齐）时必须检出，并给出 y 区间。"""
    from zjnote.rag.index import _body_window_gutter

    W, H = 600.0, 800.0
    words = []
    # 上部：通栏标题/摘要（横跨整幅）——不许成为证据
    for i in range(6):
        y = 60.0 + i * 14
        words.append(_w(140, y, 460, y + 11, f"abs{i}"))
    # 正文双栏：左栏 110–290、右栏 310–490，各 10 行（每行 3 个词，凑够窗口词数下限）
    for i in range(10):
        y = 320.0 + i * 15
        for k, (a, b) in enumerate(((110, 160), (164, 220), (224, 290))):
            words.append(_w(a, y, b, y + 12, f"left{i}{k}"))
        for k, (a, b) in enumerate(((310, 360), (364, 420), (424, 490))):
            words.append(_w(a, y, b, y + 12, f"right{i}{k}"))
    got = _body_window_gutter(words, W, H, want_band=True)
    assert got, "双栏正文段未检出栏缝"
    gx, y0, y1 = got
    assert abs(gx - 300.0) <= 6.0, gx
    # 返回的 y 区间是**归一化**的（0~1），须覆盖正文双栏段（y 320~455 磅 / 800 磅 = 0.40~0.57）
    assert y0 <= 0.41 and y1 >= 0.56, (y0, y1)


# ---------------------------------------------------------------- ② 窄栏缝切分
def test_split_row_at_gutter_handles_narrow_gutter():
    """栏缝只有 1.47% 页宽（《AgentSSL》p1 实测）时也要切开。"""
    from zjnote.rag.index import _split_row_at_gutter

    W = 612.0
    row = [_w(108, 630, 150, 642, "ing engineering cost,"),
           _w(154, 630, 200, 642, "but relies on"),
           _w(204, 630, 297, 642, "human labeled data."),
           _w(306, 630, 360, 642, "fining executable"),
           _w(364, 630, 420, 642, "code based on"),
           _w(424, 630, 505, 642, "task feedback.")]
    cut = _split_row_at_gutter(row, 0.5 * W, W)
    assert cut and len(cut) == 2, cut
    left_txt = " ".join(x["text"] for x in cut[0])
    right_txt = " ".join(x["text"] for x in cut[1])
    assert "labeled" in left_txt and "fining" not in left_txt, left_txt
    assert "feedback" in right_txt and "labeled" not in right_txt, right_txt


def test_split_row_at_gutter_keeps_section_number_with_heading():
    """`1 Introduction` 里的 `1` 是**右段左侧的节号**，不许被切成独立的左段。"""
    from zjnote.rag.index import _split_row_at_gutter

    W = 612.0
    row = [_w(108, 465, 114, 477, "1", size=12.0),
           _w(126, 465, 191, 477, "Introduction", size=12.0)]
    assert _split_row_at_gutter(row, 0.5 * W, W) is None


def test_split_row_at_gutter_splits_small_figure_label():
    """图内小字（3.7pt）落在栏缝右侧很远处时，也要从正文行里切出去。"""
    from zjnote.rag.index import _split_row_at_gutter

    W = 612.0
    row = [_w(106, 511, 130, 521, "— Werner", size=10.0),
           _w(134, 511, 195, 521, "Heisenberg", size=10.0),
           _w(405, 505, 442, 509, "Agents human are engineering reducing", size=3.7),
           _w(405, 509, 441, 513, "human effort engineering", size=3.7)]
    cut = _split_row_at_gutter(row, 0.5 * W, W)
    assert cut and len(cut) == 2, cut
    left_txt = " ".join(x["text"] for x in cut[0])
    assert "Heisenberg" in left_txt and "engineering" not in left_txt, left_txt
    assert all(float(x["size"]) < 5 for x in cut[1]), [x["size"] for x in cut[1]]


# ---------------------------------------------------------------- ③ 栏归属
def test_cluster_lines_tags_band_columns():
    """验明栏缝后，行必须带栏号（c=0/1），否则 `group_lines` 会把两栏行并成一块。"""
    from zjnote.rag.index import _cluster_lines_v2

    W, H = 600.0, 800.0
    words = []
    for i in range(6):
        y = 330.0 + i * 15
        words.append(_w(110, y, 180, y + 12, f"left {i}a"))
        words.append(_w(184, y, 290, y + 12, f"left {i}b"))
        words.append(_w(310, y, 380, y + 12, f"right {i}a"))
        words.append(_w(384, y, 490, y + 12, f"right {i}b"))
    lines, _ = _cluster_lines_v2(words, W, H, col=-1, gutter_x=300.0,
                                 gutter_band=(0.35, 0.85))
    cols = {l["t"]: l.get("c") for l in lines}
    assert cols.get("left 0a left 0b") == 0 or cols.get("left 0a") == 0, cols
    assert any(v == 1 for v in cols.values()), cols
    assert any(v == 0 for v in cols.values()), cols


# ---------------------------------------------------------------- ④ 抽取不卡死
@pytest.mark.real_library
def test_extract_safe_returns_pages():
    """`_extract_safe` 必须先收队列再 join，否则大 payload 写满管道 → 每篇都"超时"。"""
    import pathlib

    from zjnote.config import load_settings
    from zjnote.core import files as F
    from zjnote.rag.index import _extract_safe

    try:
        conn = sqlite3.connect("data/index.sqlite")
        row = conn.execute("SELECT doc_id FROM page_layout LIMIT 1").fetchone()
        conn.close()
    except Exception:
        row = None
    if not row:
        import pytest
        pytest.skip("真实库不可用")
    s = load_settings()
    d, pid = F.split_doc_id(row[0])
    pdf = F.pdf_path(s, d, pid)
    if not pdf or not pathlib.Path(str(pdf)).is_file():
        import pytest
        pytest.skip("该篇没有 PDF")
    res = _extract_safe(str(pdf), 120)
    assert res.get("pages"), res.get("warnings")
    assert not any("超时" in w for w in (res.get("warnings") or [])), res.get("warnings")


# ---------------------------------------------------------------- ⑤ 截断识别 + 分片
def test_hit_output_cap_detects_truncation():
    from zjnote.reading.figures import _hit_output_cap

    class _R:
        def __init__(self, n):
            self.tokens_out = n

    assert _hit_output_cap(_R(6000), 6000) is True
    assert _hit_output_cap(_R(8000), 8000) is True
    assert _hit_output_cap(_R(3043), 6000) is False


def test_vlm_ocr_region_tiles_when_truncated(monkeypatch):
    """整区识别撞上限时必须纵向分片重识别，并把分片结果换算回整区坐标。"""
    from zjnote.reading import figures as FG

    calls = {"n": 0}

    class _R:
        def __init__(self, n):
            self.tokens_out = n
            self.cached = False

    def fake_salvage(llm, task, prompt, images, **kw):
        calls["n"] += 1
        if calls["n"] == 1:                      # 整区：撞上限，只给上面的标签
            return ([{"text": "TOP", "box": [0.1, 0.05, 0.3, 0.10]}], _R(8000))
        # 分片：每片给一条，坐标是**片内**归一化
        return ([{"text": "TILE", "box": [0.1, 0.10, 0.3, 0.20]}], _R(200))

    monkeypatch.setattr(FG, "_vision_json_salvage", fake_salvage)
    # 分片要靠 `render.crop_png` 渲染子图；这里只验证"会不会分片 + 坐标换算"，不真渲染
    monkeypatch.setattr(FG.render, "crop_png", lambda *a, **k: b"tilepng")
    reg = {"x0": 0.2, "y0": 0.2, "x1": 0.8, "y1": 0.8}
    items, res, stats = FG._vlm_ocr_region(
        None, object(), "d/p", 1, 0, reg, b"png",
        prompt="p", prompt_version="v")
    assert stats["vlm_truncated"] is True
    assert stats["vlm_tiles"] >= 2
    assert {i["source"] for i in items} == {"TOP", "TILE"}
    tile = next(i for i in items if i["source"] == "TILE")
    # 片内 y=0.10..0.20 落在整区的 0.0..0.5 之间 → 整区坐标应 < 0.3
    assert 0.0 <= tile["box"][1] < 0.3, tile


# ---------------------------------------------------------------- ⑥ 缩写大小写
def test_fix_acronym_case_uses_glossary_casing():
    from zjnote.reading.figures import _fix_acronym_case

    texts = [{"source": "Learning (sSL)"}, {"source": "Accuracy (MNisT)"}]
    assert _fix_acronym_case(texts, {"SSL", "MNIST"}) == 2
    assert texts[0]["source"] == "Learning (SSL)"
    assert texts[1]["source"] == "Accuracy (MNIST)"
    assert texts[0]["source_raw"] == "Learning (sSL)"
    # 术语表里没有的词一律不动
    untouched = [{"source": "sloppy text"}]
    assert _fix_acronym_case(untouched, {"SSL"}) == 0
    assert untouched[0]["source"] == "sloppy text"


# ---------------------------------------------------------------- 真实页回归
def _page_blocks(doc: str, page: int):
    from zjnote.config import load_settings
    from zjnote.reading import layout as lay

    try:
        conn = sqlite3.connect("data/index.sqlite")
        row = conn.execute("SELECT 1 FROM page_layout WHERE doc_id=? AND page=?",
                           (doc, page)).fetchone()
        conn.close()
    except Exception:
        row = None
    if not row:
        import pytest
        pytest.skip("真实库不可用")
    return lay.page_blocks(load_settings(), doc, page, write=False)


@pytest.mark.real_library
def test_real_page_agentssl_intro_is_clean():
    """《AgentSSL》p1：Introduction 正文不许夹图内标签；图注必须独立成块。

    修复前实测：正文里出现 `…two costly Cost inputs…`、`…the in- Low ductive biases…`，
    且 `Figure 1: MLE Agent research is focused on reduc-` 与右栏正文交替出现。
    """
    pb = _page_blocks("ml.agent/2611.17323", 1)
    blocks = pb["blocks"]
    body_text = " ".join(str(b.get("text") or "") for b in blocks
                         if b.get("role") == "body")
    intro = next((b for b in blocks if "Modern machine learning depends on two costly"
                  in str(b.get("text") or "")), None)
    assert intro is not None, [b.get("text", "")[:40] for b in blocks]
    it = str(intro["text"])
    assert "Cost inputs" not in it, it[:200]
    assert "in- Low" not in it and "required Data" not in it, it[:200]
    # 摘要仍然完整独立（不许被切碎）
    abstract = next((b for b in blocks if "Applying machine learning systems to new domains"
                     in str(b.get("text") or "")), None)
    assert abstract is not None
    assert len(str(abstract["text"])) > 800, len(str(abstract["text"]))
    # 图注独立
    cap = next((b for b in blocks if str(b.get("text") or "").startswith("Figure 1:")), None)
    assert cap is not None and cap.get("role") == "caption", cap
    assert "ing engineering cost" in str(cap["text"]) or "reducing engineering cost" in str(cap["text"])
    assert "Modern machine learning" not in str(cap["text"])
    assert body_text  # 至少还有正文


@pytest.mark.real_library
def test_real_page_agentssl_page1_lines_split():
    """数据层：p1 的行里不许再有"左栏正文 + 右栏题注"粘在一起（x 跨栏缝且都是 10pt）。"""
    from zjnote.config import load_settings

    try:
        conn = sqlite3.connect("data/index.sqlite")
        row = conn.execute("SELECT lv, cols_json, lines_json FROM page_layout"
                           " WHERE doc_id=? AND page=1 ORDER BY lv DESC LIMIT 1",
                           ("ml.agent/2611.17323",)).fetchone()
        conn.close()
    except Exception:
        row = None
    if not row:
        import pytest
        pytest.skip("真实库不可用")
    cols = json.loads(row[1] or "{}")
    gx = cols.get("split_gutter")
    if not gx:
        import pytest
        pytest.skip("该页当前没有验明栏缝")
    band = cols.get("body_gutter_band") or [0.0, 1.0]
    lines = json.loads(row[2] or "[]")
    # 只看**验明栏缝的纵向区间内**的行：区间上方是通栏标题/摘要，本来就该跨过中线。
    # 脚注/URL 行本来就是通栏的（`∗ Equal contribution…`、`2 Selection Benchmark: https://…`），
    # 它们不参与"两栏是否被并成一行"的判定。
    def _is_footnote(t: str) -> bool:
        t = (t or "").strip()
        return "http" in t or t[:1] in ("∗", "*", "†", "‡")
    bad = [l for l in lines
           if band[0] - 0.06 <= (float(l["y0"]) + float(l["y1"])) / 2 <= band[1] + 0.06
           and not _is_footnote(l["t"])
           and float(l["x0"]) < gx - 0.03 and float(l["x1"]) > gx + 0.03
           and float(l["x1"]) - float(l["x0"]) > 0.5]
    assert not bad, [(l["t"][:50], l["x0"], l["x1"]) for l in bad]


# ---------------------------------------------------------------- 图内"字母汤"判定
def test_garbage_detector_is_narrow():
    """OCR 字母汤 vs 合法标签：判据是"模型原样退回 + 全 token 不在库内语料"（两条同时成立）。

    实测量级：全库 71 525 条图内文本里只命中 **13** 条，且这 13 条都没有译文
    （`target == source`）。这条测试钉住"窄"：合法标签一个都不许命中。
    """
    from zjnote.reading.figures import is_garbage_item

    def item(src, tgt=None):
        return {"source": src, "target": tgt if tgt is not None else src}

    # 命中：读坏的字母汤 + 模型原样退回（四条都是实测到的真实串）
    for s in ("(.butbboTunututu. <= butbotuoteauab:",
              "XMPL Queiscel0)",
              "IHSTITUT DEFHTSIQUDAMCA",
              "CIGUATHREADENGINE MIOCONTROLY"):
        assert is_garbage_item(item(s)) is True, s
    # 不许命中①：串本身是字母汤，但**有译文**（实测 26 条这类，删了就丢内容）
    assert is_garbage_item(item("matisolationtransistor&rowdecoderlatch",
                                "矩阵隔离晶体管与行译码锁存器")) is False
    assert is_garbage_item(item("Normalizedphase&intensityvariance (a.u.)",
                                "归一化相位与强度方差 (a.u.)")) is False
    # 不许命中②：正常标签 / 数据集名 / 模型名 / 指标 / 代码标识符 / 单 token
    for s in ("Test Accuracy (%)", "Falcon Mamba (TP)", "Semi-Supervised Learning (SSL)",
              "DTD (3-shot)", "# Programs", "windtunnel_evap2d", "Transformer",
              "Mamba (Gu & Dao, 2023)"):
        assert is_garbage_item(item(s)) is False, s


def test_garbage_not_rendered_but_kept():
    """标了 garbage 的条目**保留在侧车里**（不删数据），但不再铺热区。"""
    from zjnote.reading.figures import renderable

    t = {"source": "XMPL Queiscel0)", "target": "XMPL Queiscel0)",
         "box_page": [0.1, 0.1, 0.3, 0.15], "kind": "garbage", "garbage": True}
    assert renderable(t) is False
    t2 = dict(t, garbage=False, kind="prose")
    assert renderable(t2) is True
