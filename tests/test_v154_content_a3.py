"""v1.54.0 内容管线 · A3 表格退化保守兜底（`ml.agent/2611.17320 p17` Table 8）。

根因：Table 8 题注被并进页眉 body 块（无 Table 题注锚点）＋页面被 split_gutter 切成左右两栏
→ tablepipe 只把右栏表头认成 `role=table`（rect 仅表头行、text/raw 仅表头），8 行数据被切成
heading（`20.7 0.616 37.6 × 2.8 …`）/body，左栏行名另成 body → 右栏数字串行 + 机器式中文。

机制（保守 post-pass，不改 tablepipe 主逻辑）：
  1. `split_caption_after_running_header`：单行页眉 + 紧跟 Table/Figure 题注的粘块 → junk 页眉 + caption；
  2. `tablepipe.consolidate_fragmented_table_bands`：仅当 table 的 text/raw <50% 表行且下方
     ≥2 个可见数字数据行块时，用 fitz 真值行重建**整表原样 raw 卡**（含 HumanEval/MBPP 分组行、
     左栏行名、×2.0 等），并隐藏表带碎行（可回源）。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest


ACC = Path(os.environ.get("ZJNOTE_V154_ACC_LIB", "/var/tmp/v15311-acc-lib"))
A3_DOC = "ml.agent/2611.17320"


def _ln(n, x0, y0, x1, y1, t):
    return {"n": n, "cs": 0, "ce": len(t), "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "t": t, "size": 10.0, "c": -1}


def _blk(bid, role, text, x0, y0, x1, y1, **kw):
    b = {"block_id": bid, "role": role, "text": text, "raw": text,
         "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
         "line_ids": [], "sentences": [], "order": 0, "size": 10.0, "junk": False}
    b.update(kw)
    return b


# ---------------------------------------------------------------------------
# 1. 页眉 + 题注 粘块拆分
# ---------------------------------------------------------------------------

def test_split_caption_after_running_header():
    from zjnote.reading import layout as lay
    lines = [
        _ln(0, 0.103, 0.065, 0.539, 0.075, "Learning When Diffusion Language Models Should Regenerate"),
        _ln(1, 0.102, 0.105, 0.897, 0.119, "Table 8: Code benchmarks with the GSM8K-trained verifier."),
        _ln(2, 0.103, 0.118, 0.900, 0.130, "differ only in their training decodes."),
    ]
    blocks = [
        _blk("b0", "body", "Learning When Diffusion Language Models Should Regenerate "
                           "Table 8: Code benchmarks with the GSM8K-trained verifier. "
                           "differ only in their training decodes.",
             0.102, 0.065, 0.900, 0.130, line_ids=[0, 1, 2]),
        _blk("b1", "body", "A normal body paragraph that must not be split.",
             0.10, 0.40, 0.90, 0.44, line_ids=[10]),
    ]
    n = lay.split_caption_after_running_header(blocks, lines)
    assert n == 1
    assert [b["block_id"] for b in blocks] == ["b0", "b0-cap", "b1"]
    head, cap, body = blocks
    assert head["role"] == "junk" and head["junk"] is True and head["_page_header"] is True
    assert head["text"] == "Learning When Diffusion Language Models Should Regenerate"
    assert cap["role"] == "caption" and cap["junk"] is False
    assert cap["text"].startswith("Table 8: Code benchmarks")
    assert "differ only in their training decodes." in cap["text"]
    assert cap["rect"]["y0"] >= 0.10
    assert body["role"] == "body" and body["text"].startswith("A normal body paragraph")


def test_split_caption_noop_for_plain_body():
    from zjnote.reading import layout as lay
    lines = [
        _ln(0, 0.10, 0.35, 0.90, 0.36, "This is an ordinary body sentence that starts the paragraph,"),
        _ln(1, 0.10, 0.37, 0.90, 0.38, "and continues on the next line without any caption."),
    ]
    blocks = [_blk("b0", "body", "This is an ordinary body sentence ...", 0.10, 0.35, 0.90, 0.38,
                   line_ids=[0, 1])]
    assert lay.split_caption_after_running_header(blocks, lines) == 0
    assert len(blocks) == 1 and blocks[0]["role"] == "body"


# ---------------------------------------------------------------------------
# 2. 碎表带整表原样兜底
# ---------------------------------------------------------------------------

def test_consolidate_fragmented_table_band():
    from zjnote.reading import tablepipe as TP
    # 表头单独成 table 块（tbl 有 6 行，text 只有表头）
    rows = [["Best-of-4", "Pair", "Guided", "Cost", "Best-of-4", "Pair"]]
    for i in range(5):
        rows.append([f"{20 + i}.0", f"0.{600 + i}", f"{30 + i}.0", "×2.0", f"{31 + i}.0", f"0.{700 + i}"])
    tb = _blk("t2", "table", "Best-of-4 Pair Guided Cost Best-of-4 Pair", 0.47, 0.19, 0.90, 0.20,
              tbl={"rows": rows, "header": rows[0], "cols": 6, "simple": False, "rebuilt": True},
              raw="Best-of-4 Pair Guided Cost Best-of-4 Pair")
    near = [
        _blk("b3", "body", "27.0 0.700 37.0 ×2.0 38.0 0.800", 0.47, 0.225, 0.90, 0.236),
        _blk("b4", "heading", "20.7 0.616 37.6 ×2.8 33.4 0.757", 0.47, 0.240, 0.90, 0.251),
    ]
    left = _blk("b1", "body", "Generator / verifier Guided Cost LLaDA-8B-Base GSM8K verifier MBPP verifier",
                0.10, 0.19, 0.44, 0.25)
    cap = _blk("cap", "caption", "Table 8: Code benchmarks with the GSM8K-trained verifier.",
               0.10, 0.105, 0.90, 0.157)
    blocks = [cap, left, tb] + near
    # fitz 真值行：含分组行 HumanEval/MBPP、左栏标签、逐格值
    extra = [
        _ln(0, 0.387, 0.167, 0.467, 0.178, "HumanEval"),
        _ln(1, 0.729, 0.167, 0.769, 0.178, "MBPP"),
        _ln(2, 0.103, 0.189, 0.246, 0.200, "Generator / verifier"),
        _ln(3, 0.282, 0.189, 0.332, 0.200, "Guided"),
        _ln(4, 0.370, 0.189, 0.400, 0.200, "Cost"),
        _ln(5, 0.435, 0.189, 0.496, 0.200, "Best-of-4"),
        _ln(6, 0.545, 0.189, 0.572, 0.200, "Pair"),
        _ln(7, 0.607, 0.189, 0.658, 0.200, "Guided"),
        _ln(8, 0.695, 0.189, 0.725, 0.200, "Cost"),
        _ln(9, 0.761, 0.189, 0.822, 0.200, "Best-of-4"),
        _ln(10, 0.870, 0.189, 0.897, 0.200, "Pair"),
        _ln(11, 0.103, 0.208, 0.436, 0.222, "LLaDA-8B-Base, untuned^{∗}(greedy 19.5 / 30.2)"),
        _ln(12, 0.119, 0.225, 0.224, 0.236, "GSM8K verifier"),
        _ln(13, 0.301, 0.225, 0.332, 0.236, "22.0"),
        _ln(14, 0.368, 0.225, 0.400, 0.236, "×2.0"),
        _ln(15, 0.465, 0.225, 0.496, 0.236, "27.4"),
        _ln(16, 0.532, 0.225, 0.572, 0.236, "0.778"),
        _ln(17, 0.627, 0.225, 0.658, 0.236, "30.2"),
        _ln(18, 0.693, 0.225, 0.725, 0.236, "×2.0"),
        _ln(19, 0.791, 0.225, 0.822, 0.236, "30.2"),
        _ln(20, 0.857, 0.225, 0.897, 0.236, "0.659"),
        _ln(21, 0.119, 0.240, 0.213, 0.251, "MBPP verifier"),
        _ln(22, 0.301, 0.240, 0.332, 0.251, "23.8"),
        _ln(23, 0.368, 0.240, 0.400, 0.251, "×2.7"),
        _ln(24, 0.465, 0.240, 0.496, 0.251, "20.7"),
        _ln(25, 0.532, 0.240, 0.572, 0.251, "0.616"),
        _ln(26, 0.627, 0.240, 0.658, 0.251, "37.6"),
        _ln(27, 0.693, 0.240, 0.725, 0.251, "×2.8"),
        _ln(28, 0.791, 0.240, 0.822, 0.251, "33.4"),
        _ln(29, 0.857, 0.240, 0.897, 0.251, "0.757"),
    ]
    lines = [_ln(100 + i, l["x0"], l["y0"], l["x1"], l["y1"], l["t"]) for i, l in enumerate(extra)]
    n = TP.consolidate_fragmented_table_bands(blocks, lines, extra_lines=extra)
    assert n == 1
    assert tb["_table_band_consolidated"] is True
    assert tb["rect"]["y0"] <= 0.17 and tb["rect"]["y1"] >= 0.255
    assert tb["rect"]["x0"] <= 0.10 and tb["rect"]["x1"] >= 0.89
    assert tb["tbl"]["noTable"] is True and tb["tbl"]["degrade"] == "raw"
    raw = tb["raw"]
    assert raw.splitlines()[0] == "HumanEval | MBPP"
    assert "Generator / verifier | Guided | Cost | Best-of-4 | Pair" in raw
    assert "GSM8K verifier | 22.0 | ×2.0 | 27.4 | 0.778 | 30.2 | ×2.0 | 30.2 | 0.659" in raw
    assert "MBPP verifier | 23.8 | ×2.7 | 20.7 | 0.616 | 37.6 | ×2.8 | 33.4 | 0.757" in raw
    # 表带内碎行/左栏标签被隐藏（可回源），题注不动
    for bid in ("b1", "b3", "b4"):
        b = next(x for x in blocks if x["block_id"] == bid)
        assert b.get("_hidden_inside_figure") is True and b.get("_table_absorbed") is True, bid
        assert (b.get("text") or "").strip()
    assert cap.get("role") == "caption" and not cap.get("_hidden_inside_figure")
    assert tb.get("role") == "table" and not tb.get("_hidden_inside_figure")


def test_consolidate_noop_when_table_already_complete():
    from zjnote.reading import tablepipe as TP
    rows = [["A", "B"], ["1", "2"], ["3", "4"], ["5", "6"], ["7", "8"]]
    full = "\n".join(" ".join(r) for r in rows)
    tb = _blk("t2", "table", full, 0.10, 0.20, 0.90, 0.40,
              tbl={"rows": rows, "header": rows[0], "cols": 2}, raw=full)
    blocks = [tb, _blk("b3", "body", "1 2 3 4", 0.47, 0.23, 0.90, 0.25)]
    assert TP.consolidate_fragmented_table_bands(blocks, []) == 0
    assert "noTable" not in (tb.get("tbl") or {})


def test_consolidate_noop_without_numeric_row_fragments():
    from zjnote.reading import tablepipe as TP
    rows = [["A", "B"], ["1", "2"], ["3", "4"], ["5", "6"], ["7", "8"]]
    tb = _blk("t2", "table", "A B", 0.10, 0.20, 0.90, 0.22,
              tbl={"rows": rows, "header": rows[0], "cols": 2}, raw="A B")
    blocks = [tb, _blk("b1", "body", "A normal paragraph right below the table with words.", 0.10, 0.25, 0.90, 0.30)]
    assert TP.consolidate_fragmented_table_bands(blocks, []) == 0


# ---------------------------------------------------------------------------
# 3. 真实夹具（acc-lib 只读）
# ---------------------------------------------------------------------------

def _num_data_row(t: str) -> bool:
    ws = str(t or "").split()
    if len(ws) < 4:
        return False
    num = sum(1 for w in ws if re.fullmatch(r"[+\-−]?\(?\d+(?:[.,]\d+)?%?\)?|×\d+(?:\.\d+)?|× \d+\.\s*\d", w.strip(".,;:()[]")))
    return num >= 4 and num / len(ws) >= 0.45


@pytest.mark.real_library
def test_real_a3_table8_consolidated(monkeypatch):
    if not (ACC / "data" / "index.sqlite").is_file():
        pytest.skip("acc-lib 夹具库不存在")
    monkeypatch.setenv("ZJNOTE_HOME", str(ACC))
    # `.env` 的 ZJNOTE_DATA_DIR 优先级高于库根：前面 real_library 测试跑过 load_settings()
    # 后它可能留在 os.environ 里（指向 dev 库），必须清掉才能真正读 acc-lib 夹具。
    monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
    monkeypatch.setenv("ZJNOTE_BLOCKS_CACHE", "0")
    from zjnote.config import load_settings
    from zjnote.reading import layout as lay
    s = load_settings()
    blocks = lay.page_blocks(s, A3_DOC, 17, write=False)["blocks"]
    visible = [b for b in blocks if not b.get("junk") and not b.get("_hidden_inside_figure")
               and str(b.get("role") or "") not in ("junk", "figure_text")]

    # ① 整表原样 raw 卡：table 角色 + noTable/raw + 表带完整（分组行/表头/8 行数据）
    tables = [b for b in visible if str(b.get("role") or "") == "table"]
    assert len(tables) == 1, [(b.get("block_id"), b.get("role")) for b in visible]
    tb = tables[0]
    assert tb["tbl"].get("noTable") is True and tb["tbl"].get("degrade") == "raw"
    raw = str(tb.get("raw") or "")
    assert "HumanEval | MBPP" in raw
    assert "Generator / verifier | Guided | Cost | Best-of-4 | Pair" in raw
    assert "LLaDA-8B-Base, untuned" in raw
    assert "GSM8K verifier | 22.0 | ×2.0 | 27.4 | 0.778 | 30.2 | ×2.0 | 30.2 | 0.659" in raw
    assert "MBPP verifier | 53.0 | ×2.0 | 57.3 | 0.942 | 55.2 | ×2.9 | 55.0 | 0.943" in raw
    assert raw.count("GSM8K verifier |") == 4 and raw.count("MBPP verifier |") == 4
    r = tb.get("rect") or {}
    assert r["y0"] <= 0.165 and r["y1"] >= 0.385 and r["x0"] <= 0.10 and r["x1"] >= 0.89

    # ② 题注独立且干净；页眉不再粘题注
    caps = [b for b in visible if str(b.get("role") or "") == "caption"]
    assert any(str(b.get("text") or "").startswith("Table 8: Code benchmarks") for b in caps), \
        [b.get("text") for b in caps]
    cap = next(b for b in caps if str(b.get("text") or "").startswith("Table 8"))
    assert "The two verifiers of a generator differ" in cap["text"]
    assert "Learning When Diffusion" not in cap["text"]
    assert not any("Learning When Diffusion" in str(b.get("text") or "") for b in visible)

    # ③ 数据行不再以 heading/body 卡单独出现（不译/不串行）
    for b in visible:
        if b is tb or str(b.get("role") or "") in ("table", "caption"):
            continue
        t = str(b.get("text") or "")
        if str(b.get("role") or "") == "heading":
            assert not (re.match(r"^[\d.×\s]+$", t.strip()) or
                        re.match(r"^\d+(?:\.\d+)?\s+\d", t.strip())), (b.get("block_id"), t)
        assert not _num_data_row(t), (b.get("block_id"), b.get("role"), t[:80])

    # ④ 正文保留
    vis_text = "\n".join(str(b.get("text") or "") for b in visible)
    assert "Code verifiers. Each generator’s code verifier repeats the recipe" in vis_text
    assert "We evaluate the probability of final-answer success" in vis_text
    assert "E. Calibration and Paired Intervention Analysis" in vis_text
