"""第四十五轮 E5 下半：Crossref 备源的"引用下限自适应"（免密钥经典检索）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.recommend import classics as C          # noqa: E402


def _payload(items):
    return {"message": {"items": items, "total-results": len(items)}}


def _item(title, cites, year=2020, doi="10.1/x"):
    return {"title": [title], "is-referenced-by-count": cites,
            "issued": {"date-parts": [[year]]}, "DOI": doi,
            "type": "journal-article", "container-title": ["J"]}


def test_high_floor_keeps_qualifying_items(monkeypatch):
    monkeypatch.setattr(C, "_http_json", lambda *a, **k: _payload([
        _item("A very cited paper", 500), _item("Another cited paper", 120)]))
    items, hits = C.search_crossref("some query", min_cites=100, per_page=4)
    assert len(items) == 2 and hits == 2
    assert all("_min_cites_used" not in it for it in items)      # 没放宽


def test_low_floor_fallback_when_nothing_qualifies(monkeypatch):
    """相关性排序里高引论文不在前列 ⇒ 一次放宽到 min_cites//4，仍按引用降序。"""
    monkeypatch.setattr(C, "_http_json", lambda *a, **k: _payload([
        _item("Moderate paper", 60), _item("Lowish paper", 40), _item("Weak paper", 30)]))
    items, _ = C.search_crossref("some query", min_cites=100, per_page=4)
    assert len(items) == 3, items
    assert [it["citations"] for it in items] == [60, 40, 30]
    assert all(it.get("_min_cites_used") == 25 for it in items)


def test_fallback_respects_new_floor(monkeypatch):
    monkeypatch.setattr(C, "_http_json", lambda *a, **k: _payload([
        _item("Too weak", 5), _item("Ok", 40)]))
    items, _ = C.search_crossref("q", min_cites=100, per_page=4)
    assert [it["citations"] for it in items] == [40]


def test_no_fallback_when_floor_already_low(monkeypatch):
    monkeypatch.setattr(C, "_http_json", lambda *a, **k: _payload([_item("x", 5)]))
    items, _ = C.search_crossref("q", min_cites=10, per_page=4)
    assert items == []                    # 下限已很低，不再放宽


# ---------------------------------------------------------------------------
# E5 下半：Semantic Scholar 备源（免密钥）
# ---------------------------------------------------------------------------
def test_s2_switch_default_off(monkeypatch):
    monkeypatch.delenv("ZJNOTE_CLASSICS_S2", raising=False)
    assert C._s2_on() is False
    monkeypatch.setenv("ZJNOTE_CLASSICS_S2", "1")
    assert C._s2_on() is True


def test_search_semantic_maps_fields_and_filters(monkeypatch):
    payload = {"total": 3, "data": [
        {"title": "A classic paper on optical interconnects", "year": 2019,
         "citationCount": 420, "externalIds": {"DOI": "10.1/abc", "ArXiv": "1901.00001"},
         "venue": "JLT"},
        {"title": "Too few citations", "year": 2021, "citationCount": 12,
         "externalIds": {}, "venue": "X"},
        {"title": "", "year": 2020, "citationCount": 999, "externalIds": {}, "venue": "Y"},
    ]}
    monkeypatch.setattr(C, "_http_json", lambda *a, **k: payload)
    items, total = C.search_semantic("optical interconnect", min_cites=100, per_page=5)
    assert total == 3
    assert len(items) == 1, items                       # 低引与空标题都被筛掉
    it = items[0]
    assert it["citations"] == 420 and it["doi"] == "10.1/abc"
    assert it["arxiv_id"] == "1901.00001" and it["venue"] == "JLT"
    assert it["year"] == 2019
    # 字段必须与 openalex 口径一致（调用方无需分支）
    for k in ("_abstract", "title", "year", "citations", "doi", "arxiv_id",
              "openalex_id", "type", "venue"):
        assert k in it, k
