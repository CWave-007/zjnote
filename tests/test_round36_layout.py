"""阅读器版式适配单测（v1.37.0 / 第三十六轮 · R1–R4）。

每个用例都对应一个**实测过的病灶**（不是编的例子）：
  · R1/R2 局部双栏：AgentSSL p1 被判单栏 → 左右栏并成一句（`b6` 跨 x[0.174,0.800]）；
  · R2' 行级栏缝切分：`y=0.638` 那一行同时含左栏 "— Werner Heisenberg" 与右栏正文；
  · R3a Abstract 独立：作者行把 "Abstract" 吞进 affiliation 块；
  · R3b reference 位置：Parrot p1 的 Introduction 首段被判 reference（不译）；
  · R3c 姓名行不得判 table：`Ziang Liu 1 Kristin Branson 2 Jennifer J. Sun 1`；
  · R5 合并时静默丢行：`_join_flow_run` 判定"非通栏"时只返回首片段 → 标题后半句消失。
"""
from __future__ import annotations

import json
import sqlite3

import pytest


def _lines(rows):
    """构造归一化行（x/y 已是 0~1）。"""
    out = []
    for i, (x0, y0, x1, y1, t, size) in enumerate(rows):
        out.append({"n": i, "cs": 0, "ce": len(t), "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "t": t, "size": size, "c": -1})
    return out


# ---------------------------------------------------------------- R1：正文区栏缝证据
def test_body_window_gutter_finds_two_column_band():
    """通栏标题 + 双栏正文 → 必须在正文窗里验出栏缝（返回像素 x）。

    这测的是**真正生效**的那条路径：`zjnote/rag/index.py::_body_window_gutter`。
    早先我写过一个 `layout.infer_columns_local` 的 band 级实现，但它阈值过严、
    在真实页上从未触发，属于死代码，已删除（避免"看起来有机制、其实没生效"）。
    """
    from zjnote.rag.index import _body_window_gutter

    W, H = 1000.0, 1000.0
    words = []
    # 页首通栏标题（词横跨整幅）
    for k, x in enumerate(range(150, 850, 60)):
        words.append({"x0": x, "x1": x + 50, "top": 80, "bottom": 95, "text": f"t{k}"})
    # 正文双栏：左栏 12 行、右栏 12 行
    for i in range(12):
        y = 300 + i * 20
        words.append({"x0": 150, "x1": 450, "top": y, "bottom": y + 12, "text": f"left{i}"})
        words.append({"x0": 560, "x1": 850, "top": y, "bottom": y + 12, "text": f"right{i}"})
    gx = _body_window_gutter(words, W, H)
    assert gx is not None
    assert 420 <= gx <= 560, gx


def test_split_row_at_gutter_cuts_merged_columns():
    """被并成一行（左栏 + 右栏）时必须切开；真通栏行不许切。"""
    from zjnote.rag.index import _split_row_at_gutter

    W = 1000.0
    # 左右各 ≥2 个词（`min_side=2` 是**故意的**守卫：避免把行尾一个孤立数字切出去）
    merged = [{"x0": 170, "x1": 300, "top": 600, "bottom": 614, "text": "left one"},
              {"x0": 305, "x1": 431, "top": 600, "bottom": 614, "text": "left two"},
              {"x0": 663, "x1": 700, "top": 600, "bottom": 614, "text": "right one"},
              {"x0": 705, "x1": 724, "top": 600, "bottom": 614, "text": "right two"}]
    cut = _split_row_at_gutter(sorted(merged, key=lambda w: w["x0"]), 500.0, W)
    assert cut and len(cut) == 2, cut
    assert [w["text"] for w in cut[0]] == ["left one", "left two"]
    assert [w["text"] for w in cut[1]] == ["right one", "right two"]
    # 通栏行：只有一个词跨缝，且左右各不足 2 词 → 不切
    wide = [{"x0": 160, "x1": 840, "top": 600, "bottom": 614, "text": "full width sentence"}]
    assert _split_row_at_gutter(wide, 500.0, W) is None


# ---------------------------------------------------------------- R2：跨栏拆分
def test_split_cross_gutter_blocks_separates_columns():
    """跨栏块必须被拆成左右两块（AgentSSL b6 那种"左栏引文 + 右栏标签"）。"""
    from zjnote.reading.layout import split_cross_gutter_blocks, _rebuild_block_from_lines

    rows = _lines([
        (0.18, 0.60, 0.48, 0.62, "left column quote text here", 10.0),
        (0.18, 0.62, 0.48, 0.64, "left column second line", 10.0),
        (0.52, 0.60, 0.80, 0.62, "right column label text", 10.0),
        (0.52, 0.62, 0.80, 0.64, "right column second label", 10.0),
    ])
    blk = {"block_id": "b6", "role": "body", "col": -1, "order": 6,
           "rect": {"x0": 0.18, "y0": 0.60, "x1": 0.80, "y1": 0.64},
           "_lines": rows, "text": " ".join(r["t"] for r in rows)}
    cols = {"kind": "mixed", "gutter": 0.5,
            "bands": [{"i": 0, "x0": 0.0, "x1": 1.0, "y0": 0.0, "y1": 0.55, "kind": "one"},
                      {"i": 1, "x0": 0.0, "x1": 1.0, "y0": 0.55, "y1": 1.0, "kind": "two"}]}
    out = split_cross_gutter_blocks([blk], cols)
    assert len(out) == 2, [b.get("text") for b in out]
    assert "left column" in out[0]["text"] and "right column" not in out[0]["text"]
    assert "right column" in out[1]["text"] and "left column" not in out[1]["text"]
    # 拆出来的块不许继承图卡/表卡字段
    assert all("fig" not in b and "unit" not in b for b in out)


def test_split_keeps_true_full_width_paragraph():
    """真正跨栏的通栏段落**不许**被拆（守卫②）。"""
    from zjnote.reading.layout import split_cross_gutter_blocks

    rows = _lines([
        (0.16, 0.60, 0.84, 0.62, "this single line really spans the whole page width", 10.0),
        (0.16, 0.62, 0.84, 0.64, "and so does this second line of the same paragraph", 10.0),
    ])
    blk = {"block_id": "b1", "role": "body", "col": -1, "order": 1,
           "rect": {"x0": 0.16, "y0": 0.60, "x1": 0.84, "y1": 0.64},
           "_lines": rows, "text": "x"}
    cols = {"kind": "mixed", "gutter": 0.5,
            "bands": [{"i": 1, "x0": 0.0, "x1": 1.0, "y0": 0.55, "y1": 1.0, "kind": "two"}]}
    assert len(split_cross_gutter_blocks([blk], cols)) == 1


# ---------------------------------------------------------------- R3：角色规则
def test_fix_roles_abstract_heading_and_reference():
    from zjnote.reading.layout import fix_roles_v137

    blocks = [
        {"block_id": "b1", "role": "affiliation", "text": "Ethan Lin 1 ∗\nAkanksha Sarkar 1 ∗\nAbstract\n1 Cornell University",
         "rect": {"x0": 0.2, "y0": 0.22, "x1": 0.8, "y1": 0.25}},
        {"block_id": "b2", "role": "body", "text": "The rapid development of Large Language Models, such as GPT-4 (Radford et al., 2018; Brown et al., 2020) is fast.",
         "rect": {"x0": 0.09, "y0": 0.75, "x1": 0.47, "y1": 0.78}},
        {"block_id": "b3", "role": "table", "text": "Ziang Liu 1 Kristin Branson 2 Jennifer J. Sun 1",
         "rect": {"x0": 0.45, "y0": 0.22, "x1": 0.80, "y1": 0.24}},
    ]
    out = fix_roles_v137(blocks)
    texts = {b.get("text"): b.get("role") for b in out}
    assert texts.get("Abstract") == "heading", texts
    assert any(b["role"] == "affiliation" and b["text"].startswith("Ethan Lin") for b in out)
    # Introduction 段落（无 References 标题、且非书目形态）→ body
    assert texts[blocks[1]["text"]] == "body"
    # 无逗号姓名行 → affiliation，不再是 table
    assert texts["Ziang Liu 1 Kristin Branson 2 Jennifer J. Sun 1"] == "affiliation"


# ---------------------------------------------------------------- R5：不许丢行
def test_join_flow_run_does_not_drop_fragments():
    """`_join_flow_run` 判定"非通栏"时必须原样保留**全部**片段（否则标题半句消失）。"""
    from zjnote.reading.layout import merge_gutter_flow_lines

    rows = _lines([(0.272, 0.125, 0.478, 0.145, "Parrot: Multilingual", 14.3),
                   (0.484, 0.125, 0.742, 0.145, "Visual Instruction Tuning", 14.3)])
    out = merge_gutter_flow_lines(rows, 0.48)
    joined = " ".join(l["t"] for l in out)
    assert "Visual Instruction Tuning" in joined, joined
    assert "Parrot: Multilingual" in joined


# ---------------------------------------------------------------- 真实页回归
def test_prose_is_not_a_table():
    """R3e：没有结构证据的"表"块，正文句子必须降回 body（视觉裁决 2026-11-17 确认）。

    这两段是视觉专员逐页判定过的真缺陷：青色"表格"框罩住的其实是正文。
    """
    from zjnote.reading.layout import _prose_not_table

    assert _prose_not_table(
        "Memory disaggregation has been pursued through a variety of technologies, "
        "including RDMA, CXL, and proprietary technologies.")
    assert _prose_not_table(
        "• We design a capability-driven adapter and policy architecture that enables "
        "portable instrumentation across closed compiler stacks and is demonstrated "
        "through TPU, Cerebras, and SambaNova.")
    # 真表格文本一律不许被当成散文（否则表格会被翻译成假句子）
    for t in ("Method Accuracy Time (s) Memory (GB)",
              "BQPhy (QIEO) 1.92 × 10−2 238 1",
              "Eashan Gupta Yongzhou Chen Apoorve UIUC Meta",
              "OTU C-Band OTU Brillouin scattering C-Band L-Band"):
        assert not _prose_not_table(t), t


@pytest.mark.real_library
def test_real_page_no_structless_table_block():
    """真实页：`2610.22716 p2` / `2610.14280 p2` 的"表"块都是散文 → 修完不该再有。"""
    lines = _page_lines("net.disaggregation/2610.22716", 2)
    if not lines:
        import pytest
        pytest.skip("真实库不可用")
    from zjnote.reading import layout as lay
    from zjnote.config import load_settings

    s = load_settings()
    for doc, page in (("net.disaggregation/2610.22716", 2),
                      ("hpc.heterogeneous/2610.14280", 2)):
        blocks = lay.page_blocks(s, doc, page, write=False)["blocks"]
        bad = [b for b in blocks if b.get("role") == "table" and not b.get("tbl")
               and lay._prose_not_table(b.get("text") or "")]
        assert not bad, [(doc, b["block_id"], b["text"][:50]) for b in bad]


def _page_lines(doc: str, page: int):
    try:
        conn = sqlite3.connect("data/index.sqlite")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT lines_json FROM page_layout WHERE doc_id=? AND page=?"
                           " ORDER BY lv DESC LIMIT 1", (doc, page)).fetchone()
        conn.close()
        return json.loads(row["lines_json"]) if row and row["lines_json"] else []
    except Exception:
        return []


@pytest.mark.real_library
def test_real_page_agentssl_p1_title_and_no_cross_gutter():
    """真实页（AgentSSL p1）：标题完整、Abstract 独立、正文块不再横跨 gutter。"""
    lines = _page_lines("ml.agent/2611.17323", 1)
    if not lines:
        import pytest
        pytest.skip("真实库不可用")
    from zjnote.reading import layout as lay
    from zjnote.config import load_settings
    pb = lay.page_blocks(load_settings(), "ml.agent/2611.17323", 1, write=False)
    blocks = pb["blocks"]
    title = next((b for b in blocks if b.get("role") == "title"), None)
    assert title and "Unlabeled Data" in title["text"], title
    assert any(b.get("role") == "heading" and b["text"].strip() == "Abstract" for b in blocks)
    med = float((pb.get("columns") or {}).get("gutter") or 0.5)
    bad = [b for b in blocks
           if b.get("role") in ("body", "reference") and (b.get("rect") or {})
           and float(b["rect"]["x0"]) < med - 0.02 and float(b["rect"]["x1"]) > med + 0.02
           and (float(b["rect"]["x1"]) - float(b["rect"]["x0"])) > 0.55]
    assert not bad, [(b["block_id"], b["text"][:40]) for b in bad]


# ---------------------------------------------------------------- R3b-2：书目形态
def test_prose_mentioning_publisher_is_not_reference():
    """正文段落只要"提到 IEEE/Conference/Journal"就被判成参考文献（不翻译）——必须修掉。

    实测（200 页抽样，页内无 References 标题的那批）：18 个正文段落中招，例如
    `… (DPO) (Rafailov et al., 2023) as post-`。
    """
    from zjnote.reading.layout import fix_roles_v137

    def role_of(text):
        out = fix_roles_v137([{"block_id": "b0", "role": "reference", "text": text,
                               "rect": {"x0": 0.1, "y0": 0.4, "x1": 0.9, "y1": 0.5}}])
        return out[0]["role"]

    # ① 提到 IEEE / Conference 的正文 → body
    assert role_of("We evaluate on the IEEE 802.3 standard and compare against "
                   "Conference baselines in this paper.") == "body"
    # ② 带引用的正文 → body
    assert role_of("We use direct preference optimization (DPO) (Rafailov et al., 2023) "
                   "as post-training and extend the evaluation.") == "body"
    # ③ 真条目（有正式出版形态）→ reference 必须保持
    assert role_of("Weiyang Wang, Moein Khazraee. 2023. TopoOpt: Co-optimizing network "
                   "topology and parallelization. In Proceedings of NSDI, pp. 123-140."
                   ) == "reference"
    assert role_of("Brett George. 2026. Direct-connect AI cluster. Optics Express, "
                   "vol. 34, no. 3, doi: 10.1364/OE.123456.") == "reference"
    assert role_of("OpenAI. 2023. GPT-4 Technical Report. arXiv:2303.08774.") == "reference"
    # ④ 带编号、以句号收尾的真条目也必须保住（实测这条差点被"无句末标点"判据误杀）
    assert role_of("[12] Smith J. 2019. A study of things.") == "reference"
    # ⑤ 被行尾切断的正文碎片 / 短正文句 → body
    for frag in ("timization (DPO) (Rafailov et al., 2023) as post-",
                 "MATH and AIME) (Cobbe et al., 2021a; Light- man et al., 2023), instruction",
                 "languages (Multi-IF) (He et al., 2024), and real- world planning tasks",
                 "Transformers are powerful models for many tasks in this domain."):
        assert role_of(frag) == "body", frag
