"""v1.54.0：综述句子级指标不再把 [[@key]] / 小数 / 缩写里的点当句号。"""
from __future__ import annotations

from zjnote.survey import compare as C


def test_split_sentences_keeps_citation_keys_intact():
    text = ("围绕这一问题，已有工作给出解释[[@2612.13394]]。"
            "另一条线把经验分层[[@2612.13219]][[@2612.13272]]！"
            "最终结论仍需验证[[@2609.12345]]？")
    sents = C._split_sentences(text)
    assert len(sents) == 3
    assert all("[[@" in s for s in sents)
    assert "2612.13394" in sents[0]


def test_split_sentences_does_not_split_decimals_or_abbrev():
    text = "准确率为 0.8889 与 3.14 左右。详见 et al. 的附录 Fig. 2 和 Eq. 3。"
    sents = C._split_sentences(text)
    assert len(sents) == 2
    assert "0.8889" in sents[0] and "3.14" in sents[0]
    assert "et al." in sents[1] and "Fig. 2" in sents[1] and "Eq. 3" in sents[1]


def test_metrics_unanchored_not_100pct_when_prose_has_citations():
    md = (
        "---\ntitle: t\n---\n\n"
        "# 测试综述\n\n"
        "## 一、引言\n\n"
        "已有工作指出问题[[@2612.13394]]。另一项工作给出系统视角[[@2612.13219]]。"
        "第三项工作补上评估缺口[[@2612.13272]]。\n\n"
        "## 二、子主题（按大纲）\n\n"
        "### 1. 组一\n\n"
        "本组三篇工作从不同角度处理同一问题[[@2612.13394]][[@2612.13219]]，"
        "并在代价与覆盖上给出对照[[@2612.13272]]。\n\n"
        "## 四、小结与研究展望\n\n"
        "当前格局仍未收敛[[@2612.13272]]。\n\n"
        "## 参考文献\n\n- [[@2612.13394]] A\n"
    )
    allowed = {"2612.13394", "2612.13219", "2612.13272"}
    m = C.metrics(md, allowed)
    assert m["citations"] == 7
    assert m["out_of_whitelist"] == 0
    assert m["prose_anchored_ratio"] > 0.5, m
    assert m["unanchored_ratio"] < 0.5, m
    # 与段落口径不再互相矛盾到"引用很多却未编 100%"
    assert m["score_v2"]["anchor_ratio"] > 0.5
