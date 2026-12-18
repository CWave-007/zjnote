"""v1.51.0：年份单一真源 / 旧错误年份纠正。"""
from __future__ import annotations

from zjnote.ingest.year import arxiv_year, normalize_year


def test_arxiv_year_parsing():
    assert arxiv_year("2309.16609") == 2023
    assert arxiv_year("10.48550/arXiv.2412.19437") == 2024
    assert arxiv_year("1706.03762") == 2017
    assert arxiv_year("9240.38292") is None
    assert arxiv_year("9999.12345") is None


def test_qwen_2026_is_corrected_to_2023():
    r = normalize_year({"year": 2026, "arxiv": "10.48550/arXiv.2309.16609", "venue": ""})
    assert r["year"] == 2023
    assert r["source"] == "arxiv"
    assert "2026" in r["conflict"]


def test_valid_demo_years_kept():
    assert normalize_year({"year": 2017, "arxiv": "1706.03762"})["year"] == 2017
    assert normalize_year({"year": 2024, "arxiv": "2412.19437"})["year"] == 2024


def test_missing_year_uses_arxiv_not_current_year():
    r = normalize_year({"year": None, "arxiv": "2002.05202"}, today=2026)
    assert r["year"] == 2020
    assert r["source"] == "arxiv"


def test_venue_year_can_legitimize_later_publication():
    r = normalize_year({"year": 2025, "arxiv": "2301.02152", "venue": "ICLR 2025"})
    assert r["year"] == 2025
    assert r["source"] == "venue"
    assert r["conflict"] == ""


def test_invalid_arxiv_does_not_invent_2092_or_current_year():
    r = normalize_year({"year": 2026, "arxiv": "9240.38292"}, today=2026)
    assert r["year"] is None
    assert r["invalid_arxiv"] is True


def test_non_arxiv_pdf_first_page_year_is_used():
    # 非 arXiv 论文：PDF 首页/版权页/会议页眉是主证据
    txt = "Proceedings of the ACM SIGCOMM 2024 Conference\n© 2024 ACM.\n"
    r = normalize_year({"year": None, "arxiv": ""}, pdf_text=txt)
    assert r["year"] == 2024 and r["source"] == "pdf", r


def test_crossref_and_bib_and_venue_sources():
    assert normalize_year({"year": 2026, "arxiv": ""}, crossref_year=2022)["year"] == 2022
    assert normalize_year({"year": 2026, "arxiv": ""}, bib_year=2021)["year"] == 2021
    assert normalize_year({"year": 2026, "arxiv": "",
                           "venue": "Proceedings of ACM SIGCOMM 2026"})["year"] == 2026


def test_existing_meta_year_only_corrected_by_strong_evidence():
    # 无 arXiv、无 PDF/Crossref/venue/BibTeX 证据时，不猜；保留现有合法年
    r = normalize_year({"year": 2024, "arxiv": ""})
    assert r["year"] == 2024
    # 有明显证据冲突时采用强证据
    r = normalize_year({"year": 2026, "arxiv": ""}, published_year=2023)
    assert r["year"] == 2023 and r["source"] == "pdf"
