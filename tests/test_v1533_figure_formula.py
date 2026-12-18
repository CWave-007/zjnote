"""v1.53.3：公式区域整块 + `[无法翻译]` 禁入 + 图内文字角色回归。"""
from __future__ import annotations
import json
from pathlib import Path

from zjnote.reading import layout as L
from zjnote.reading import translate as T


def _blk(role, text, x0=0.2, y0=0.2, x1=0.8, y1=0.22, **kw):
    b = {"role": role, "text": text, "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
         "junk": role == "junk", "sentences": [], "block_id": kw.pop("block_id", None)}
    b.update(kw)
    return b


def test_formula_group_joins_junk_equations_and_keeps_where():
    blocks = [
        _blk("heading", "5.2.2. Group Relative Policy Optimization", y0=0.10, y1=0.11),
        _blk("body", "Similar to DeepSeek-V2, we adopt Group Relative Policy Optimization and maximize:", y0=0.13, y1=0.15),
        _blk("junk", "J GRPO(θ) = E[q ∼ P(Q), {o_i}]", y0=0.22, y1=0.23),
        _blk("body", "1 ∑ π_θ(o_i|q)", y0=0.24, y1=0.26),
        _blk("junk", "(o|q), 1 − ε, 1 + ε", y0=0.25, y1=0.27),
        _blk("junk", "(27) where ε and β are hyper-parameters; π_ref is the reference model.", y0=0.30, y1=0.40),
        _blk("junk", "(28)", y0=0.38, y1=0.39),
    ]
    n = L.group_formula_fragments(blocks, lines=[])
    assert n >= 1
    fs = [b for b in blocks if b["role"] == "formula"]
    assert len(fs) == 1
    txt = fs[0]["text"]
    for key in ("GRPO", "(27)", "where", "(28)", "π_ref"):
        assert key in txt, (key, txt)
    # 正文长句不得被并进公式
    assert "Similar to DeepSeek-V2" not in txt
    assert any(b["role"] == "body" and "Similar to DeepSeek-V2" in b["text"] for b in blocks)


def test_formula_short_math_fragment_skipped_not_translated():
    blocks = [_blk("body", "c 𝑡 𝐾𝑉", y0=0.79, y1=0.80)]
    L.group_formula_fragments(blocks, lines=[])
    assert blocks[0].get("_formula_skip") is True
    assert blocks[0]["role"] == "body"


def test_body_with_inline_math_is_not_formula():
    blocks = [
        _blk("body", "For attention, DeepSeek-V3 adopts the MLA architecture. Let d denote the embedding dimension and n_h the heads; we describe it below.", y0=0.5, y1=0.6),
        _blk("junk", "d = 512", y0=0.7, y1=0.71),
    ]
    L.group_formula_fragments(blocks, lines=[])
    assert not any(b["role"] == "formula" and "For attention" in b["text"] for b in blocks)
    assert any(b["role"] == "body" and "For attention" in b["text"] for b in blocks)


def test_placeholder_never_sanitized_into_visible_target(tmp_path):
    # 旧侧车里的 `[无法翻译]` 在读取时统一回退原文，不把占位当译文
    from zjnote.config import load_settings
    doc = "ml.attention/1706.03762"
    d = tmp_path / "data" / "translations" / "ml.attention__1706.03762"
    d.mkdir(parents=True)
    (d / "p4.json").write_text(json.dumps({
        "doc_id": doc, "page": 4, "target": "zh", "complete": True,
        "blocks": [{"block_id": "b5", "role": "body", "source": "QKT", "target": "[无法翻译]"}],
    }, ensure_ascii=False), encoding="utf-8")
    s = load_settings(root=tmp_path, ignore_env=True)
    got = T.load_overrides(s, doc, 4)
    b = got["blocks"][0]
    assert b["target"] == ""
    assert b.get("skipped") is True
    assert "无法翻译" not in json.dumps(got, ensure_ascii=False)


def test_strip_skipped_targets_marks_skipped_and_untranslatable():
    payload = {"blocks": [
        {"block_id": "b1", "role": "formula", "source": "x = 1", "target": "x = 1", "skip_reason": "formula"},
        {"block_id": "b2", "role": "body", "source": "abc", "target": "[无法翻译]"},
        {"block_id": "b3", "role": "body", "source": "hello", "target": "你好"},
    ]}
    out = T._strip_skipped_targets(payload)
    assert out["blocks"][0]["target"] == "" and out["blocks"][0]["skipped"] is True
    assert out["blocks"][1]["target"] == "" and out["blocks"][1]["skipped"] is True
    assert out["blocks"][2]["target"] == "你好" and not out["blocks"][2].get("skipped")
