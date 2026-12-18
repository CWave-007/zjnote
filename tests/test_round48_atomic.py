"""r48 P1-2a：非原子写 + 静默失败根治的回归测试。

覆盖（全部离线，只写 tmp 库）：
  ① ref.bib 写失败可感知（不静默、不中断导入，warnings 里可见）；
  ② survey/runs.py 三个写路径（rebuild_missing md / fix_missing_titles md + sidecar）原子落盘、无 .tmp 残留；
  ③ figtruth `_word_boxes` / `page_truth` 位图路径失败时 `report_failure` 被调用；
  ④ 无界缓存上限（cite._CACHE / retrieve._TITLE_CACHE / figbind._TITLE_CACHE）；
  ⑤ `atomic_write_json` 与旧 `json.dumps` 逐字节等价（indent=1 / newline 组合）。
"""
from __future__ import annotations

import json

import pytest

from tests.conftest import make_pdf


# ---------------------------------------------------------------------------
# ⑤ 字节等价：atomic_write_json 与旧 json.dumps 逐字节一致
# ---------------------------------------------------------------------------
def test_atomic_write_json_byte_identical_indent1_no_newline(tmp_path):
    """B4/B6/domainterms/outline 用的 `indent=1, newline=False` 必须与旧字节逐字相同。"""
    from zjnote.core import files as F
    obj = {"title": "综述", "sections": [{"en": "term", "zh": "术语"}], "n": 3, "x": None}
    p = tmp_path / "x.json"
    F.atomic_write_json(p, obj, indent=1, newline=False)
    expect = json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8")
    assert p.read_bytes() == expect


def test_atomic_write_json_byte_identical_indent1_newline(tmp_path):
    """abbrev 用的 `indent=1, newline=True`（默认）必须与旧字节（末尾带换行）逐字相同。"""
    from zjnote.core import files as F
    obj = {"doc_id": "d/p", "terms": {"AP": "Average Precision"}}
    p = tmp_path / "x.json"
    F.atomic_write_json(p, obj, indent=1)
    expect = (json.dumps(obj, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    assert p.read_bytes() == expect


def test_atomic_write_leaves_no_tmp_and_preserves_bytes(tmp_path):
    """原子写走 tmp+os.replace：最终文件字节正确、目录里无 .tmp 残留。"""
    from zjnote.core import files as F
    p = tmp_path / "sub" / "note.md"
    text = "# 标题\n\n正文"
    F.atomic_write(p, text)
    assert p.read_text(encoding="utf-8") == text
    assert list(p.parent.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# ① ref.bib 写失败可感知
# ---------------------------------------------------------------------------
def test_ref_bib_write_failure_surfaces_warning(settings, tmp_path, monkeypatch):
    """ref.bib 是真源：写失败不许静默吞（D125），要进返回的 warnings，且不中断导入。"""
    from zjnote.core import files as F
    from zjnote.ingest import import_ as imp

    # 关掉网络核验/补全，纯离线跑完导入主路径
    settings.raw.setdefault("ingest", {})["verify"] = False
    settings.raw.setdefault("ingest", {})["crossref"] = False

    pdf = tmp_path / "probe-atomic.pdf"
    make_pdf(["A Test Paper About Nothing", "Author X", "Abstract: test"], pdf)

    real = F.atomic_write

    def _fail_refbib(path, text):
        if path.name == "ref.bib":
            raise OSError("read-only filesystem (simulated)")
        return real(path, text)

    monkeypatch.setattr(F, "atomic_write", _fail_refbib)

    out = imp.import_pdf(settings, pdf, domain="ml.training", note="none",
                         translate=False, title_hint="A Test Paper About Nothing",
                         propose=False)
    assert out.get("ok") or out.get("doc_id"), out
    warnings = out.get("warnings") or []
    assert any("ref.bib 写入失败" in w for w in warnings), warnings
    # 失败被记录而非静默，同时导入不中断（没有抛出）；ref.bib 确实没写成
    doc_id = out.get("doc_id") or ""
    dom, pid = doc_id.split("/", 1)
    rb = settings.papers_dir / dom / pid / "ref.bib"
    assert not rb.is_file()


# ---------------------------------------------------------------------------
# ② survey/runs.py 三个写路径原子性
# ---------------------------------------------------------------------------
def _insert_run(settings, run_id, slug, seq, path, sections):
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO survey_runs"
            "(run_id, slug, seq, mode, status, chosen, pinned, path,"
            " sections_json, metrics_json, problems_json, doc_ids_json, paper_keys_json, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, slug, seq, "full", "ok", 0, 0, str(path),
             json.dumps(sections, ensure_ascii=False), "{}", "[]", "[]", "[]",
             "2026-01-01T00:00:00"))
        conn.commit()
    finally:
        conn.close()


def test_repair_missing_markdown_writes_atomically(settings):
    """B2：rebuild_missing 重建 md 走原子写，内容正确、目录无 .tmp 残留。"""
    from zjnote.survey import merge
    from zjnote.survey import runs

    slug = "probe-atomic"
    d = settings.surveys_history_dir / slug
    md = d / "v001-20260101T000000-skeleton.md"
    sections = {"groups": "", "intro": "引言", "timeline": "脉络", "reps": "代表",
                "outlook": "展望", "refs": "参考文献"}
    _insert_run(settings, f"{slug}#v001", slug, 1, md, sections)

    out = runs.repair_missing_markdown(settings, dry_run=False)
    assert md.is_file(), out
    # _recover_title 无切片/无侧车 → 兜底成 slug
    assert md.read_text(encoding="utf-8") == merge._assemble_markdown(slug, sections, 0, 0)
    assert list(d.glob("*.tmp")) == []


def test_fix_missing_titles_writes_atomically(settings):
    """B3/B4：fix_missing_titles 就地改 md + sidecar 均原子写；sidecar 字节与旧 json.dumps 一致。"""
    from zjnote.survey import runs

    slug = "probe-title"
    title = "A Proper Survey Title"
    d = settings.surveys_history_dir / slug
    d.mkdir(parents=True, exist_ok=True)
    md = d / "v001-20260101T000000-skeleton.md"
    md.write_text(f"# {slug}\n\n正文内容\n", encoding="utf-8")
    js = md.with_suffix(".json")
    sidecar = {"run_id": f"{slug}#v001", "slug": slug, "title": title}
    js.write_text(json.dumps(sidecar, ensure_ascii=False, indent=1), encoding="utf-8")
    _insert_run(settings, f"{slug}#v001", slug, 1, md, {"groups": ""})

    out = runs.fix_missing_titles(settings, dry_run=False, slug=slug)
    assert out.get("fixed"), out
    # md 的 H1 被换成从侧车找回的 title
    assert md.read_text(encoding="utf-8").startswith(f"# {title}")
    # sidecar 字节与旧实现逐字相同（indent=1、无末尾换行）
    expect = {"run_id": f"{slug}#v001", "slug": slug, "title": title}
    assert js.read_text(encoding="utf-8") == json.dumps(expect, ensure_ascii=False, indent=1)
    assert list(d.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# ③ figtruth report_failure 被调用
# ---------------------------------------------------------------------------
def test_figtruth_word_boxes_reports_failure(monkeypatch):
    from zjnote.reading import figtruth as FT

    calls: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(FT, "report_failure", lambda where, exc: calls.append((where, exc)))

    class _BadPage:
        def get_text(self, what):
            raise RuntimeError("boom")

    out = FT._word_boxes(_BadPage(), 100.0, 100.0)
    assert out == []
    assert len(calls) == 1 and calls[0][0] == "word_boxes"


def test_figtruth_page_truth_reports_image_info_failure(settings, monkeypatch):
    """A3：位图矩形路径失败要上报（不再 pass 静默），且 page_truth 行为不变（返回 []）。"""
    from zjnote.reading import figtruth as FT
    from zjnote.reading import pdfsrc as ps

    calls: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(FT, "report_failure", lambda where, exc: calls.append((where, exc)))
    monkeypatch.setattr(ps, "fitz_available", lambda: True)

    class _Rect:
        width = 612.0
        height = 792.0

    class _BadPage:
        rect = _Rect()

        def get_image_info(self):
            raise RuntimeError("boom")

        def get_text(self, what):
            return []

        def get_drawings(self):
            return []

    class _Doc:
        page_count = 1

        def __getitem__(self, i):
            return _BadPage()

        def close(self):
            pass

    monkeypatch.setattr(ps, "fitz_open", lambda pdf: _Doc())

    out = FT.page_truth(settings, "optical-interconnect/2024-chen-cpo-engine", 1)
    assert out == []
    assert len(calls) == 1 and calls[0][0] == "image_info"


# ---------------------------------------------------------------------------
# ④ 无界缓存上限
# ---------------------------------------------------------------------------
def test_cite_cache_is_bounded(settings, monkeypatch):
    from zjnote.core import cite
    monkeypatch.setattr(cite, "_CACHE_MAX", 8)
    cite._CACHE.clear()
    try:
        for i in range(40):
            cite._meta_of(settings, f"optical-interconnect/doc-{i}")
        assert len(cite._CACHE) <= cite._CACHE_MAX
    finally:
        cite._CACHE.clear()


def test_retrieve_title_cache_is_bounded(settings, monkeypatch):
    from zjnote.core import store
    from zjnote.rag import retrieve
    monkeypatch.setattr(retrieve, "_TITLE_CACHE_MAX", 8)
    retrieve._TITLE_CACHE.clear()
    conn = store.connect(settings)
    try:
        for i in range(40):
            retrieve._title_of(conn, f"optical-interconnect/doc-{i}")
        assert len(retrieve._TITLE_CACHE) <= retrieve._TITLE_CACHE_MAX
    finally:
        conn.close()
        retrieve._TITLE_CACHE.clear()


def test_figbind_title_cache_is_bounded(settings, monkeypatch):
    from zjnote.reading import figbind
    monkeypatch.setattr(figbind, "_TITLE_CACHE_MAX", 8)
    figbind._TITLE_CACHE.clear()
    try:
        for i in range(40):
            figbind._doc_title(settings, f"optical-interconnect/doc-{i}")
        assert len(figbind._TITLE_CACHE) <= figbind._TITLE_CACHE_MAX
    finally:
        figbind._TITLE_CACHE.clear()
