"""v1.54.0 内容管线 · 题注清洗回归（DS p10：`Figure 3 | 𝑡𝑡 Illustration 1` / `caption_anchor:junk`）。

根因（v1.53.11 验收 LAY-07）：
  · PDF 图内标签（数学斜体+下标，如 `𝑡𝑡1`）与题注文字同基线，被 pdfplumber 并进同一行 →
    题注块文本被塞入 `𝑡𝑡` 占位 token、并被截成半句；
  · 题注块还挂 `fig.kind = caption_anchor:junk`，阅读器把 `锚定:junk` 直接暴露给用户。

这里测**通用机制**（不写死文档/页号/key）：
  1. `clean_caption_text`：去掉"同字符重复的数学斜体占位 token"（`𝑡𝑡`/`𝐡𝐡` 等），
     保留正常数学变量（`𝐻𝑘𝑣`/`𝑔𝑏𝑠` 等）与原文语义；
  2. `repair_caption_placeholders`：能用 fitz 干净行时恢复完整题注（语义完整优先），
     不能时退化为占位 token 清理；同时把可信题注的 `caption_anchor:junk` 归一为
     `caption_anchor:caption`（`锚定:junk` 不再对外）；
  3. 真实夹具 DS p10（acc-lib 只读）：题注完整、无 `𝑡𝑡` 占位、图卡仍覆盖图区。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest


ACC = Path(os.environ.get("ZJNOTE_V154_ACC_LIB", "/var/tmp/v15311-acc-lib"))
DS_DOC = "machine_learning/2412.19437"


def _blk(bid, role, text, x0, y0, x1, y1, **kw):
    b = {"block_id": bid, "role": role, "text": text, "raw": text,
         "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
         "line_ids": [], "sentences": [], "order": 0, "size": 10.9, "junk": False}
    b.update(kw)
    return b


# ---------------------------------------------------------------------------
# 1. 题注文本清洗
# ---------------------------------------------------------------------------

def test_clean_caption_removes_repeated_math_placeholder():
    from zjnote.reading import layout as lay
    got = lay.clean_caption_text("Figure 3 | 𝑡𝑡 Illustration 1")
    assert "𝑡𝑡" not in got
    assert got.startswith("Figure 3") and "Illustration" in got
    assert got == "Figure 3 | Illustration 1"


def test_clean_caption_keeps_legit_math_variables():
    from zjnote.reading import layout as lay
    for t in (
        "Figure 2 | Attention architecture 𝐻𝑘𝑣 of DeepSeek",
        "Table 3: Comparison under fixed FLOPs (16.5e18), 𝑔𝑏𝑠 and 𝑁𝑟 values",
        "Figure 4: Throughput as a function of batch size 𝐵 and tokens 𝑇",
    ):
        assert lay.clean_caption_text(t) == t


def test_clean_caption_removes_placeholder_with_subscript_and_idempotent():
    from zjnote.reading import layout as lay
    got = lay.clean_caption_text("Figure 5 | Method 𝐡𝐡 and 𝑡𝑡2 over 𝑁 samples")
    assert "𝐡𝐡" not in got and "𝑡𝑡2" not in got
    assert "𝑁" in got
    assert lay.clean_caption_text(got) == got


# ---------------------------------------------------------------------------
# 2. 题注修复（无 PDF 时的退化路径）+ junk 锚定归一
# ---------------------------------------------------------------------------

def test_repair_caption_fallback_cleans_text_and_junk_anchor():
    from zjnote.reading import layout as lay
    blocks = [
        _blk("b7", "caption", "Figure 3 | 𝑡𝑡 Illustration 1", 0.119, 0.345, 0.30, 0.365,
             fig={"idx": 0, "x0": 0.115, "y0": 0.083, "x1": 0.886, "y1": 0.341,
                  "kind": "caption_anchor:junk", "caption_text": "Figure 3 | 𝑡𝑡 Illustration 1",
                  "body_role": "junk"}),
        _blk("b8", "junk", "𝑡𝑡 2 𝑡𝑡 3 of 𝑡𝑡 4 our Multi-Token", 0.24, 0.345, 0.88, 0.366,
             junk=True, _hidden_inside_figure=True),
        _blk("b10", "body", "Node-Limited Routing. Like the device-limited routing used by DeepSeek-V2, "
                           "DeepSeek-V3 also uses a restricted routing mechanism.", 0.12, 0.41, 0.88, 0.50),
    ]
    n = lay.repair_caption_placeholders(blocks, settings=None, doc_id="", page=10)
    assert n >= 1
    cap = next(b for b in blocks if b["block_id"] == "b7")
    assert "𝑡𝑡" not in cap["text"]
    assert cap["text"].startswith("Figure 3") and "Illustration" in cap["text"]
    # 可信题注不得再对外暴露 `锚定:junk`
    assert cap["fig"]["kind"] != "caption_anchor:junk"
    assert cap["fig"]["kind"] == "caption_anchor:caption"
    assert "𝑡𝑡" not in str(cap["fig"].get("caption_text") or "")
    assert cap["fig"].get("caption_text") == cap["text"]
    # 非题注正文不受影响
    body = next(b for b in blocks if b["block_id"] == "b10")
    assert body["text"].startswith("Node-Limited Routing.")
    assert blocks[0] is cap


def test_repair_caption_does_not_touch_clean_caption():
    from zjnote.reading import layout as lay
    orig = "Figure 3 | Illustration of our Multi-Token Prediction (MTP) implementation."
    blocks = [
        _blk("c1", "caption", orig, 0.12, 0.35, 0.88, 0.38,
             fig={"idx": 0, "x0": 0.1, "y0": 0.08, "x1": 0.9, "y1": 0.34,
                  "kind": "caption_anchor:body", "caption_text": orig, "body_role": "body"}),
    ]
    n = lay.repair_caption_placeholders(blocks, settings=None, doc_id="", page=1)
    assert n == 0
    assert blocks[0]["text"] == orig
    assert blocks[0]["fig"]["kind"] == "caption_anchor:body"


def test_repair_caption_normalizes_all_trusted_junk_anchors():
    """所有"可信题注 + caption_anchor:junk"都归一（公开 143 块统计里的同类）。"""
    from zjnote.reading import layout as lay
    blocks = [
        _blk("c1", "caption", "Figure 28. Recovery against the in-domain share of prompts.", 0.1, 0.3, 0.9, 0.33,
             fig={"idx": 0, "kind": "caption_anchor:junk", "caption_text": "Figure 28. Recovery"})]
    lay.repair_caption_placeholders(blocks, settings=None, doc_id="", page=31)
    assert blocks[0]["fig"]["kind"] == "caption_anchor:caption"
    assert blocks[0]["text"].startswith("Figure 28.")


# ---------------------------------------------------------------------------
# 3. 真实夹具 DS p10（acc-lib 只读）
# ---------------------------------------------------------------------------

@pytest.mark.real_library
def test_real_ds_p10_caption_clean(monkeypatch):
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
    pb = lay.page_blocks(s, DS_DOC, 10, write=False)
    blocks = pb["blocks"]
    caps = [b for b in blocks if str(b.get("role") or "") == "caption"]
    assert caps, "DS p10 应有 Figure 3 题注块"
    cap = max(caps, key=lambda b: len(str(b.get("text") or "")))
    ct = str(cap.get("text") or "")
    assert ct.startswith("Figure 3"), ct
    assert "Illustration of our Multi-Token Prediction (MTP) implementation" in ct, ct
    assert "complete causal chain for the prediction of each token at each depth" in ct, ct
    assert "𝑡𝑡" not in ct
    assert not re.search(r"[\U0001D400-\U0001D7FF]{2,}", ct), ct
    # 题注不得吞掉正文
    assert "Node-Limited Routing" not in ct and "where ∂" not in ct
    # 锚定来源不对外暴露 junk
    for b in blocks:
        f = b.get("fig") or {}
        assert str(f.get("kind") or "") != "caption_anchor:junk", (b.get("block_id"), b.get("text"))
        if b is cap:
            assert str(f.get("kind") or "").startswith("caption_anchor:")
            assert not str(f.get("kind") or "").endswith(":junk")
            assert "𝑡𝑡" not in str(f.get("caption_text") or "")
    # 图卡仍覆盖图区（y .08–.34），题注独立在下方
    fig_cards = [b for b in blocks if isinstance(b.get("fig"), dict)]
    assert any(float(b["fig"]["y0"]) <= 0.10 and float(b["fig"]["y1"]) >= 0.33
               and float(b["fig"]["y1"]) <= 0.35 for b in fig_cards), \
        [(b.get("block_id"), b["fig"].get("y0"), b["fig"].get("y1")) for b in fig_cards]
    # 正文保留
    vis = "\n".join(str(b.get("text") or "") for b in blocks
                    if not b.get("junk") and not b.get("_hidden_inside_figure")
                    and str(b.get("role") or "") not in ("junk", "figure_text"))
    assert "Node-Limited Routing" in vis
    assert "No Token-Dropping" in vis
    assert "2.2. Multi-Token Prediction" in vis
