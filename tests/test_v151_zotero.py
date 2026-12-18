"""v1.51.0：Zotero 导入端到端可用性（CSL/BibTeX → meta → meta-only 索引 → 列表/检索 → 回滚）。"""
from __future__ import annotations

import json
from pathlib import Path

from zjnote.core import store


def _rows(settings):
    conn = store.connect(settings, readonly=True)
    try:
        return [dict(r) for r in conn.execute("SELECT doc_id, title, year, has_pdf FROM documents")]
    finally:
        conn.close()


def _csl():
    return json.dumps([
        {"id": "Z1", "type": "article-journal",
         "title": "Co-Packaged Optics for AI Datacenter",
         "author": [{"family": "Doe", "given": "Jane"}],
         "issued": {"date-parts": [[2024]]},
         "DOI": "10.1234/cpo.test",
         "URL": "https://arxiv.org/abs/2401.12345",
         "abstract": "optical interconnect silicon photonics co-packaged optics"},
        {"id": "Z2", "type": "thesis", "title": "硅光收发机研究",
         "author": [{"family": "王", "given": "五"}],
         "issued": {"date-parts": [[2023]]}, "publisher": "浙江大学"},
    ], ensure_ascii=False)


def test_zotero_import_is_indexed_visible_and_rollback_clean(settings):
    from zjnote.ingest import zotero
    from zjnote.rag import retrieve
    r = zotero.import_records(settings, zotero.parse_csl_json(_csl()), domain="auto")
    assert r["ok"] and r["imported"] == 2, r
    assert not r.get("warnings"), r
    docs = _rows(settings)
    assert len(docs) == 2 and all(d["has_pdf"] == 0 for d in docs), docs
    conn = store.connect(settings, readonly=True)
    try:
        tax = [dict(r) for r in conn.execute("SELECT doc_id, topic, status FROM doc_tax")]
    finally:
        conn.close()
    assert tax and all(t["topic"] for t in tax), tax
    hits = retrieve.search(settings, "Co-Packaged Optics", limit=5)
    assert any("co-packaged-optics-for-ai-datacenter" in (h.get("doc_id") or "") for h in hits), hits
    rb = zotero.rollback(settings, r["doc_ids"])
    assert rb["ok"] and len(rb["removed"]) == 2, rb
    assert _rows(settings) == []
    # 目录也已清干净
    for did in r["doc_ids"]:
        d, pid = did.split("/", 1)
        assert not (Path(settings.papers_dir) / d / pid).exists()


def test_zotero_dry_run_writes_nothing(settings):
    from zjnote.ingest import zotero
    before_meta = sorted(str(p) for p in Path(settings.papers_dir).rglob("meta.json"))
    before_rows = _rows(settings)
    r = zotero.import_records(settings, zotero.parse_csl_json(_csl()), domain="unclassified", dry_run=True)
    assert r["imported"] == 2 and r["dry_run"] is True
    assert sorted(str(p) for p in Path(settings.papers_dir).rglob("meta.json")) == before_meta
    assert _rows(settings) == before_rows


def test_zotero_dedup_doi_arxiv_title(settings):
    from zjnote.ingest import zotero
    r1 = zotero.import_records(settings, zotero.parse_csl_json(_csl()), domain="unclassified")
    assert r1["imported"] == 2
    r2 = zotero.import_records(settings, zotero.parse_csl_json(_csl()), domain="unclassified")
    assert r2["imported"] == 0 and r2["skipped_n"] == 2, r2


def test_zotero_rollback_keeps_paper_with_pdf(settings):
    from zjnote.ingest import zotero
    r = zotero.import_records(settings, zotero.parse_csl_json(_csl()), domain="unclassified")
    did = r["doc_ids"][0]
    d, pid = did.split("/", 1)
    (Path(settings.papers_dir) / d / pid / "paper.pdf").write_bytes(b"%PDF-1.4")
    rb = zotero.rollback(settings, [did])
    assert rb["removed"] == [] and rb["kept"], rb
    assert _rows(settings)  # 仍保留


def test_zotero_parse_bibtex_and_year_none(settings):
    from zjnote.ingest import zotero
    bib = ("@article{k1, title={A Test Article}, author={Li Si and Wang Wu},"
           " year={2022}, journal={Test Journal}, doi={10.1000/abc}}\n")
    recs = zotero.parse_bibtex(bib)
    assert recs and recs[0]["title"] == "A Test Article" and recs[0]["year"] == 2022
    recs2 = zotero.parse_csl_json(json.dumps([{"title": "No Year", "type": "book"}]))
    r = zotero.import_records(settings, recs2, domain="unclassified")
    assert r["imported"] == 1 and r["warnings"] == []
    meta = json.loads((Path(settings.papers_dir) / r["doc_ids"][0] / "meta.json").read_text(encoding="utf-8"))
    assert meta["year"] is None and meta["doc_type"] == "book"


def test_zotero_bibtex_nested_braces_title_venue():
    """Better BibTeX 常用 {GPT-4} 保护大小写；旧正则会把 title 整段丢掉。"""
    from zjnote.ingest import zotero
    b = ('@article{k1, title={A {GPT-4} Study of {LLM}s}, author={Li Si and Wang Wu},'
         ' year={2022}, journal={Test {Journal}}, doi={10.1000/abc}}')
    recs = zotero.parse_bibtex(b)
    assert recs and recs[0]["title"] == "A GPT-4 Study of LLMs", recs
    assert recs[0]["venue"] == "Test Journal"
