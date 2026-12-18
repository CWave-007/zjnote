"""v1.53.1 表格/公式机制回归：整表重建、表内 cell 隔离、公式负例、失败整表降级。"""
from __future__ import annotations
from zjnote.reading import tablepipe
from zjnote.reading import layout


def _b(role, text, rect, **kw):
    b = {"role": role, "text": text, "raw": kw.pop("raw", text), "junk": role == "junk",
         "rect": {"x0": rect[0], "y0": rect[1], "x1": rect[2], "y1": rect[3]},
         "sentences": [], "block_id": kw.pop("block_id", f"b{abs(hash(text)) % 10000}"), "order": 0}
    b.update(kw)
    return b


def _l(text, x0, y0, x1, y1):
    return {"t": text, "x0": x0, "y0": y0, "x1": x1, "y1": y1, "n": 0}


def _grid_lines(rows, xcols, y0=0.30, dy=0.02, h=0.012):
    out = []
    for ri, row in enumerate(rows):
        for ci, text in enumerate(row):
            if not text:
                continue
            if ci >= len(xcols):
                continue
            x0, x1 = xcols[ci]
            out.append(_l(text, x0, y0 + ri * dy, x1, y0 + ri * dy + h))
    return out


def _table_blocks():
    return [_b("caption", "Table 1: A synthetic benchmark table.", (0.18, 0.26, 0.82, 0.29))]


def test_rebuild_table_from_cells_and_isolate_cells():
    """题注在上：表内 cell 块（body/formula/junk）全部收进一张整表卡，正文保留。"""
    rows = [["Model", "Params", "Score"], ["Alpha", "7B", "61.2"], ["Beta", "13B", "68.4"],
            ["Gamma", "70B", "72.1"]]
    lines = [_l("Table 1: A synthetic benchmark table.", 0.18, 0.26, 0.82, 0.29)] + \
            _grid_lines(rows, [(0.20, 0.28), (0.42, 0.48), (0.62, 0.70)])
    blocks = _table_blocks() + [
        _b("body", "Model Params", (0.20, 0.30, 0.70, 0.33)),
        _b("formula", "7B", (0.42, 0.32, 0.48, 0.34)),
        _b("junk", "61.2", (0.62, 0.32, 0.70, 0.34)),
        _b("body", "Alpha 7B 61.2", (0.20, 0.32, 0.70, 0.34)),
        _b("junk", "68.4", (0.62, 0.34, 0.70, 0.36)),
        _b("body", "Beta 13B", (0.20, 0.34, 0.48, 0.36)),
        _b("body", "Gamma 70B 72.1", (0.20, 0.36, 0.70, 0.38)),
        _b("body", "This paragraph after the table must stay intact.", (0.18, 0.50, 0.82, 0.55)),
    ]
    out, info = tablepipe.rebuild_tables(blocks, lines)
    tabs = [b for b in out if b.get("role") == "table"]
    assert len(tabs) == 1 and info["rebuilt"] == 1
    t = tabs[0]
    assert isinstance(t["tbl"]["header"], list) and t["tbl"]["header"][0] == "Model"
    assert len(t["tbl"]["rows"]) == 4 and t["tbl"]["cols"] == 3
    assert any("Alpha" in " ".join(r) for r in t["tbl"]["rows"][1:])
    assert any("Gamma" in " ".join(r) for r in t["tbl"]["rows"])
    # 表内 cell 不二次成卡；正文保留
    assert not [b for b in out if b.get("role") == "formula"]
    assert not [b for b in out if b.get("role") == "junk"]
    assert any("paragraph after" in b.get("text", "") for b in out)


def test_table_caption_below_is_attached():
    """题注在表下方（常见于论文）也要整表归带；题注独立保留。"""
    rows = [["Method", "Score"], ["A", "51.0"], ["B", "63.5"]]
    lines = _grid_lines(rows, [(0.22, 0.32), (0.55, 0.65)], y0=0.18) + \
            [_l("Table 2: caption below.", 0.18, 0.30, 0.82, 0.33)]
    blocks = [_b("caption", "Table 2: caption below.", (0.18, 0.30, 0.82, 0.33)),
              _b("body", "A 51.0", (0.22, 0.20, 0.65, 0.22)),
              _b("body", "B 63.5", (0.22, 0.22, 0.65, 0.24))]
    out, info = tablepipe.rebuild_tables(blocks, lines)
    tabs = [b for b in out if b.get("role") == "table"]
    assert len(tabs) == 1 and info["rebuilt"] == 1
    assert tabs[0]["tbl"]["header"][0] == "Method"
    assert any(b.get("role") == "caption" for b in out)


def test_existing_table_cells_isolated_without_rebuild():
    """已有 good table 且无题注/行带时：只隔离表内 cell，不动结构。"""
    tbl = {"rows": [["H1", "H2"], ["1", "2"]], "cols": 2, "header": 1}
    table = _b("table", "H1 H2 1 2", (0.2, 0.2, 0.7, 0.4), tbl=tbl, block_id="t0")
    cells = [_b("formula", "1", (0.3, 0.3, 0.35, 0.32)),
             _b("junk", "2", (0.55, 0.3, 0.6, 0.32)),
             _b("body", "outside body", (0.2, 0.5, 0.7, 0.55))]
    out, info = tablepipe.rebuild_tables([table] + cells, [])
    assert [b for b in out if b.get("role") == "table"] == [table]
    assert not [b for b in out if b.get("role") == "formula"]
    assert not [b for b in out if b.get("role") == "junk"]
    assert any("outside body" in b.get("text", "") for b in out)


def test_rowspan_first_column_filled_and_prose_not_swallowed():
    """首列 rowspan（缺省格）向下补；表外正文不能被吞。"""
    rows = [["Model", "Size", "Score"], ["LLaMA", "7B", "51.0"], ["", "13B", "58.0"],
            ["", "70B", "66.0"]]
    lines = _grid_lines(rows, [(0.20, 0.30), (0.42, 0.46), (0.60, 0.68)]) + \
            [_l("Table 3: rowspan.", 0.18, 0.26, 0.82, 0.29),
             _l("This is a long prose sentence that must not be treated as a table row.", 0.18, 0.48, 0.82, 0.50)]
    blocks = [_b("caption", "Table 3: rowspan.", (0.18, 0.26, 0.82, 0.29)),
              _b("body", "long prose sentence that must not be treated as a table row", (0.18, 0.48, 0.82, 0.50))]
    out, info = tablepipe.rebuild_tables(blocks, lines)
    tabs = [b for b in out if b.get("role") == "table"]
    assert len(tabs) == 1
    rr = tabs[0]["tbl"]["rows"]
    assert rr[2][0] == "LLaMA" and rr[3][0] == "LLaMA"
    assert any("long prose" in b.get("text", "") for b in out)


def test_fallback_raw_table_when_structure_invalid():
    """行/列不足时：不假造残表，降级为一整张原样表卡（noTable）。"""
    lines = [_l("Table 4: one row only.", 0.18, 0.2, 0.82, 0.23),
             _l("A", 0.2, 0.3, 0.25, 0.31), _l("B", 0.5, 0.3, 0.55, 0.31)]
    blocks = [_b("caption", "Table 4: one row only.", (0.18, 0.2, 0.82, 0.23)),
              _b("body", "A", (0.2, 0.3, 0.25, 0.31)), _b("body", "B", (0.5, 0.3, 0.55, 0.31))]
    out, info = tablepipe.rebuild_tables(blocks, lines)
    # 只有一行 → 不成带（不产生假表）；cell 保留原样
    assert not [b for b in out if b.get("role") == "table"]


def test_formula_negative_names_metrics_numbers_not_formula():
    """模型名/指标/参数量/纯数值/表头不得标公式；真公式仍可标。"""
    blocks = [
        _b("body", "context before", (0.1, 0.1, 0.9, 0.12)),
        _b("junk", "GPT-3.5", (0.2, 0.2, 0.3, 0.32)),
        _b("junk", "1.8B", (0.4, 0.2, 0.5, 0.32)),
        _b("junk", "QWEN 7B 62.2 45.8", (0.2, 0.35, 0.6, 0.47)),
        _b("junk", "(EM)", (0.2, 0.5, 0.3, 0.62)),
        _b("junk", "C3 (EM)", (0.4, 0.5, 0.5, 0.62)),
        _b("junk", "y = W x + b^2", (0.2, 0.65, 0.5, 0.77)),
        _b("body", "context after", (0.1, 0.85, 0.9, 0.87)),
    ]
    n = layout.mark_formula_blocks(blocks)
    formulas = [b["text"] for b in blocks if b.get("role") == "formula"]
    assert formulas == ["y = W x + b^2"], formulas
    assert n == 1


def test_empty_column_removed_and_qwen_like_table_ok():
    """空列剔除（DS p13 实测多 1 全空列）：列数/表头对齐，不输出空列。"""
    rows = [["Model", "Params", "", "Score"], ["A", "7B", "", "61.0"], ["B", "13B", "", "68.5"]]
    lines = _grid_lines(rows, [(0.20, 0.28), (0.38, 0.44), (0.50, 0.54), (0.62, 0.70)]) + \
            [_l("Table 5: empty col.", 0.18, 0.26, 0.82, 0.29)]
    blocks = [_b("caption", "Table 5: empty col.", (0.18, 0.26, 0.82, 0.29))]
    out, info = tablepipe.rebuild_tables(blocks, lines)
    t = [b for b in out if b.get("role") == "table"]
    assert len(t) == 1 and t[0]["tbl"]["cols"] == 3, t[0]["tbl"]
    assert t[0]["tbl"]["header"] == ["Model", "Params", "Score"]


def test_response_table_degrades_to_single_raw_card():
    """问答/响应表（长回答）：整表 raw 降级 + 吸收回答/模型行，不再数字/正文墙。"""
    lines = [
        _l("Model", 0.19, 0.377, 0.23, 0.388), _l("Response", 0.35, 0.377, 0.41, 0.388),
        _l("Elo", 0.77, 0.377, 0.79, 0.388),
        _l("Qwen-7B-Chat (SFT)", 0.19, 0.39, 0.33, 0.40), _l("这是模型回答的第一行。", 0.35, 0.39, 0.74, 0.40),
        _l("1037", 0.76, 0.39, 0.79, 0.40),
        _l("The predecessor was the Imperial University, established in 1898.", 0.35, 0.415, 0.74, 0.426),
        _l("Qwen-14B-Chat (SFT)", 0.19, 0.483, 0.34, 0.493), _l("这是第二个模型的回答。", 0.35, 0.483, 0.74, 0.493),
        _l("1011", 0.76, 0.483, 0.79, 0.493),
        _l("6 https://example.com/footnote", 0.18, 0.88, 0.82, 0.89),
    ]
    tbl = {"rows": [["Model", "Response"], ["Qwen-7B-Chat (SFT)", "回答"]], "header": ["Model", "Response"], "cols": 2}
    blocks = [
        _b("body", "Intro prose before the table.", (0.18, 0.17, 0.82, 0.25)),
        _b("affiliation", "Question text?", (0.18, 0.28, 0.82, 0.35)),
        _b("table", "Model Response", (0.19, 0.377, 0.79, 0.40), tbl=tbl),
        _b("junk", "Elo", (0.77, 0.377, 0.79, 0.388)),
        _b("affiliation", "The predecessor was ...", (0.35, 0.415, 0.74, 0.426)),
        _b("body", "Qwen-14B-Chat (SFT) 这是第二个模型的回答。", (0.19, 0.483, 0.74, 0.493)),
        _b("contact", "6 https://example.com/footnote", (0.18, 0.88, 0.82, 0.89)),
    ]
    out, info = tablepipe.rebuild_tables(blocks, lines)
    tabs = [b for b in out if b.get("role") == "table"]
    assert len(tabs) == 1, tabs
    tb = tabs[0]
    assert tb["tbl"].get("noTable") and tb["tbl"].get("degrade") == "raw"
    assert "The predecessor" in tb["raw"] and "Qwen-14B-Chat" in tb["raw"]
    assert not [b for b in out if b.get("role") == "junk"]
    assert any("Question text" in b.get("text", "") for b in out)
    assert any("Intro prose" in b.get("text", "") for b in out)
    assert any("footnote" in b.get("text", "") for b in out)
