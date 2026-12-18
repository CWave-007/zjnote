"""作者栏完整性单测（v1.35.0 / 第 34 轮 · P0/A8）。

覆盖三层：
  1. **清洗器**（`cite._clean_authors`）：脏数据必丢、真名必留；
  2. **渲染器**（`render_one` / `_bib_authors` / `_safe_bibkey`）：永不出首字母汤、空作者显式标记；
  3. **入库**（`import_.pdf_authors` / `import_arxiv` 元数据短路）：离线能从 PDF `/Author` 取回作者，
     且即使调用方给了标题+摘要，也**不会**再跳过 arXiv 元数据（那是 2026-11 丢作者的根因）。
"""
from __future__ import annotations

import json

import pytest


# ---------------------------------------------------------------------------
# 1. 清洗器
# ---------------------------------------------------------------------------

def test_clean_authors_rejects_dirty():
    """粘连串 / 半粘连 / 摘要正文 / 版式行 / 占位符 一律判脏。"""
    from zjnote.core.cite import _clean_authors

    dirty = [
        "JasonWuShir-KangScottJinYuyangYuan",            # 整串粘连（PaLM 型）
        "Tianyu ChenHaoyi Zhou",                          # 半粘连（两人名粘一起）
        "for managing computational costs when scalingup model parameters.However",  # 摘要
        "Editor: Alexander Clark",                        # 版式行
        "Anonymous Submission",                           # 占位符
        "BarretZoph*NoamShazeerEditor:AlexanderClark",    # 角标粘连
    ]
    for d in dirty:
        assert _clean_authors([d]) == [], d


def test_clean_authors_keeps_real_names():
    """缩写点 / 驼峰真名 / 虚词 / 机构署名**不许**误杀。"""
    from zjnote.core.cite import _clean_authors

    keep = [
        "Jorge A. Holguín-Lerma",
        "S. J. Ben Yoo",
        "Ronald McDonald",
        "Alice MacLeod",
        "John O'Mahony",
        "Hannah van der Waals",
        "J. R. R. Tolkien",
    ]
    assert _clean_authors(keep) == keep
    # 机构作为唯一作者是合法署名（`DeepSeek-V3 Technical Report` 就是 `DeepSeek-AI`）
    assert _clean_authors(["DeepSeek-AI"]) == ["DeepSeek-AI"]


def test_clean_authors_drops_org_when_people_exist():
    """有真名时，混进来的机构条目要被丢掉（真名一个不动）。"""
    from zjnote.core.cite import _clean_authors

    got = _clean_authors(["Khaled Hamidouche",
                          "ManjunathGorentlaVenkataNVIDIACorporation",
                          "John Bachan"])
    assert got == ["Khaled Hamidouche", "John Bachan"]


def test_clean_authors_strips_superscript():
    from zjnote.core.cite import _clean_authors
    assert _clean_authors(["Zixuan Zhou*", "Koichi Takiguchi†"]) == ["Zixuan Zhou", "Koichi Takiguchi"]


# ---------------------------------------------------------------------------
# 2. 渲染器
# ---------------------------------------------------------------------------

SOUP_RE = r"(?:[A-Z]\.\s){6,}"


@pytest.mark.parametrize("style", ["auto", "gbt7714", "ieee", "acl", "bibtex", "plain"])
def test_render_never_outputs_soup_or_glue(settings, style):
    """坏数据下，6 种风格都不得出现首字母汤或超长粘连串。"""
    import re

    from zjnote.core import cite

    doc = "model-perf/p1"
    meta = cite._meta_of(settings, doc)
    meta["authors"] = ["NinaWiedemannQuentinLeboutetMichaelPaulitschDianaWofkBenjaminUmmenhofer"]
    cite._CACHE[doc] = meta
    try:
        out = cite.render_one(settings, doc, style)
    finally:
        cite._CACHE.pop(doc, None)
    assert not re.search(SOUP_RE, out)
    assert not re.search(r"[A-Za-z]{60,}", out)
    assert "WiedemannQuentin" not in out


def test_render_empty_authors_is_explicit(settings):
    """空作者必须**显式**标记（旧实现静默省略 → 用户看到"没有作者栏"）。"""
    from zjnote.core import cite

    doc = "model-perf/p2"
    meta = cite._meta_of(settings, doc)
    meta["authors"] = []
    cite._CACHE[doc] = meta
    try:
        for style in ("auto", "gbt7714", "ieee", "plain"):
            assert cite.AUTHORS_MISSING in cite.render_one(settings, doc, style), style
        # BibTeX 不能把标记写进 author 字段（那就是非法条目），只能整体省略
        bib = cite.render_one(settings, doc, "bibtex")
        assert cite.AUTHORS_MISSING not in bib
        assert "author =" not in bib
    finally:
        cite._CACHE.pop(doc, None)


def test_safe_bibkey_falls_back(settings):
    """由粘连作者生成的超长 bibkey 必须回落到 arXiv 号（否则 .bib 无法编译）。"""
    from zjnote.core import cite

    assert cite._safe_bibkey({"bibkey": "a" * 700, "arxiv": "2204.02311"}, "a" * 700) == "2204.02311"
    assert cite._safe_bibkey({"bibkey": "lin2026agentssl"}, "lin2026agentssl") == "lin2026agentssl"


# ---------------------------------------------------------------------------
# 3. 入库
# ---------------------------------------------------------------------------

def test_split_author_field_separators():
    """PDF `/Author` 字段的三种分隔符（分号 / and / 逗号）都要能切。"""
    from zjnote.ingest.import_ import _split_author_field

    assert _split_author_field("Ethan Lin; Akanksha Sarkar; Jennifer J. Sun") == [
        "Ethan Lin", "Akanksha Sarkar", "Jennifer J. Sun"]
    assert _split_author_field("Quan Yuan and Jie Zhao") == ["Quan Yuan", "Jie Zhao"]
    assert _split_author_field("Jiaao He, Jidong Zhai, Tiago Antunes") == [
        "Jiaao He", "Jidong Zhai", "Tiago Antunes"]
    assert _split_author_field("") == []


def test_pdf_authors_reads_metadata(tmp_path):
    """PDF `/Author` 能读出干净作者；`Anonymous Submission` 被拒。"""
    from zjnote.ingest.import_ import pdf_authors

    good = tmp_path / "good.pdf"
    good.write_bytes(_pdf_with_author("Ethan Lin; Akanksha Sarkar; Jennifer J. Sun"))
    assert pdf_authors(good) == ["Ethan Lin", "Akanksha Sarkar", "Jennifer J. Sun"]

    bad = tmp_path / "bad.pdf"
    bad.write_bytes(_pdf_with_author("Anonymous Submission"))
    assert pdf_authors(bad) == []


def test_import_arxiv_fetches_meta_even_with_title_and_abstract(settings, monkeypatch, tmp_path):
    """**根因回归测试**：调用方给了标题+摘要，也必须去取 arXiv 元数据（否则作者永远是空）。

    2026-11 的 61 篇 UI 导入里 60 篇没有作者，就是这个短路造成的：
    `if fetch_meta and not (title_hint and abstract_hint)`。
    """
    from zjnote.ingest import import_ as imp

    ax = "2611.11238"
    incoming = settings.data_dir / "import" / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    (incoming / f"{ax}.pdf").write_bytes(b"%PDF-fake")

    calls = {"meta": 0, "authors": None}

    def fake_fetch(_settings, _ax):
        calls["meta"] += 1
        return {"title": "T", "abstract": "A", "authors": ["D. Lee", "N. Lee"], "year": 2026}, "api"

    def fake_import_pdf(_settings, _pdf, **kw):
        calls["authors"] = kw.get("authors_hint")
        return {"ok": True, "doc_id": "ml.training/x"}

    monkeypatch.setattr(imp, "fetch_arxiv_meta", fake_fetch)
    monkeypatch.setattr(imp, "import_pdf", fake_import_pdf)

    imp.import_arxiv(settings, ax, title_hint="已知标题", abstract_hint="已知摘要")
    assert calls["meta"] == 1, "给了标题+摘要就跳过元数据 = 作者会永远丢掉（旧 bug）"
    assert calls["authors"] == ["D. Lee", "N. Lee"]


def test_import_arxiv_skips_fetch_when_all_hints_given(settings, monkeypatch):
    """三样 hint 都齐时才允许跳过网络请求（省一次调用）。"""
    from zjnote.ingest import import_ as imp

    calls = {"meta": 0}
    monkeypatch.setattr(imp, "fetch_arxiv_meta",
                        lambda *_a, **_k: calls.__setitem__("meta", calls["meta"] + 1) or ({}, ""))
    monkeypatch.setattr(imp, "import_pdf", lambda *_a, **_k: {"ok": True})

    incoming = settings.data_dir / "import" / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    (incoming / "2401.00001.pdf").write_bytes(b"%PDF-fake")
    imp.import_arxiv(settings, "2401.00001", title_hint="T", abstract_hint="A",
                     authors_hint=["X Y"])
    assert calls["meta"] == 0


# ---------------------------------------------------------------------------
# 辅助：造一个带 /Author 的最小 PDF（pdfminer/pypdf 能读到 Info 字典）
# ---------------------------------------------------------------------------

def _pdf_with_author(author: str) -> bytes:
    objs: list[bytes] = []

    def add(body: str) -> int:
        objs.append(body.encode("latin-1", "replace"))
        return len(objs)

    add("<< /Type /Catalog /Pages 2 0 R >>")                       # 1
    add("<< /Type /Pages /Kids [3 0 R] /Count 1 >>")                # 2
    add("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>")  # 3
    esc = author.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    info = add(f"<< /Author ({esc}) /Title (t) >>")                  # 4
    out = b"%PDF-1.4\n"
    offs = []
    for i, body in enumerate(objs, start=1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        out += f"{o:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {info} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return out


def test_import_pdf_writes_ref_bib(settings, tmp_path):
    """**入库即写 ref.bib**（v1.35.0·尾巴 ②）：导出 `bib/domains/*.bib` 才不会漏新导入的文献。

    旧实现包内根本没有写 ref.bib 的代码（只有 scripts/fetch_meta.py 那条老管线写），
    于是 UI 导入的文献在 `bib/domains/*.bib` 里整批缺失。
    """
    from zjnote.ingest import import_ as imp

    pdf = tmp_path / "2611.99999.pdf"
    pdf.write_bytes(_pdf_with_author("Ethan Lin; Akanksha Sarkar"))
    out = imp.import_pdf(settings, pdf, domain="ml.training", note="none",
                         translate=False, title_hint="A Test Paper About Nothing",
                         propose=False)
    assert out.get("ok") or out.get("doc_id"), out
    doc_id = out.get("doc_id") or ""
    assert doc_id, out
    rb = settings.papers_dir / doc_id.split("/")[0] / doc_id.split("/")[1] / "ref.bib"
    assert rb.is_file(), f"入库没有写 ref.bib：{rb}"
    txt = rb.read_text(encoding="utf-8")
    assert txt.lstrip().startswith("@"), txt[:120]
    assert "author = {" in txt and "Lin" in txt, txt[:200]


# ---------------------------------------------------------------------------
# 4. 首页作者行闸门（第四十四轮 C1b）
# ---------------------------------------------------------------------------

def test_author_line_gate_accepts_three_shapes():
    """三种作者行写法都要放行：逗号分隔 / 带上标 / **纯空格无标记**（ICEMS 老版式）。"""
    from zjnote.ingest.authors import _line_accept, _names_from_line

    ok = [
        "Jiacheng Xu, Jiani Gu, Bowen Chen",
        "Jiajia Chen 1,2, Jiacheng Xu3, Jiani Gu 3",
        # 现场：`ml.efficiency/design-optimization-of-…-bd6664`（ICEMS 2018）第 4 行
        "Bowen Chen Jianhua Wu Mengjie Shen Qingguo Sun",
    ]
    for ln in ok:
        assert _line_accept(ln, _names_from_line(ln)), ln


def test_author_line_gate_rejects_title_and_affiliation():
    """标题行/机构行不许过闸（否则标题碎片被当人名，那篇就"永远 0 作者"）。"""
    from zjnote.ingest.authors import _line_accept, _names_from_line

    bad = [
        "Design Optimization of Frction Disc-Based",
        "Electromagnetic Brakes for Higher Braking Torque",
        "Breaking Barriers Accelerated Computing Coverage",
        "College of Electrical Engineering Zhejiang University",
        "Bowen Chen Jianhua Wu",                     # 只有 2 人且无标记 ⇒ 宁缺勿错
    ]
    for ln in bad:
        assert not _line_accept(ln, _names_from_line(ln)), ln
