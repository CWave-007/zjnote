"""第五十二轮 / B2-05：引用形态按 `doc_type` 分支。

本文件钉住 task-50 的验收四件事：

1. **4 类样本（paper / thesis / book / report）** 的 BibTeX 条目类型与必填字段：
   - paper → `@article`（有 venue）/ `@misc`（arXiv 预印本或无出处）；
   - thesis → `@mastersthesis` / `@phdthesis`（school/type/year/author/title，**缺失不伪造**）；
   - book → `@book`（publisher/isbn 可选）；
   - report → `@techreport`（institution/number 可选）；
   - slides / unknown → `@misc`（不写 `journal`）。
2. **禁止 `arXiv preprint` 兜底串**：任何非论文条目、以及"无 venue 且无 arXiv"的论文，
   任何 style 的输出里都不得出现该串（旧实现在 `cite.py:332` 写死 `journal = {arXiv preprint}`）。
3. **重复生成字节一致**：同一 doc 多次渲染必须逐字节相同（ref.bib 重新生成稳定）。
4. **正优化（paper 类逐字节一致）**：旧实现输出**合法**（有 venue 或 arXiv）的 paper 条目，
   新实现逐字节不差——这里用**硬编码的旧输出字符串**做对照（含 bibkey 规则不变）。
   唯一例外是旧输出本身含被禁兜底串的"无 venue 无 arXiv"论文，那是本任务要修的缺陷。

全部离线（tmp 库 fixture），不碰用户真库。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.core import cite      # noqa: E402
from zjnote.core import store     # noqa: E402

DOMAIN = "test.cite-types"
STYLES = ("auto", "gbt7714", "ieee", "acl", "bibtex", "plain")


# ---------------------------------------------------------------------------
# 夹具：往 tmp 库里放 meta.json（与生产同一真源形状）
# ---------------------------------------------------------------------------

def _put(settings, pid: str, meta: dict) -> str:
    d = settings.papers_dir / DOMAIN / pid
    d.mkdir(parents=True, exist_ok=True)
    m = {"id": pid, "domain": DOMAIN}
    m.update(meta)
    (d / "meta.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"{DOMAIN}/{pid}"


def _set_db_type(settings, doc_id: str, doc_type: str | None) -> None:
    """直接写 `documents.doc_type`（模拟 B2-03 回填后的索引快照）。"""
    domain, pid = doc_id.split("/", 1)
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, doc_type) "
            "VALUES (?,?,?,?)", (doc_id, domain, pid, doc_type))
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _fresh_cache():
    """`cite._CACHE` 只按 doc_id 做键（跨 tmp 库同 id 会串），逐测试清空。"""
    cite._CACHE.clear()
    yield
    cite._CACHE.clear()


# ---------------------------------------------------------------------------
# 样本 meta（覆盖 4 类 + slides/unknown + 各字段缺失态）
# ---------------------------------------------------------------------------

PAPER_VENUE = {"title": "Co-Packaged Optics Engine for 51.2T Switches",
               "authors": ["Wei Chen", "Li Zhang"], "year": 2024,
               "venue": "Journal of Lightwave Technology", "doi": "10.1109/JLT.2024.1234567",
               "bibkey": "chen2024cpo", "volume": "42", "number": "3", "pages": "1-10"}
PAPER_ARXIV = {"title": "Load-Balanced MoE Routing for LLM Serving", "authors": ["Hao Wang"],
               "year": 2025, "venue": "arXiv preprint", "arxiv": "2501.00001",
               "bibkey": "wang2025moe", "pub_type": "preprint"}
PAPER_BARE = {"title": "Internal Note on Cache Sizing", "authors": ["Li Zhang"],
              "year": 2020, "bibkey": "zhang2020cache"}
THESIS_PHD = {"doc_type": "thesis", "title": "面向大模型的分布式训练调度研究",
              "authors": ["张明"], "year": 2023, "school": "清华大学",
              "degree": "博士学位论文", "bibkey": "zhang2023thesis"}
THESIS_MASTER = {"doc_type": "thesis", "title": "电动汽车用永磁同步电机电磁设计与仿真研究",
                 "authors": ["陈博闻"], "year": 2020, "school": "浙江大学",
                 "degree": "硕士学位论文", "bibkey": "chen2020thesis"}
THESIS_MIN = {"doc_type": "thesis", "title": "Notes on the Analytical Engine",
              "authors": ["Ada Lovelace"], "year": 1843, "bibkey": "lovelace1843notes"}
BOOK = {"doc_type": "book", "title": "大语言模型", "authors": ["赵鑫", "李军毅"],
        "year": 2024, "publisher": "高等教育出版社", "isbn": "978-7-04-059987-1",
        "bibkey": "zhao2024llmbook"}
BOOK_MIN = {"doc_type": "book", "title": "Untitled Monograph", "authors": ["Anon Ymous"],
            "bibkey": "anonymous-monograph"}
REPORT = {"doc_type": "report", "title": "DeepSeek-V3 Technical Report",
          "authors": ["DeepSeek-AI"], "year": 2024, "institution": "DeepSeek",
          "number": "TR-2024-01", "bibkey": "deepseek2024v3"}
REPORT_MIN = {"doc_type": "report", "title": "Annual Review of Internal Systems",
              "authors": ["Systems Group"], "year": 2022, "bibkey": "systems2022review"}
SLIDES = {"doc_type": "slides", "title": "Scaling Laws: A Tutorial",
          "authors": ["Ana Chen"], "year": 2024, "venue": "NeurIPS 2024 Tutorial",
          "bibkey": "chen2024scaling"}
UNKNOWN = {"doc_type": "unknown", "title": "Untitled Scan 0001", "bibkey": "unknown-scan-0001"}
ESCAPE_BOOK = {"doc_type": "book", "title": "A & B: 100% _Robust_ #1 Study",
               "authors": ["John Smith"], "year": 2021, "publisher": "R&D Press",
               "bibkey": "smith2021escape"}


# ---------------------------------------------------------------------------
# 1. 四类样本：条目类型 + 必填字段
# ---------------------------------------------------------------------------

def test_thesis_phd_entry(settings):
    did = _put(settings, "thesis-phd", THESIS_PHD)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@phdthesis{zhang2023thesis,"), out
    for k in ("author", "title", "school", "type", "year"):
        assert f"\n  {k} = " in out, (k, out)
    assert "{清华大学}" in out and "{博士学位论文}" in out and "{2023}" in out


def test_thesis_master_entry(settings):
    did = _put(settings, "thesis-master", THESIS_MASTER)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@mastersthesis{chen2020thesis,"), out
    assert "\n  school = {浙江大学}" in out
    assert "\n  type = {硕士学位论文}" in out


def test_thesis_missing_fields_are_not_fabricated(settings):
    """缺 school/degree 就**不写**这两个字段（不许拿条目名反推学位名）。"""
    did = _put(settings, "thesis-min", THESIS_MIN)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@phdthesis{lovelace1843notes,"), out
    assert "school" not in out and "type" not in out
    assert "\n  year = {1843}" in out


def test_book_entry(settings):
    did = _put(settings, "book", BOOK)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@book{zhao2024llmbook,"), out
    for k in ("author", "title", "publisher", "isbn", "year"):
        assert f"\n  {k} = " in out, (k, out)


def test_book_optional_fields_omitted(settings):
    did = _put(settings, "book-min", BOOK_MIN)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@book{anonymous-monograph,"), out
    assert "publisher" not in out and "isbn" not in out


def test_report_entry(settings):
    did = _put(settings, "report", REPORT)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@techreport{deepseek2024v3,"), out
    for k in ("author", "title", "institution", "number", "year"):
        assert f"\n  {k} = " in out, (k, out)


def test_report_optional_fields_omitted(settings):
    did = _put(settings, "report-min", REPORT_MIN)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@techreport{systems2022review,"), out
    assert "institution" not in out and "number" not in out


def test_slides_and_unknown_are_misc(settings):
    slides = cite.render_one(settings, _put(settings, "slides", SLIDES), "bibtex")
    assert slides.startswith("@misc{chen2024scaling,"), slides
    assert "\n  howpublished = {NeurIPS 2024 Tutorial}" in slides
    assert "journal" not in slides
    unknown = cite.render_one(settings, _put(settings, "unknown", UNKNOWN), "bibtex")
    assert unknown.startswith("@misc{unknown-scan-0001,"), unknown
    assert "journal" not in unknown and "howpublished" not in unknown


def test_paper_venue_is_article(settings):
    out = cite.render_one(settings, _put(settings, "paper-venue", PAPER_VENUE), "bibtex")
    assert out.startswith("@article{chen2024cpo,"), out
    assert "\n  journal = {Journal of Lightwave Technology}" in out


def test_paper_arxiv_uses_misc_with_eprint(settings):
    out = cite.render_one(settings, _put(settings, "paper-arxiv", PAPER_ARXIV), "bibtex")
    assert out.startswith("@misc{wang2025moe,"), out
    assert "\n  eprint = {2501.00001}" in out
    assert "\n  archivePrefix = {arXiv}" in out


# ---------------------------------------------------------------------------
# 2. 禁止兜底串
# ---------------------------------------------------------------------------

NON_PAPER = [("thesis-phd", THESIS_PHD), ("thesis-master", THESIS_MASTER),
             ("thesis-min", THESIS_MIN), ("book", BOOK), ("book-min", BOOK_MIN),
             ("report", REPORT), ("report-min", REPORT_MIN), ("slides", SLIDES),
             ("unknown", UNKNOWN)]


def test_non_paper_never_has_arxiv_preprint(settings):
    """非论文条目在**任何 style**下都不得出现 `arXiv preprint` 兜底串。"""
    for pid, meta in NON_PAPER:
        did = _put(settings, pid, meta)
        for st in STYLES:
            out = cite.render_one(settings, did, st)
            assert "arXiv preprint" not in out, (pid, st, out)


def test_paper_without_venue_or_arxiv_has_no_fake_preprint(settings):
    """paper 无 venue 且无 arXiv：旧实现写死 `journal = {arXiv preprint}`（B2-05 禁）。"""
    did = _put(settings, "paper-bare", PAPER_BARE)
    out = cite.render_one(settings, did, "bibtex")
    assert "arXiv preprint" not in out, out
    assert not out.startswith("@article"), out      # 没有期刊名就不该冒充 @article
    assert out.startswith("@misc{zhang2020cache,"), out
    for st in STYLES:
        assert "arXiv preprint" not in cite.render_one(settings, did, st), st


# ---------------------------------------------------------------------------
# 3. 重复生成字节一致（ref.bib 重新生成稳定）
# ---------------------------------------------------------------------------

ALL_SAMPLES = ([("paper-venue", PAPER_VENUE), ("paper-arxiv", PAPER_ARXIV),
                ("paper-bare", PAPER_BARE)] + NON_PAPER)


def test_repeated_rendering_is_byte_identical(settings):
    for pid, meta in ALL_SAMPLES:
        did = _put(settings, pid, meta)
        for st in STYLES:
            outs = {cite.render_one(settings, did, st) for _ in range(3)}
            assert len(outs) == 1, (pid, st, outs)


def test_meta_and_db_fallback_agree_and_meta_wins(settings):
    """meta 优先：meta 有 doc_type 时 DB 的值不得覆盖它。"""
    did = _put(settings, "paper-venue", dict(PAPER_VENUE, doc_type="paper"))
    _set_db_type(settings, did, "thesis")
    assert cite.render_one(settings, did, "bibtex").startswith("@article{chen2024cpo,")
    did2 = _put(settings, "book", BOOK)
    _set_db_type(settings, did2, "thesis")
    assert cite.render_one(settings, did2, "bibtex").startswith("@book{zhao2024llmbook,")


def test_doc_type_db_fallback(settings):
    """meta 缺 doc_type 时回落到 `documents.doc_type`（B2-03 回填后的库）。"""
    meta = {"title": "光盘库冷数据分层调度研究", "authors": ["王芳"], "year": 2021,
            "school": "北京大学", "degree": "硕士学位论文", "bibkey": "wang2021tiering"}
    did = _put(settings, "db-thesis", meta)
    _set_db_type(settings, did, "thesis")
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@mastersthesis{wang2021tiering,"), out
    assert "\n  school = {北京大学}" in out


def test_missing_doc_type_defaults_to_paper(settings):
    """meta/DB 都没有 doc_type（= 存量 1466 篇现状）→ 按 paper，旧形态不变。"""
    did = _put(settings, "paper-venue", PAPER_VENUE)
    out = cite.render_one(settings, did, "bibtex")
    assert out.startswith("@article{chen2024cpo,"), out


def test_invalid_doc_type_value_defaults_to_paper(settings):
    """非法 doc_type（脏数据）不许抛异常，按 paper 处理。"""
    did = _put(settings, "dirty", {"doc_type": "banana", "title": "Dirty Type Doc",
                                   "authors": ["Li Lei"], "year": 2020, "venue": "Some Journal",
                                   "bibkey": "lilei2020dirty"})
    assert cite.render_one(settings, did, "bibtex").startswith("@article{lilei2020dirty,")


# ---------------------------------------------------------------------------
# 4. BibTeX 转义（中文/特殊字符）
# ---------------------------------------------------------------------------

def test_bibtex_escaping_of_specials(settings):
    did = _put(settings, "escape", ESCAPE_BOOK)
    out = cite.render_one(settings, did, "bibtex")
    assert r"A \& B: 100\% \_Robust\_ \#1 Study" in out, out
    assert r"publisher = {R\&D Press}" in out, out
    # 中文字段原样保留（xelatex/biblatex 可直接编译，不做 ASCII 化）
    cjk = cite.render_one(settings, _put(settings, "thesis-master", THESIS_MASTER), "bibtex")
    assert "{电动汽车用永磁同步电机电磁设计与仿真研究}" in cjk


def test_newline_in_title_is_folded(settings):
    meta = {"doc_type": "book", "title": "Line One\nLine Two", "authors": ["A B"],
            "year": 2020, "bibkey": "ab2020lines"}
    out = cite.render_one(settings, _put(settings, "multiline", meta), "bibtex")
    assert "Line One Line Two" in out and "Line One\n" not in out


# ---------------------------------------------------------------------------
# 5. 正优化：paper 类旧输出**逐字节一致**（硬编码旧实现字符串）
# ---------------------------------------------------------------------------

# 取自已冻结的旧实现（v1.47.0 `cite.py`，仅 paper 分支合法输出；bibkey 生成规则未改）
OLD_PAPER_VENUE = {
    "bibtex": ('@article{chen2024cpo,\n  author = {Chen, Wei and Zhang, Li},\n'
               '  title = {Co-Packaged Optics Engine for 51.2T Switches},\n'
               '  journal = {Journal of Lightwave Technology},\n  year = {2024},\n'
               '  volume = {42},\n  number = {3},\n  pages = {1-10},\n'
               '  doi = {10.1109/JLT.2024.1234567}\n}'),
    "gbt7714": ('Chen W, Zhang L. Co-Packaged Optics Engine for 51.2T Switches[J]. '
                'Journal of Lightwave Technology, 2024, 42(3): 1-10. '
                'doi: 10.1109/JLT.2024.1234567.'),
    "ieee": ('W. Chen and L. Zhang, "Co-Packaged Optics Engine for 51.2T Switches," '
             'Journal of Lightwave Technology, vol. 42, no. 3, pp. 1-10, 2024, '
             'doi: 10.1109/JLT.2024.1234567.'),
}
OLD_PAPER_ARXIV = {
    "bibtex": ('@misc{wang2025moe,\n  author = {Wang, Hao},\n'
               '  title = {Load-Balanced MoE Routing for LLM Serving},\n  year = {2025},\n'
               '  eprint = {2501.00001},\n  archivePrefix = {arXiv},\n'
               '  howpublished = {arXiv preprint}\n}'),
    "gbt7714": 'Wang H. Load-Balanced MoE Routing for LLM Serving[Preprint]. arXiv:2501.00001, 2025.',
    "ieee": ('H. Wang, "Load-Balanced MoE Routing for LLM Serving," '
             'arXiv preprint arXiv:2501.00001, 2025.'),
}


def test_paper_outputs_byte_identical_to_old_implementation(settings):
    venue = _put(settings, "paper-venue", PAPER_VENUE)
    for st, want in OLD_PAPER_VENUE.items():
        got = cite.render_one(settings, venue, st)
        assert got == want, f"{st} 漂移：\nOLD={want!r}\nNEW={got!r}"
    arxiv = _put(settings, "paper-arxiv", PAPER_ARXIV)
    for st, want in OLD_PAPER_ARXIV.items():
        got = cite.render_one(settings, arxiv, st)
        assert got == want, f"{st} 漂移：\nOLD={want!r}\nNEW={got!r}"


def test_paper_bibkey_rule_unchanged(settings):
    """红线：bibkey 生成规则不动（新分支也必须沿用同一 key）。"""
    for pid, meta in (("paper-venue", PAPER_VENUE), ("paper-arxiv", PAPER_ARXIV),
                      ("paper-bare", PAPER_BARE)):
        out = cite.render_one(settings, _put(settings, pid, meta), "bibtex")
        assert out.split("{", 1)[1].split(",", 1)[0] == meta["bibkey"], out
