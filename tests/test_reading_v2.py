"""阅读器 v2 数据层与治理的单元测试（零外部依赖、零 LLM 调用）。

覆盖四类"可断言的正确性"，对应规划里的 G1/G2 与治理门：
  1. 句切分：缩写/公式/引用号/小数不被误切；
  2. 句级矩形：**每个译句矩形必须落在源块矩形内**（对齐的硬定义）；
  3. 栏结构：单栏/双栏判定与栏带自洽；
  4. j-space：未决项未清零时 `close` 必须失败（"不靠自觉"的落点）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from zjnote.reading import layout as L          # noqa: E402
from zjnote.reading import sentences as S      # noqa: E402


# ---------------------------------------------------------------- 1. 句切分
def test_sentence_split_protects_abbrev_and_numbers():
    text = ("We use Tensor Parallelism (TP) as in [23, 42]. Results on 3.5B and 7B models "
            "follow Table 2, e.g. Eq. (3) and Fig. 1. See et al. work for details.")
    sents = [text[a:b] for a, b in S.split_sentences(text)]
    joined = " ".join(sents)
    assert "[23, 42]" in joined
    assert "3.5B" in joined
    assert any("e.g. Eq. (3) and Fig. 1" in s for s in sents), sents
    assert not any(s.strip() in {".", "(3)", "1."} for s in sents)


def test_sentence_split_respects_math_dollars():
    text = "The cost is $O(n^2)$. Then we measure 1.5x speedup."
    sents = [text[a:b] for a, b in S.split_sentences(text)]
    assert sents[0].strip().endswith("$."), sents   # 公式后的句末点属于本句
    assert "1.5x" in sents[-1]


# ---------------------------------------------------------------- 2. 句级矩形
def _lines() -> list[dict]:
    # 两行，各 20 字；行 0 在 y 0.10–0.13，行 1 在 y 0.14–0.17
    t0, t1 = "A" * 20, "B" * 20
    return [
        {"n": 0, "t": t0, "cs": 0, "ce": 20, "x0": 0.10, "y0": 0.10, "x1": 0.90, "y1": 0.13, "c": 0},
        {"n": 1, "t": t1, "cs": 21, "ce": 41, "x0": 0.10, "y0": 0.14, "x1": 0.90, "y1": 0.17, "c": 0},
    ]


def test_block_sentences_rects_inside_block():
    lines = _lines()
    text = lines[0]["t"] + "\n" + lines[1]["t"]
    block = {"text": text, "line_from": 0, "line_to": 1, "_lines": lines, "_sep": "\n",
             "char_start": 0, "char_end": 41,
             "rect": {"x0": 0.10, "y0": 0.10, "x1": 0.90, "y1": 0.17}}
    sents = S.block_sentences(block)
    assert sents, "应至少切出一句"
    for s in sents:
        assert s["rects"], s
        for r in s["rects"]:
            assert block["rect"]["x0"] - 0.02 <= r["x0"] <= block["rect"]["x1"] + 0.02
            assert block["rect"]["y0"] - 0.02 <= r["y0"] <= block["rect"]["y1"] + 0.02
            assert r["x0"] < r["x1"] and r["y0"] < r["y1"]


def test_group_lines_breaks_on_column_switch():
    lines = [
        {"n": 0, "t": "left column line one.", "cs": 0, "ce": 22, "x0": 0.08, "y0": 0.10,
         "x1": 0.48, "y1": 0.12, "size": 10, "c": 0},
        {"n": 1, "t": "left column line two.", "cs": 23, "ce": 45, "x0": 0.08, "y0": 0.13,
         "x1": 0.48, "y1": 0.15, "size": 10, "c": 0},
        {"n": 2, "t": "right column starts here.", "cs": 46, "ce": 71, "x0": 0.52, "y0": 0.10,
         "x1": 0.92, "y1": 0.12, "size": 10, "c": 1},
    ]
    blocks = L.group_lines(lines)
    assert len(blocks) >= 2, [b["text"] for b in blocks]
    assert blocks[0]["col"] == 0 and blocks[-1]["col"] == 1
    # 左栏两块不应把右栏文字吞进来
    assert all("right column" not in b["text"] for b in blocks if b["col"] == 0)


# ---------------------------------------------------------------- 3. 栏结构
def test_infer_columns_detects_two_column_page():
    lines = []
    for i in range(20):
        y = 0.10 + i * 0.02
        lines.append({"n": i, "t": "x", "cs": 0, "ce": 1, "x0": 0.08, "y0": y, "x1": 0.47,
                      "y1": y + 0.015, "size": 10, "c": 0})
        lines.append({"n": 20 + i, "t": "y", "cs": 2, "ce": 3, "x0": 0.53, "y0": y,
                      "x1": 0.92, "y1": y + 0.015, "size": 10, "c": 1})
    cols = L.infer_columns(lines)
    assert cols["kind"] == "two"
    assert len(cols["bands"]) == 2
    assert 0.4 < cols["gutter"] < 0.6


def test_infer_columns_single_column_page():
    lines = [{"n": i, "t": "x", "cs": 0, "ce": 1, "x0": 0.10, "y0": 0.10 + i * 0.02,
              "x1": 0.90, "y1": 0.115 + i * 0.02, "size": 10, "c": -1} for i in range(15)]
    assert L.infer_columns(lines)["kind"] == "one"


# ---------------------------------------------------------------- 4. j-space 治理
def test_jspace_close_refuses_with_open_items(tmp_path):
    js = tmp_path / "jspace"
    (js / "rounds").mkdir(parents=True)
    (js / "WORKSPACE.md").write_text("# test\n", encoding="utf-8")
    (js / "gates.yml").write_text("gates: {}\n", encoding="utf-8")
    env = {**os.environ, "ZJNOTE_JSPACE_DIR": str(js)}
    jp = ROOT / "scripts" / "jspace.py"
    r_open = subprocess.run([sys.executable, str(jp), "open", "自测用未决项", "--id", "ZTEST"],
                            capture_output=True, text=True, cwd=str(ROOT), env=env)
    assert r_open.returncode == 0, r_open.stderr
    r_close = subprocess.run([sys.executable, str(jp), "close", "--note", "测试"],
                             capture_output=True, text=True, cwd=str(ROOT), env=env)
    assert r_close.returncode == 2, r_close.stdout
    assert "不允许关轮" in r_close.stdout
    r_verify = subprocess.run([sys.executable, str(jp), "verify", "ZTEST",
                               "--evidence", "单测清理"], capture_output=True, text=True,
                              cwd=str(ROOT), env=env)
    assert r_verify.returncode == 0, r_verify.stderr
    r_close2 = subprocess.run([sys.executable, str(jp), "close", "--note", "测试通过"],
                              capture_output=True, text=True, cwd=str(ROOT), env=env)
    assert r_close2.returncode == 0, r_close2.stdout + r_close2.stderr
