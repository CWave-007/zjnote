"""第四十九轮 / B2-03：**保底入库 + 标题清洗 + 中文元数据 + 受控回填 CLI**。

钉住 task-49 的五组验收：

1. **标题清洗**（CNKI 百分号编码 → 中文；GBK；截断前缀；`-<hash8>`/`.pdf`/全角空格/换行）
   并保证**正常标题一字不改**（红线：只清洗异常标题）；
2. **作者清洗**：`["CNKI"]`/`www.*` 噪声作者置空 + warning，真名保留；
3. **中文元数据**：CNKI/万方版式（学位授予单位/指导教师/硕士学位论文/中图分类号）
   → `publisher/degree/advisor/isbn`（只填空，不编造）；
4. **unknown 保底全能力**：`doc_type=unknown` 的文档照样进索引/可检索/可读/可译/可笔记，
   `meta_status=pending`，且历史 `type="paper"` 不变；
5. **受控回填**：dry-run **改 0 字节**；apply 只写 tmp 库、且审计
   `data/audit/meta-backfill-*.jsonl` 可查（before/after）；重复 apply 幂等；
   回填前后**旧读取字段逐字段一致**（正优化）。

全部离线（`ingest.verify/crossref` 关、LLM 用 `FakeLLM`）、只写 tmp 库，不碰真库。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import urllib.parse
from pathlib import Path

import pytest
from conftest import FakeLLM, make_pdf

# ---------------------------------------------------------------------------
# 夹具数据
# ---------------------------------------------------------------------------

# B2-02 夹具里的完整 CNKI 编码标题（UTF-8 百分号编码，完整可解）
PCT_TITLE = ("%E7%94%B5%E5%8A%A8%E6%B1%BD%E8%BD%A6%E7%94%A8%E6%B0%B8%E7%A3%81%E5%90%8C"
             "%E6%AD%A5%E7%94%B5%E6%9C%BA%E7%94%B5%E7%A3%81%E8%AE%BE%E8%AE%A1")
CNKI_TITLE = "电动汽车用永磁同步电机电磁设计"
# 真库实测的损坏形态：编码串尾部被截断（`%E6%AD%A5` 丢了 `5`）+ 8 位哈希后缀
REAL_BROKEN_TITLE = ("%E7%94%B5%E5%8A%A8%E6%B1%BD%E8%BD%A6%E7%94%A8%E6%B0%B8%E7%A3%81"
                     "%E5%90%8C%E6%AD%A-80cb892e")
# GBK 百分号编码（老库/老 PDF 的形态）
GBK_TITLE = "电动汽车用永磁同步电机"
GBK_ENCODED = urllib.parse.quote(GBK_TITLE.encode("gbk"))

# CNKI 学位论文首页文本（真实版式的字段顺序）
CNKI_PAGE = (
    "分类号：TM351 单位代码：10335 密级：公开 浙江大学硕士学位论文 "
    "论文题目：永磁同步电机电磁设计与有限元仿真优化 作者姓名：张三 "
    "指导教师：李四 教授 学位授予单位：浙江大学 学科专业：电气工程 "
    "中图分类号：TM351 提交日期：2024年3月 原创性声明 目录 参考文献 作者简历")


def _meta(title: str, authors=None, *, doc_id: str = "probe", **kw) -> dict:
    m = {"id": doc_id, "type": "paper", "title": title,
         "authors": list(authors or []), "year": None, "venue": "", "doi": "",
         "arxiv": "", "pdf": "paper.pdf"}
    m.update(kw)
    return m


@pytest.fixture()
def backfill_lib(settings):
    """tmp 库：2 篇正常标题（conftest）+ 2 篇异常标题（CNKI 编码 / LLMBook 哈希）。

    异常篇的 `meta.json` 里**故意没有** `doc_type/meta_status`（模拟存量 1466 篇），
    其中 CNKI 篇有 PDF（可被索引）+ `authors=["CNKI"]`，用来测回填端到端。
    """
    from zjnote.rag import index

    papers = Path(settings.papers_dir)
    cnki_dir = papers / "unclassified" / "cnki-thesis-probe"
    cnki_dir.mkdir(parents=True, exist_ok=True)
    # 标题用**真库实测的损坏形态**（编码串尾部被截断 + 8 位哈希后缀）
    (cnki_dir / "meta.json").write_text(json.dumps(
        _meta(REAL_BROKEN_TITLE, ["CNKI"], doc_id="cnki-thesis-probe"),
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    make_pdf(["A Dissertation submitted in partial fulfillment of the requirements",
              "for the degree of Master of Science", "Supervisor: Prof. Li"],
             cnki_dir / "paper.pdf")

    book_dir = papers / "unclassified" / "llmbook-probe"
    book_dir.mkdir(parents=True, exist_ok=True)
    (book_dir / "meta.json").write_text(json.dumps(
        _meta("LLMBook-2dffa820", doc_id="llmbook-probe"), ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")
    make_pdf(["THE CHINESE BOOK FOR LARGE LANGUAGE MODELS",
              "Copyright 2023 RUC AI Box. Preface, Contents, References."],
             book_dir / "paper.pdf")

    index.build(settings, rebuild=True, workers=1)
    return settings


def _set_cnki_page(settings, doc_id: str) -> None:
    """把 `page_layout` 第 1 页替换成 CNKI 中文版式（模拟真库已索引的 CNKI 学位论文）。

    为什么要改库而不是造中文 PDF：`conftest.make_pdf` 只支持 latin-1 字体，中文 PDF 造不出来；
    而生产路径里中文元数据本来就是**从 `page_layout` 文本**抽取的（`doctype.layout_text`），
    所以直接替换该页文本等价于真实链路，且不依赖字体/渲染。
    """
    from zjnote.core import store

    lines = [{"n": i, "t": s} for i, s in enumerate(CNKI_PAGE.split(" "))]
    conn = store.connect(settings)
    try:
        conn.execute("INSERT OR REPLACE INTO page_layout(doc_id, page, width, height,"
                     " lines_json, blocks_json, built_at) VALUES(?,?,?,?,?,?,?)",
                     (doc_id, 1, 612.0, 792.0, json.dumps(lines, ensure_ascii=False),
                      "", "2026-12-08T00:00:00"))
        conn.commit()
    finally:
        conn.close()


def _meta_of(settings, doc_id: str) -> dict:
    d, pid = doc_id.split("/", 1)
    return json.loads((Path(settings.papers_dir) / d / pid / "meta.json")
                      .read_text(encoding="utf-8"))


def _row(settings, doc_id: str) -> dict:
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM documents WHERE doc_id=?", (doc_id,)).fetchone()
        return dict(r) if r else {}
    finally:
        conn.close()


def _snapshot(root: Path) -> dict:
    """库根下所有文件的 (size, sha256)；SQLite 的 -wal/-shm 属运行时文件，排除。"""
    out: dict[str, tuple[int, str]] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        name = p.name
        if name.endswith((".sqlite-wal", ".sqlite-shm")):
            continue
        out[str(p.relative_to(root))] = (p.stat().st_size,
                                         hashlib.sha256(p.read_bytes()).hexdigest())
    return out


# ---------------------------------------------------------------------------
# 1. 标题清洗
# ---------------------------------------------------------------------------

def test_clean_title_decodes_utf8_percent_encoding():
    from zjnote.ingest import metadata as md
    got, warns = md.clean_title(PCT_TITLE)
    assert got == CNKI_TITLE, got
    assert warns, "解码发生了就该有告警（用于审计）"
    assert not md.needs_clean(got), "解码后的标题必须已无异常"


def test_clean_title_decodes_gbk_percent_encoding():
    from zjnote.ingest import metadata as md
    got, _ = md.clean_title(GBK_ENCODED)
    assert got == GBK_TITLE, f"GBK 百分号编码解错：{got!r}"


def test_clean_title_truncated_encoding_keeps_prefix_not_garbage():
    """真库形态：编码串尾部被截断（`%E6%AD%A5` 丢了 `5`）。允许多一个字不少一个字地保留
    可解前缀，但**绝不许**把 `%A`/替换符/生僻乱码带进标题。"""
    from zjnote.ingest import metadata as md
    got, warns = md.clean_title(REAL_BROKEN_TITLE)
    assert got == "电动汽车用永磁同", got
    assert "%" not in got and "\ufffd" not in got
    assert any("不完整" in w for w in warns), warns


def test_clean_title_strips_hash_pdf_and_whitespace():
    from zjnote.ingest import metadata as md
    assert md.clean_title("LLMBook-2dffa820")[0] == "LLMBook"
    assert md.clean_title("Some Paper-80cb892e.pdf")[0] == "Some Paper"
    assert md.clean_title("永磁同步电机\u3000电磁设计\n\t优化")[0] == "永磁同步电机 电磁设计 优化"


def test_normal_titles_are_never_touched():
    """红线：只清洗异常标题。这些正常标题必须逐字节原样返回且零告警。"""
    from zjnote.ingest import metadata as md
    for t in ("Load-Balanced MoE Routing for LLM Serving",
              "An AND-type 1T-FeFET Array with Robust Write and Read Operations",
              "永磁同步电机电磁设计与有限元仿真优化",
              "Attention Is All You Need",
              "Efficiency above 100% in Test",
              "Co-Packaged Optics for 51.2T Switches"):
        assert not md.needs_clean(t), f"正常标题被误判异常：{t!r}"
        assert md.clean_title(t) == (t, []), f"正常标题被改动：{t!r}"


# ---------------------------------------------------------------------------
# 2. 作者清洗
# ---------------------------------------------------------------------------

def test_noise_authors_dropped_with_warning():
    from zjnote.ingest import metadata as md
    kept, warns = md.clean_authors(["CNKI"])
    assert kept == [] and warns and "CNKI" in warns[0]
    kept, warns = md.clean_authors(["张三", "CNKI", "www.cnki.net", "万方", "李四", "张三"])
    assert kept == ["张三", "李四"], kept
    assert len(warns) == 3, warns
    assert md.clean_authors([]) == ([], [])
    assert md.clean_authors("A; B")[0] == ["A", "B"]


# ---------------------------------------------------------------------------
# 3. 中文元数据（CNKI/万方）
# ---------------------------------------------------------------------------

def test_cn_meta_extracted_from_cnki_layout():
    from zjnote.ingest import metadata as md
    assert md.looks_cn_thesis(CNKI_PAGE)
    got = md.extract_cn_meta(CNKI_PAGE)
    assert got["school"] == "浙江大学", got
    assert got["degree"] == "硕士"
    assert got["advisor"] == "李四", got        # 职称（教授）必须剥掉
    assert got["author"] == "张三"
    assert got["title"] == "永磁同步电机电磁设计与有限元仿真优化"
    assert got["year"] == 2024
    assert got["subject"] == "TM351"
    assert got["signals"], "每个字段都要有依据"

    upd = md.cn_meta_updates(got, {"title": PCT_TITLE, "authors": []},
                             title_anomalous=True)
    assert upd["publisher"] == "浙江大学"          # 学校 → publisher（task-49 指定字段）
    assert upd["degree"] == "硕士" and upd["advisor"] == "李四"
    assert upd["authors"] == ["张三"] and upd["year"] == 2024


def test_cn_meta_never_overwrites_existing_values():
    """只填空：已有 publisher/degree/advisor/year/authors 一律不动；正常标题不被覆盖。"""
    from zjnote.ingest import metadata as md
    got = md.extract_cn_meta(CNKI_PAGE)
    meta = {"title": "永磁同步电机电磁设计与有限元仿真优化", "authors": ["已有作者"],
            "year": 2020, "publisher": "已有出版社", "degree": "博士"}
    upd = md.cn_meta_updates(got, meta, title_anomalous=False)
    assert "publisher" not in upd and "authors" not in upd and "year" not in upd
    assert "title" not in upd, "正常标题不许被版式标题覆盖"
    assert upd.get("degree") is None, "已有 degree 不该被改写"


def test_cn_meta_does_not_misread_toc_words_as_author():
    """真库 CNKI 目录页有“作者简历”这个词；零分隔的正则会把它抽成作者（实测踩过）。"""
    from zjnote.ingest import metadata as md
    got = md.extract_cn_meta("目录 5.2 研究展望 参考文献 作者简历")
    assert "author" not in got, got
    got2 = md.extract_cn_meta("作者姓名：张三 指导教师：李四 教授")
    assert got2.get("author") == "张三" and got2.get("advisor") == "李四"


def test_cn_meta_gated_to_thesis_layout():
    """书/报告的首 2 页里“2022 年”是正文年份，不是出版年 —— 版式不认就不许抽（防编造）。"""
    from zjnote.ingest import metadata as md
    book_text = ("THE CHINESE BOOK FOR LARGE LANGUAGE MODELS 大语言模型 赵鑫 著 "
                 "前言 2022 年底，ChatGPT 震撼上线，大语言模型技术迅速发展")
    assert not md.looks_cn_thesis(book_text)
    assert not md.extract_cn_meta(book_text).get("year")


# ---------------------------------------------------------------------------
# 4. 入库路径：标题/作者清洗 + unknown 保底全能力
# ---------------------------------------------------------------------------

def _offline(settings) -> None:
    settings.raw.setdefault("ingest", {})["verify"] = False
    settings.raw.setdefault("ingest", {})["crossref"] = False


def test_import_cleans_encoded_title_and_noise_authors(settings, tmp_path):
    from zjnote.ingest.import_ import import_pdf

    _offline(settings)
    pdf = make_pdf([
        "Co-Packaged Optics Engine for 51.2T Switches",
        "Wei Chen, Li Zhang",
        "Abstract: We demonstrate a co-packaged optics engine with 35 percent lower power.",
        "References [1] Smith et al. 2020.",
    ], tmp_path / "encoded-title.pdf")
    out = import_pdf(settings, pdf, domain="optical-interconnect", note="none",
                     translate=False, propose=False,
                     title_hint=PCT_TITLE + "-80cb892e", authors_hint=["CNKI"])
    assert out["ok"] is True, out
    meta = _meta_of(settings, out["doc_id"])
    assert meta["title"] == CNKI_TITLE, meta["title"]
    assert meta["authors"] == [], "噪声作者必须置空（不许猜）"
    assert meta["type"] == "paper", "历史字段 type 语义不许变"
    assert any("标题" in w for w in out["warnings"]), out["warnings"]
    assert any("作者清洗" in w for w in out["warnings"]), out["warnings"]
    assert meta["doc_type"] in ("paper", "unknown")
    assert meta["meta_status"] == "pending", "缺作者 ⇒ meta 不完整 ⇒ pending"


def _unstructured_pdf(tmp_path: Path) -> Path:
    """无 arXiv/DOI、无摘要段/参考文献的杂项 PDF（判定器必须落 unknown，不许猜 paper）。"""
    return make_pdf([
        "Quarterly Miscellany of a Small Working Group",
        "Notes without any recognizable scholarly structure",
        "Some remarks and a list of unrelated observations about the weather",
    ], tmp_path / "unstructured.pdf")


def test_unknown_doc_has_full_capability(settings, tmp_path, monkeypatch):
    """`doc_type=unknown` **不是失败态**：索引/检索/阅读/翻译/笔记全都要能干。"""
    from zjnote.ingest.import_ import import_pdf
    from zjnote.rag import retrieve

    _offline(settings)
    out = import_pdf(settings, _unstructured_pdf(tmp_path), domain="unclassified",
                     note="none", translate=False, propose=False)
    assert out["ok"] is True, out
    doc_id = out["doc_id"]
    meta = _meta_of(settings, doc_id)
    assert meta["doc_type"] == "unknown", meta.get("doc_type")
    assert meta["meta_status"] == "pending"
    row = _row(settings, doc_id)
    assert (row.get("doc_type"), row.get("meta_status")) == ("unknown", "pending")

    # ① 索引：documents 行 + chunks + page_layout 都在
    conn = sqlite3.connect(str(settings.db_path))
    try:
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?",
                                (doc_id,)).fetchone()[0]
        n_pages = conn.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                               (doc_id,)).fetchone()[0]
    finally:
        conn.close()
    assert n_chunks > 0 and n_pages > 0

    # ② 检索：正文词能命中（检索不按 doc_type 过滤）
    hits = retrieve.search(settings, "Quarterly Miscellany")
    assert any(h["doc_id"] == doc_id for h in hits), hits

    # ③ 阅读：版面块可读（write=False：只算不落盘，避免测试写缓存）
    from zjnote.reading import layout
    pb = layout.page_blocks(settings, doc_id, 1, write=False)
    assert pb["blocks"] and any((b.get("text") or "").strip() for b in pb["blocks"])

    # ④ 翻译：unknown 照样能翻（FakeLLM，不联网）
    from zjnote.reading import translate as tr
    settings.translate["doc_terms"] = False
    fake = FakeLLM({"translate": "中文译文"})
    tr_res = tr.translate_page(settings, fake, doc_id, 1, terms_wait=False)
    assert tr_res["blocks"] and all(b.get("target") for b in tr_res["blocks"]
                                    if not b.get("skipped"))

    # ⑤ 笔记：unknown 照样能生成精读笔记（LLM/预算用假件）
    from zjnote.ingest import notes_gen
    from zjnote.llm import budget

    class _CtxLLM(FakeLLM):
        def __init__(self, settings=None, **kw):
            super().__init__({"notes_gen": "## TL;DR\n元数据待补但文献可用。"})

    monkeypatch.setattr("zjnote.llm.client.LLM", _CtxLLM)
    monkeypatch.setattr(budget, "require", lambda s, c: None)
    r = notes_gen.generate_note(settings, doc_id, force=True, index=False)
    assert r["status"] == "written", r
    d, pid = doc_id.split("/", 1)
    assert (Path(settings.papers_dir) / d / pid / "note.md").is_file()


def test_import_backs_up_corrupt_meta_and_warns(settings, tmp_path):
    """MC01-H7：`meta.json` 损坏不许静默重建（必须备份 + 可见 warning）。"""
    from zjnote.ingest.import_ import import_pdf

    _offline(settings)
    pdf = make_pdf(["A Reliable Paper on Something", "Some One",
                    "Abstract: We study something. References"], tmp_path / "corrupt.pdf")
    first = import_pdf(settings, pdf, domain="model-perf", note="none",
                       translate=False, propose=False)
    assert first["ok"] is True, first
    d, pid = first["doc_id"].split("/", 1)
    pdir = Path(settings.papers_dir) / d / pid
    (pdir / "meta.json").write_text("{ this is not json", encoding="utf-8")

    second = import_pdf(settings, pdf, domain="model-perf", note="none",
                        translate=False, propose=False)
    assert second["doc_id"] == first["doc_id"], "同一 PDF 重导必须落到同一篇（不造第二份）"
    assert list(pdir.glob("meta.json.corrupt-*")), "损坏的 meta.json 必须被备份"
    assert any("meta.json 损坏" in w for w in second["warnings"]), second["warnings"]
    meta = _meta_of(settings, first["doc_id"])
    assert meta.get("meta_rebuilt") is True


# ---------------------------------------------------------------------------
# 5. 受控回填（dry-run / apply / 审计）
# ---------------------------------------------------------------------------

CNKI_DOC = "unclassified/cnki-thesis-probe"
BOOK_DOC = "unclassified/llmbook-probe"


def test_backfill_dry_run_writes_zero_bytes(backfill_lib):
    from zjnote.ingest import metadata as md

    s = backfill_lib
    before = _snapshot(Path(s.library_root))
    r = md.backfill(s, apply=False)
    assert r["mode"] == "dry-run"
    assert r["changed"] >= 2, r
    assert r["audit"] == "", "dry-run 不许产生审计文件"
    after = _snapshot(Path(s.library_root))
    assert after == before, "dry-run 改了文件（必须 0 字节写出）"
    assert not (Path(s.data_dir) / "audit").exists() or \
        not list((Path(s.data_dir) / "audit").glob("meta-backfill-*.jsonl"))
    # 计划内容正确（与 apply 共用同一份计划）
    samples = {x["doc_id"]: x for x in r["samples"]}
    assert samples[CNKI_DOC]["after"]["doc_type"] == "thesis"
    assert samples[CNKI_DOC]["after"]["title"] == "电动汽车用永磁同"


def test_backfill_dry_run_reports_cn_meta_from_indexed_page(backfill_lib):
    """CNKI 中文元数据走**生产链路**（page_layout → layout_text → 版式抽取）。"""
    from zjnote.ingest import metadata as md

    s = backfill_lib
    _set_cnki_page(s, CNKI_DOC)
    r = md.backfill(s, apply=False, only_doc=CNKI_DOC)
    sample = r["samples"][0]
    for key, want in (("doc_type", "thesis"), ("publisher", "浙江大学"),
                      ("degree", "硕士"), ("authors", ["张三"]),
                      ("meta_status", "pending")):
        assert sample["after"][key] == want, (key, sample["after"])
    assert sample["after"]["advisor"] == "李四", "指导教师字段必须抽到"


def test_backfill_apply_writes_tmp_and_audit(backfill_lib):
    from zjnote.ingest import metadata as md

    s = backfill_lib
    _set_cnki_page(s, CNKI_DOC)
    r = md.backfill(s, apply=True)
    assert r["ok"] is True, r
    assert r["applied"] == r["changed"] >= 2

    # ① 目标文档：meta.json 写盘（清洗标题 + 类型 + 中文元数据）
    cnki = _meta_of(s, CNKI_DOC)
    assert cnki["title"] == "电动汽车用永磁同"
    assert cnki["doc_type"] == "thesis" and cnki["meta_status"] == "pending", cnki
    assert cnki["authors"] == ["张三"], "页首有『作者姓名：张三』就该补上（只吃标签）"
    assert cnki["publisher"] == "浙江大学" and cnki["degree"] == "硕士"
    assert cnki["type"] == "paper", "回填不许改历史字段 type"

    # ② DB 行同步（文献池/引用读这张表）
    row = _row(s, CNKI_DOC)
    assert (row["doc_type"], row["meta_status"]) == ("thesis", "pending")
    assert row["title"] == "电动汽车用永磁同"

    # ③ 审计落盘且 before/after 可查
    audit = Path(r["audit"])
    assert audit.is_file() and audit.name.startswith("meta-backfill-")
    assert str(Path(s.data_dir) / "audit") in str(audit)
    recs = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(recs) == r["changed"]
    rec = next(x for x in recs if x["doc_id"] == CNKI_DOC)
    assert rec["before"]["doc_type"] is None and rec["after"]["doc_type"] == "thesis"
    assert rec["before"]["title"].startswith("%E7") and rec["after"]["title"] == "电动汽车用永磁同"
    assert rec["warnings"], "清洗告警必须进审计"

    # ④ 幂等：再 apply 一次 0 改动、不再产生新审计文件
    n_audit = len(list((Path(s.data_dir) / "audit").glob("meta-backfill-*.jsonl")))
    r2 = md.backfill(s, apply=True)
    assert r2["changed"] == 0, r2
    assert len(list((Path(s.data_dir) / "audit").glob("meta-backfill-*.jsonl"))) == n_audit


def test_backfill_apply_scoped_to_one_doc(backfill_lib):
    """`--doc` 只改这一篇；其它文档的 meta.json 与 DB 行一个字节都不动。"""
    from zjnote.ingest import metadata as md

    s = backfill_lib
    before_book_meta = _meta_of(s, BOOK_DOC)
    r = md.backfill(s, apply=True, only_doc=CNKI_DOC)
    assert r["changed"] == 1 and r["applied"] == 1, r
    assert _meta_of(s, BOOK_DOC) == before_book_meta
    assert _row(s, BOOK_DOC)["doc_type"] is None, "非目标文档的 DB 列不许被动"


def test_backfill_apply_aborts_when_audit_unwritable(backfill_lib, tmp_path):
    """审计打不开 ⇒ 整批中止、一个字都不改（红线：审计必须落盘）。"""
    from zjnote.ingest import metadata as md

    s = backfill_lib
    before = _snapshot(Path(s.library_root))
    blocker = tmp_path / "blocked"
    blocker.write_text("x", encoding="utf-8")
    r = md.backfill(s, apply=True, audit_dir=blocker / "audit")
    assert r["ok"] is False and not r["applied"], r
    assert _snapshot(Path(s.library_root)) == before, "审计失败后仍改了文件"


def test_backfill_positive_optimization_old_fields_unchanged(backfill_lib):
    """正优化：回填**只加** doc_type/meta_status，旧读取字段逐字段一致。"""
    from zjnote.ingest import metadata as md

    s = backfill_lib
    docs = ["optical-interconnect/2024-chen-cpo-engine", "model-perf/2025-wang-moe-routing"]
    keys = ("doc_id", "domain", "paper_id", "title", "authors_json", "year", "venue",
            "doi", "arxiv", "bibkey", "status", "tags_json", "added", "has_pdf", "has_note")
    before = {d: {k: _row(s, d).get(k) for k in keys} for d in docs}
    r = md.backfill(s, apply=True)
    assert r["ok"] is True and r["applied"] >= 2, r
    for d in docs:
        after = {k: _row(s, d).get(k) for k in keys}
        assert after == before[d], f"{d} 的旧读取字段被回填改了：{after} != {before[d]}"
        row = _row(s, d)
        assert row["doc_type"] and row["meta_status"], "新字段必须补上"
    # 正常标题一字不改
    assert _meta_of(s, docs[0])["title"] == "Co-Packaged Optics Engine for 51.2T Switches"


# ---------------------------------------------------------------------------
# 6. Zotero 路径也要写 doc_type（B2-02 残余①）
# ---------------------------------------------------------------------------

def test_zotero_import_writes_doc_type(settings):
    from zjnote.ingest import zotero

    csl = json.dumps([
        {"id": "z1", "type": "thesis", "title": "硅光收发机研究",
         "author": [{"family": "王", "given": "五"}], "issued": {"date-parts": [[2024]]},
         "publisher": "浙江大学", "URL": ""},
        {"id": "z2", "type": "article-journal", "title": "Co-Packaged Optics Survey",
         "author": [{"family": "Chen", "given": "Wei"}], "issued": {"date-parts": [[2023]]},
         "DOI": "10.1000/xyz"},
    ], ensure_ascii=False)
    r = zotero.import_records(settings, zotero.parse_csl_json(csl), domain="unclassified")
    assert r["imported"] == 2, r
    metas = {}
    for did in r["doc_ids"]:
        d, pid = did.split("/", 1)
        metas[did] = json.loads((Path(settings.papers_dir) / d / pid / "meta.json")
                                .read_text(encoding="utf-8"))
    by_title = {m["title"]: m for m in metas.values()}
    assert by_title["硅光收发机研究"]["doc_type"] == "thesis"
    assert by_title["硅光收发机研究"]["meta_status"] == "confirmed"
    assert by_title["Co-Packaged Optics Survey"]["doc_type"] == "paper"

    # BibTeX 路径：@phdthesis → thesis；认不出的条目 → unknown + pending
    bib = ("@phdthesis{k1, title={Silicon Photonic Transceiver Research}, author={Li Si},"
           " year={2022}, school={Fudan University}}\n"
           "@misc{k2, title={Untyped Misc Document}, author={}, year={}}")
    r2 = zotero.import_records(settings, zotero.parse_bibtex(bib), domain="unclassified")
    assert r2["imported"] == 2, r2
    for did in r2["doc_ids"]:
        d, pid = did.split("/", 1)
        m = json.loads((Path(settings.papers_dir) / d / pid / "meta.json")
                       .read_text(encoding="utf-8"))
        if m["title"] == "Silicon Photonic Transceiver Research":
            assert m["doc_type"] == "thesis"
        else:
            assert m["doc_type"] == "unknown" and m["meta_status"] == "pending"
