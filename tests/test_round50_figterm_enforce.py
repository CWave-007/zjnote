"""R50-B5：图内术语译名**强制回填**（R6 闭环的确定性兜底）。"""
from __future__ import annotations

from zjnote.reading.figures import _enforce_glossary_terms

TERMS = {"SSM": {"zh": "状态空间模型"}, "TP": {"zh": "张量并行"},
         "TPU": {"zh": "TPU"}, "PIC": {"zh": "光子集成电路"}}


def test_acronym_terms_are_replaced_when_model_kept_them():
    srcs = ["SSM Path", "% gain over TP without Quantization", "TPU Core", "PIC die"]
    tmap = {0: "SSM 路径", 1: "相比未量化TP的增益百分比", 2: "TPU 核心", 3: "光子集成电路芯片"}
    assert _enforce_glossary_terms(srcs, tmap, TERMS) == 2
    assert tmap[0] == "状态空间模型 路径"
    assert tmap[1] == "相比未量化张量并行的增益百分比"
    assert tmap[2] == "TPU 核心"            # 译名=缩写本身 → 不碰
    assert tmap[3] == "光子集成电路芯片"     # 已包含译名 → 不重复插入


def test_no_rewrite_for_identity_or_missing_source():
    srcs = ["中文标签 TP", "", "Other"]
    tmap = {0: "中文标签 TP", 1: "", 2: "无术语"}
    assert _enforce_glossary_terms(srcs, tmap, TERMS) == 0
    assert tmap[0] == "中文标签 TP"


def test_word_boundary_does_not_cut_longer_words():
    srcs = ["TCP/IP stack"]
    tmap = {0: "TCP/IP 协议栈"}
    assert _enforce_glossary_terms(srcs, tmap, {"TP": {"zh": "张量并行"}}) == 0
    assert tmap[0] == "TCP/IP 协议栈"
