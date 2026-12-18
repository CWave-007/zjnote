"""第四十五轮 · P0 书目红线的单元测试（离线，不联网）。

覆盖三件事：

1. **刊头剔除**：`SCIENCE CHINA Information Sciences` / `Nature Communications` 这类刊头
   永远不能当题名（事故：AND-type 那篇题名被录成刊名，连带 doc_id / DOI 全错）。
2. **作者带**：多行作者区必须整条取（事故：FeFET 17 位只录了第二排 5 位）。
3. **核验判定**：`decide()` 的四条分支（容器记录 / 题名不符 / 作者缺失 / 通过），
   以及 `apply_decision()` 对"占位符 DOI"的清除。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from zjnote.ingest import bibverify as B          # noqa: E402
from zjnote.ingest import titlefix as T           # noqa: E402

PDF_AND = ROOT / "papers/unclassified/science-china-information-sciences-e5acae/paper.pdf"
PDF_FEFET = ROOT / ("papers/unclassified/low-power-edge-detection-based-on-"
                    "ferroelectric-field-effect-ca3f0a/paper.pdf")


# ---------------------------------------------------------------------------
# 1. 刊头
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "SCIENCE CHINA Information Sciences",
    "Information Sciences",
    "Nature Communications",
    "IEEE Transactions on Electron Devices",
    "Proceedings of the IEEE",
    "arXiv preprint arXiv:2401.00001",
])
def test_is_masthead_positive(text):
    assert T.is_masthead(text) is True


@pytest.mark.parametrize("text", [
    "An AND-type 1T-FeFET array with robust write and read operations",
    "Low-power edge detection based on ferroelectric field-effect transistor",
    "Intelligent Computing: The Latest Advances, Challenges, and Future",
])
def test_is_masthead_negative(text):
    assert T.is_masthead(text) is False


# ---------------------------------------------------------------------------
# 2. 题名与作者（真实 PDF；缺失则跳过，保持其它环境可跑）
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not PDF_AND.is_file(), reason="样本 PDF 不在库内")
def test_extract_title_skips_masthead():
    got = T.extract_title(PDF_AND)
    assert got.lower().startswith("an and-type 1t-fefet array"), got
    assert "science china" not in got.lower()


@pytest.mark.skipif(not PDF_AND.is_file(), reason="样本 PDF 不在库内")
def test_author_band_keeps_all_rows():
    from zjnote.ingest import authors as A
    det = A._first_page_detail(PDF_AND, T.extract_title(PDF_AND))
    names = det["authors"]
    assert len(names) == 22, names                       # Crossref 权威值 = 22
    assert names[0] == "Jiacheng Xu" and names[-1] == "Genquan Han", names[:3] + names[-2:]


@pytest.mark.skipif(not PDF_FEFET.is_file(), reason="样本 PDF 不在库内")
def test_author_band_nature_two_column():
    from zjnote.ingest import authors as A
    det = A._first_page_detail(PDF_FEFET, "Low-power edge detection based on ferroelectric "
                                         "field-effect transistor")
    names = det["authors"]
    assert len(names) == 17, names                       # Crossref 权威值 = 17
    assert names[0] == "Jiajia Chen" and names[-1] == "Genquan Han", names[:2] + names[-2:]


# ---------------------------------------------------------------------------
# 3. DOI 与相似度
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("doi,ok", [
    ("10.1038/s41467-024-55224-8", True),
    ("10.1007/s11432-024-4245-7", True),
    ("10.48550/arXiv.2401.00001", True),
    ("XX.XX/XXX.XX", False),
    ("10.xxxx/xxxx", False),
    ("doi:10.1038/x", False),                            # 带前缀的写法不算合法裸 DOI
    ("", False),
])
def test_doi_syntax(doi, ok):
    assert B.doi_syntax_ok(doi) is ok


def test_title_sim_substring_not_free_pass():
    """短子串不得直接给 0.97（反例：SpringerReference 词条 vs 完整会议论文题名）。"""
    sim = B.title_sim("Intra-operator Parallelism",
                      "Alpa: Automating Inter- and Intra-Operator Parallelism for "
                      "Distributed Deep Learning")
    assert sim < 0.6, sim


def test_title_sim_ligature_and_punct():
    a = "Low-power edge detection based on ferroelectric \ufb01eld-e\ufb00ect transistor"
    b = "Low-power edge detection based on ferroelectric field-effect transistor"
    assert B.title_sim(a, b) >= 0.98


# ---------------------------------------------------------------------------
# 4. 判定分支（纯函数，不联网）
# ---------------------------------------------------------------------------
def _rec(**kw):
    base = {"source": "crossref", "title": "", "authors": [], "year": "2025",
            "venue": "", "doi": "", "type": "journal-article"}
    base.update(kw)
    return base


def test_decide_container_record_clears_doi():
    local = {"title": "SCIENCE CHINA Information Sciences", "authors": [], "doi": "10.1007/x"}
    dec = B.decide(local, None, matched_by="doi", sim=0.0, err="not-article")
    assert dec["action"] == "clear_doi"
    assert dec["reason"] == "doi_is_container"


def test_decide_title_mismatch_keeps():
    local = {"title": "A totally different paper about brakes", "authors": [], "doi": ""}
    found = _rec(title="An AND-type 1T-FeFET array", authors=["A B"])
    dec = B.decide(local, found, matched_by="title", sim=0.2)
    assert dec["status"] == "needs_review" and dec["action"] == "keep"
    assert dec["reason"] == "title_mismatch"


def test_decide_remote_without_authors_not_trusted():
    local = {"title": "An AND-type 1T-FeFET array", "authors": ["Jiacheng Xu"], "doi": ""}
    found = _rec(title="An AND-type 1T-FeFET array", authors=[])
    dec = B.decide(local, found, matched_by="title", sim=1.0)
    assert dec["action"] == "keep" and dec["reason"] == "author_mismatch"


def test_decide_verified_by_doi():
    local = {"title": "An AND-type 1T-FeFET array", "authors": ["Jiacheng Xu"], "doi": "10.1/x"}
    found = _rec(title="An AND-type 1T-FeFET array", authors=["Jiacheng Xu", "B C"],
                 doi="10.1/x")
    dec = B.decide(local, found, matched_by="doi", sim=1.0)
    assert dec["status"] == "verified" and dec["action"] == "overwrite"


def test_apply_decision_clears_placeholder_doi_and_keeps_history():
    meta = {"title": "Some paper", "authors": ["A B"], "doi": "XX.XX/XXX.XX",
            "year": "", "venue": ""}
    dec = B.decide({"title": "Some paper", "authors": ["A B"], "doi": "XX.XX/XXX.XX"},
                   None, matched_by="", sim=0.0, err="no-record")
    changed = B.apply_decision(meta, dec)["changed"]
    assert meta["doi"] == ""
    assert meta["bib_before"]["doi"] == "XX.XX/XXX.XX"
    assert "doi" in changed
    assert meta["bib"]["status"] in ("needs_review", "unverified")


def test_apply_decision_overwrites_authors_with_provenance():
    meta = {"title": "t", "authors": ["Haoji Qian"], "doi": "", "year": "", "venue": ""}
    found = _rec(title="T", authors=["Jiajia Chen", "Haoji Qian"], doi="10.1038/x")
    dec = B.decide({"title": "t", "authors": ["Haoji Qian"], "doi": ""}, found,
                   matched_by="title", sim=1.0)
    B.apply_decision(meta, dec)
    assert meta["authors"] == ["Jiajia Chen", "Haoji Qian"]
    assert meta["authors_source"] == "crossref"
    assert meta["bib"]["status"] == "verified"


def test_authors_match_handles_initials():
    am = B.authors_match(["H. Qian", "Huan Liu"], ["Haoji Qian", "Huan Liu"])
    assert am["first_ok"] is True and am["cover"] >= 0.5


# ---------------------------------------------------------------------------
# 拆块不变量（第四十五轮第 34 轮的教训）：拆块后文字必须逐字不变
# ---------------------------------------------------------------------------
def test_figure_text_split_preserves_text():
    """`split_figure_text_blocks` 拆分后，整页文本（去空白）必须与拆分前完全一致。

    块的 `text` 是 `"\n".join(行文本)`，连字符跨行合并是行级完成的；
    用空格重组可能改字（实测"机构行拆分"实验里 OP:1 −5、IC:2 +8）。这里锁死不变量。
    """
    import re
    from zjnote.reading import layout as L
    blocks = [
        {"role": "body", "text": "Body sentence here\nConvolution output\nAccuracy<100%",
         "line_ids": [0, 1, 2], "block_id": "b0", "size": 10.0,
         "rect": {"x0": 0.13, "y0": 0.13, "x1": 0.90, "y1": 0.42},
         "fig": {"x0": 0.06, "y0": 0.05, "x1": 0.95, "y1": 0.43, "idx": 0}},
    ]
    lines = [
        {"n": 0, "t": "Body sentence here", "x0": 0.14, "y0": 0.14, "x1": 0.88, "y1": 0.16},
        {"n": 1, "t": "Convolution output", "x0": 0.14, "y0": 0.20, "x1": 0.40, "y1": 0.22},
        {"n": 2, "t": "Accuracy<100%", "x0": 0.14, "y0": 0.26, "x1": 0.35, "y1": 0.28},
    ]
    before = "".join(b["text"] for b in blocks)
    import os
    os.environ["ZJNOTE_FIGTEXT_SPLIT"] = "1"
    try:
        L.split_figure_text_blocks(blocks, lines)
    finally:
        os.environ.pop("ZJNOTE_FIGTEXT_SPLIT", None)
    after = "".join(b.get("text") or "" for b in blocks)
    norm = lambda x: re.sub(r"\s+", "", x)          # noqa: E731
    assert norm(before) == norm(after), (before, after)
