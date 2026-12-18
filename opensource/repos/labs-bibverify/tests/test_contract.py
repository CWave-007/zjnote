"""labs-bibverify 契约测试：元数据核验的**离线可测层**（纯函数）。

本仓是第四十七轮 D1 解耦后新增的第 9 个子仓：把"元数据可信度"从入库流水线里独立出来
（`bibverify` 以前要 `from zjnote.ingest.import_ import parse_arxiv_api`，与 import_ 互相依赖，
谁都拆不出去）。联网核验（Crossref/arXiv API）不在这里测——契约测试必须离线可复现。

黄金值来源：主仓 zjnote v1.44.28/v1.45.0 实测输出（逐字签入）。
"""
from __future__ import annotations

import importlib.util
import json

import pytest


def test_main_repo_not_importable():
    assert importlib.util.find_spec("zjnote") is None, "测试环境里存在主仓 zjnote，独立性验证无效"


def test_no_dependency_on_import_pipeline():
    """D1 的核心：本仓不得再 import `labs_ingest.import_`（那是它以前拆不出去的原因）。"""
    import ast
    import pathlib
    import labs_bibverify
    root = pathlib.Path(labs_bibverify.__file__).parent
    for f in root.rglob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            mods = []
            if isinstance(n, ast.ImportFrom) and n.module:
                mods = [n.module]
            elif isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            for m in mods:
                assert not m.startswith(("zjnote", "labs_ingest")), f"{f.name} 仍在 import {m}"


# ---------------------------------------------------------------------------
# arXiv 记录解析（纯函数）
# ---------------------------------------------------------------------------

ARXIV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <title>Efficient   Serving of Large
      Language Models</title>
    <summary>We present vLLM.</summary>
    <author><name>Wei Zhang</name></author><author><name>Ana Silva</name></author>
    <published>2024-05-17T00:00:00Z</published></entry></feed>"""


def test_parse_arxiv_api_golden():
    from labs_bibverify import arxivmeta as AM
    got = AM.parse_arxiv_api(ARXIV_XML)
    assert got == {"title": "Efficient Serving of Large Language Models",
                   "abstract": "We present vLLM.",
                   "authors": ["Wei Zhang", "Ana Silva"], "year": 2024}


def test_parse_arxiv_api_bad_input_returns_empty():
    from labs_bibverify import arxivmeta as AM
    assert AM.parse_arxiv_api("<not-xml") == {}
    assert AM.parse_arxiv_api("") == {}


def test_parse_arxiv_abs_html_golden():
    from labs_bibverify import arxivmeta as AM
    html = """<html><head>
      <meta name="citation_title" content="Paged Attention Revisited">
      <meta name="citation_author" content="Wei Zhang">
      <meta name="citation_date" content="2023/09/12"></head></html>"""
    got = AM.parse_arxiv_abs_html(html)
    assert got["title"] == "Paged Attention Revisited"
    assert got["authors"] == ["Wei Zhang"] and got["year"] == 2023


# ---------------------------------------------------------------------------
# 标题清洗
# ---------------------------------------------------------------------------

def test_titlefix_goldens():
    from labs_bibverify import titlefix as TF
    assert TF.looks_garbled("E S O L L M") is True
    assert TF.looks_garbled("Efficient Serving of Large Language Models") is False
    assert TF.sane_meta_title("Microsoft Word - paper_final.doc") == ""
    assert TF.sane_meta_title("Paged Attention for LLM Serving") == "Paged Attention for LLM Serving"


# ---------------------------------------------------------------------------
# 元数据核验的纯函数
# ---------------------------------------------------------------------------

def test_doi_syntax_and_extraction():
    from labs_bibverify import bibverify as BV
    assert BV.doi_syntax_ok("10.1145/1234567.7654321") is True
    assert BV.doi_syntax_ok("11.1145/x") is False
    assert BV.doi_from_text("see https://doi.org/10.1109/JLT.2025.1234567 for details") \
        == "10.1109/JLT.2025.1234567"
    assert BV.is_arxiv_doi("10.48550/arXiv.2401.00001") is True


def test_norm_title_and_similarity():
    from labs_bibverify import bibverify as BV
    a = "PagedAttention: Efficient Memory Management for LLM Serving"
    b = "Paged Attention - Efficient Memory Management for LLM Serving"
    # 实测：norm_title 只压空白/标点，不拆词（`pagedattention` 与 `paged attention` 仍是两个串）
    assert BV.norm_title(a) == "pagedattention efficient memory management for llm serving"
    assert BV.title_sim(a, b) == pytest.approx(0.9915, abs=1e-4)
    assert BV.title_sim(a, "Co-Packaged Optics for 1.6T Interconnects") < 0.5


def test_authors_match_strength():
    from labs_bibverify import bibverify as BV
    r = BV.authors_match(["Wei Zhang", "Ana Silva"], ["Wei Zhang", "A. Silva"])
    assert isinstance(r, dict) and r, r
    assert json.dumps(r, ensure_ascii=False)  # 可序列化（前端直接用）
    assert BV.person_key("Wei Zhang") == BV.person_key("Zhang, Wei")
