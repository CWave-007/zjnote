"""图内术语/缩写机制单测（v1.35.0 / 第 34 轮 · P2）。

用户 2026-11-15 的原始诉求：*"以《AgentSSL》page9 的 fig5 为例，图中 11 个英文，9 个术语型缩写，
一个没翻译出来，横轴坐标轴名称也没翻译出来……目的是在不增加太多开销的情况下攻克术语。"*

本文件钉住机制的**四个不变量**：
  1. 挖掘：正文里的 `Full Name (ACR)` 能被挖出来（零调用）；
  2. 词典：每条都必须有出处（url / doc / standard-gloss），否则不收；
  3. 注入：AgentSSL fig5 的 11 个标签要能命中 ≥9 个（这是验收门槛的一半）；
  4. 提示词：缩写策略与"轴标题必译"必须在模板里（且模板版本随内容变化）。
"""
from __future__ import annotations

import json
from pathlib import Path

AGENTSSL_LABELS = ["Source", "DTD", "RESISC45", "KITTI", "CLEVR", "KITTI",
                   "RESISC45", "Retino", "SUN397", "DTD", "Target"]


# ---------------------------------------------------------------------------
# 1. 挖掘
# ---------------------------------------------------------------------------

def test_mine_acronym_pairs():
    from zjnote.reading import abbrev

    text = ("We study Agentic Semi-Supervised Learning (AgentSSL), a variant of "
            "Semi-Supervised Learning (SSL) for Automating Machine Learning Engineering (MLE). "
            "The RETINO dataset (RETINO retinal fundus dataset) is used.")
    m = abbrev.mine(text)
    assert m["AgentSSL"] == "Agentic Semi-Supervised Learning"
    assert m["SSL"] == "Semi-Supervised Learning"
    assert m["MLE"] == "Automating Machine Learning Engineering"
    # 模型名/引用括号不该被当成术语
    assert "e.g." not in m and "Fig" not in m


def test_mine_prefers_longer_full_name():
    from zjnote.reading import abbrev

    m = abbrev.mine("Average Precision (AP) ... later ... mean Average Precision (AP)")
    assert m["AP"] == "mean Average Precision"


# ---------------------------------------------------------------------------
# 2. 词典出处
# ---------------------------------------------------------------------------

def test_dict_entries_all_sourced():
    """**零编造硬门**：词典里每一条都必须有出处。"""
    p = Path("zjnote/reading/glossary_dict.json")
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["entries"], "词典不能为空"
    for e in data["entries"]:
        assert e.get("abbr"), e
        kind = e.get("source_kind")
        assert kind in ("url", "doc", "doc-secondary", "standard-gloss"), e
        if kind != "standard-gloss":
            assert str(e.get("source") or "").startswith(("http", "doc:")), f"缺出处：{e}"
        assert e.get("zh"), f"缺中文：{e}"


# ---------------------------------------------------------------------------
# 3. 注入（AgentSSL p9 fig5 夹具）
# ---------------------------------------------------------------------------

def test_lookup_covers_agentssl_labels(settings):
    from zjnote.reading import abbrev

    terms = abbrev.lookup(settings, "ml.agent/2611.17323", AGENTSSL_LABELS)
    hit = {t["acr"] for t in terms}
    covered = sum(1 for lab in AGENTSSL_LABELS if lab in hit)
    assert covered >= 9, f"AgentSSL fig5 只命中 {covered}/11：{sorted(hit)}"
    # 6 个数据集缩写一个都不能漏
    assert {"DTD", "RESISC45", "KITTI", "CLEVR", "SUN397", "Retino"} <= hit


def test_glossary_block_shape(settings):
    from zjnote.reading import abbrev

    block = abbrev.glossary_block(abbrev.lookup(settings, "ml.agent/2611.17323",
                                                AGENTSSL_LABELS))
    assert "KITTI" in block and "自动驾驶" in block
    assert block.count("- ") >= 6
    assert abbrev.glossary_block([]) == ""


def test_lookup_ignores_absent_labels(settings):
    """只注入**在标签里出现**的条目（成本不随词典规模增长）。"""
    from zjnote.reading import abbrev

    got = abbrev.lookup(settings, "ml.agent/2611.17323", ["Source", "Target"])
    assert {t["acr"] for t in got} == {"Source", "Target"}


# ---------------------------------------------------------------------------
# 4. 提示词策略
# ---------------------------------------------------------------------------

def test_prompts_carry_acronym_policy():
    from zjnote.llm import prompts

    tr = prompts.get("FIGURE_TRANSLATE")
    assert "{abbrev}" in tr, "翻译模板缺缩写表占位符"
    assert "缩写表" in tr
    assert "严禁" in tr or "禁止" in tr          # 不许编造全称/译名
    assert "坐标轴标题" in tr
    ocr = prompts.get("FIGURE_OCR")
    assert "旋转" in ocr and "坐标轴标题" in ocr, "OCR 模板必须要求转录旋转的轴标题"


def test_prompt_version_tracks_content():
    """模板版本必须随内容变化（否则改了策略，缓存还会命中旧结果）。"""
    from zjnote.llm import prompts

    v1 = prompts.version_of("FIGURE_TRANSLATE")
    assert v1.startswith(prompts.PROMPT_VERSION)
    assert len(v1.split("+")[1]) == 8


# ---------------------------------------------------------------------------
# 5. 记账口径（M6：只统计，不改渲染）
# ---------------------------------------------------------------------------

def test_ext_kind_is_accounting_only():
    from zjnote.reading.figures import classify_text_kind, ext_kind

    assert ext_kind("KITTI") == "acronym"
    assert ext_kind("mAP") == "acronym"
    assert ext_kind("Number of Labeled Examples") == "axis_title"
    assert ext_kind("-20.8") == ""
    # **关键**：ext_kind 不改"该不该翻"的判定（symbol 还是 symbol）
    assert classify_text_kind("KITTI") == "symbol"
    assert classify_text_kind("Number of Labeled Examples") == "prose"


def test_manifest_reports_acronym_counts():
    """manifest 必须能报出"图里有几个缩写/几个轴标题"（旧口径全算 symbol → 数字上看不出来）。"""
    from zjnote.reading.figures import annotate_text_kinds

    texts = [{"source": "KITTI"}, {"source": "DTD"}, {"source": "Source"},
             {"source": "-20.8"}, {"source": "Number of Labeled Examples"}]
    counts = annotate_text_kinds(texts)
    assert counts.get("symbol", 0) >= 3
    ext = [t.get("ext_kind") for t in texts]
    assert ext.count("acronym") == 2
    assert ext.count("axis_title") == 1
