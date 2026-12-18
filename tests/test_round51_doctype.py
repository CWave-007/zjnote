"""第四十九轮 / B2-01 + B2-02：`doc_type` 迁移 + 文档类型判定器。

task-47 的验收四件事，本文件逐条钉住：

1. **12 个夹具 ≥10/12 分类正确**（3 论文 / 3 学位论文 / 2 专著 / 2 报告 / 1 幻灯片 / 1 unknown）；
2. **迁移幂等 + 存量不回填**：只加 `documents.doc_type` / `documents.meta_status` 两列，
   老库升级后既有行两列为 NULL，重复 `store.migrate` 零副作用，旧列逐字段不变；
3. **meta 写入正确**：新入库的 `meta.json` 同时有历史字段 `type="paper"` 与新字段
   `doc_type`/`meta_status`，`documents` 两列同步；
4. **旧读取路径不受影响（逐字段对照）**：`/api/v1/papers` 列表、`ask()` 证据、`ref.bib`
   与旧文档的 `meta.json` 字节在"新导入 1 篇论文"前后完全一致（只多一条新文档）。

全部离线（`ingest.verify/crossref` 关掉、LLM 用 `FakeLLM`）、只写 tmp 库，不碰真库。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from conftest import FakeLLM, make_pdf

# ---------------------------------------------------------------------------
# 12 个分类夹具
# ---------------------------------------------------------------------------
# 每个夹具都是（meta, 首页文本, 页数[, pdf_stats]）—— 与生产入口同一形状：
# `doctype.detect(meta, pdf_path, text_hint, pages=..., pdf_stats=...)`。

pct_title = ("%E7%94%B5%E5%8A%A8%E6%B1%BD%E8%BD%A6%E7%94%A8%E6%B0%B8%E7%A3%81%E5%90%8C"
             "%E6%AD%A5%E7%94%B5%E6%9C%BA%E7%94%B5%E7%A3%81%E8%AE%BE%E8%AE%A1")
CNKI_THESIS_TEXT = (
    "浙江大学硕士学位论文 永磁同步电机电磁设计与有限元仿真优化 "
    "指导教师：张三 教授 学位授予单位：浙江大学 中图分类号：TM351 学科专业：电气工程 "
    "目录 参考文献 作者简历")
LLMBOOK_TEXT = ("THE CHINESE BOOK FOR LARGE LANGUAGE MODELS 大语言模型 赵鑫 李军毅 周昆 唐天一 文继荣 著 "
                "Copyright © RUC AI Box 前言 大语言模型技术并不是一蹴而就的")

FIXTURES = [
    # --- 3 论文 ---
    {"id": "paper-arxiv", "expect": "paper",
     "meta": {"title": "Load-Balanced MoE Routing for LLM Serving", "arxiv": "2501.00001"},
     "text": "Abstract: We reduce expert load imbalance below 3 percent. References",
     "pages": 12},
    {"id": "paper-doi", "expect": "paper",
     "meta": {"title": "Co-Packaged Optics Engine for 51.2T Switches", "doi": "10.1364/OE.2024.123456",
              "venue": "Optics Express"},
     "text": "Abstract: We demonstrate a co-packaged optics engine with 35 percent lower power.",
     "pages": 8},
    {"id": "paper-no-id", "expect": "paper",
     "meta": {"title": "Sparse Attention Patterns in Long Context Transformers"},
     "text": "Abstract: We study sparse attention patterns. References [1] Smith et al.",
     "pages": 9},
    # --- 3 学位论文 ---
    {"id": "thesis-cn", "expect": "thesis",
     "meta": {"title": "永磁同步电机电磁设计与有限元仿真优化", "authors": ["CNKI"]},
     "text": CNKI_THESIS_TEXT, "pages": 88},
    {"id": "thesis-cn-encoded", "expect": "thesis",
     "meta": {"title": pct_title, "authors": ["CNKI"]},
     "text": CNKI_THESIS_TEXT, "pages": 88},
    {"id": "thesis-en", "expect": "thesis",
     "meta": {"title": "Studies on Silicon Photonic Transceivers"},
     "text": ("A Dissertation submitted in partial fulfillment of the requirements for the degree of "
              "Doctor of Philosophy. Supervisor: Prof. J. Smith. Graduate School of Engineering."),
     "pages": 120},
    # --- 2 专著 ---
    {"id": "book-isbn", "expect": "book",
     "meta": {"title": "Digital Signal Processing: Principles and Applications"},
     "text": ("ISBN 978-7-115-12345-6 出版社：人民邮电出版社 第 1 章 绪论 Chapter 1 Introduction"),
     "pages": 220},
    {"id": "book-long", "expect": "book",
     "meta": {"title": "大语言模型"},
     "text": LLMBOOK_TEXT, "pages": 391},
    # --- 2 报告 ---
    {"id": "report-cn", "expect": "report",
     "meta": {"title": "UPN512技术架构白皮书v1.0"},
     "text": "本白皮书介绍 UPN512 超节点互连的技术架构与部署建议。", "pages": 45},
    {"id": "report-en", "expect": "report",
     "meta": {"title": "Marco-Voice Technical Report"},
     "text": "This report describes the Marco-Voice system, its data and evaluation protocol.",
     "pages": 30},
    # --- 1 幻灯片 ---
    {"id": "slides", "expect": "slides",
     "meta": {"title": "Scaling Laws Tutorial"},
     "text": "Slide 1 Overview Slide 2 Data Slide 3 Compute",
     "pages": 24,
     "pdf_stats": {"pages": 24, "landscape_ratio": 0.96, "avg_chars": 60}},
    # --- 1 unknown ---
    {"id": "unknown", "expect": "unknown",
     "meta": {"title": ""},
     "text": "Some random notes without any recognizable structure. 1234", "pages": 3},
]


def _detect(case, **kw):
    from zjnote.ingest import doctype as dt
    return dt.detect(case["meta"], kw.pop("pdf_path", None), case["text"],
                     pages=case["pages"], pdf_stats=case.get("pdf_stats"), probe=False, **kw)


def test_fixture_accuracy_at_least_10_of_12():
    """验收硬指标：12 个夹具分类正确 ≥10 个（当前实现 12/12）。"""
    wrong = []
    for c in FIXTURES:
        got = _detect(c)["doc_type"]
        if got != c["expect"]:
            wrong.append((c["id"], c["expect"], got))
    assert len(FIXTURES) == 12, "夹具必须恰好 12 个（task-47 验收口径）"
    assert len(wrong) <= 2, f"分类正确数 <10/12：错 {len(wrong)} 个 {wrong}"
    assert wrong == [], f"当前实现应 12/12 全对，错：{wrong}"


def test_key_categories_are_precise():
    """逐条钉关键类别（比"≥10"更严的定点断言，防止被 average 掩盖）。"""
    got = {c["id"]: _detect(c) for c in FIXTURES}
    assert got["paper-arxiv"]["doc_type"] == "paper" and got["paper-arxiv"]["confidence"] >= 0.9
    assert got["thesis-cn"]["doc_type"] == "thesis" and got["thesis-cn"]["confidence"] >= 0.9
    assert got["thesis-cn-encoded"]["doc_type"] == "thesis", "百分号编码标题必须仍判出学位论文"
    assert got["thesis-en"]["doc_type"] == "thesis"
    assert got["book-isbn"]["doc_type"] == "book" and got["book-isbn"]["confidence"] >= 0.85
    assert got["report-cn"]["doc_type"] == "report"
    assert got["slides"]["doc_type"] == "slides"
    assert got["unknown"]["doc_type"] == "unknown" and got["unknown"]["confidence"] <= 0.3
    # 每个结果都必须带可审计的 signals
    for cid, res in got.items():
        assert res["signals"], f"{cid} 必须给出 signals"


def test_detect_is_deterministic_pure():
    """同输入两次调用必须逐字段相同（纯函数；回归"类型随运行漂移"）。"""
    for c in FIXTURES:
        a, b = _detect(c), _detect(c)
        assert a == b, c["id"]


def test_llm_is_off_by_default():
    """默认关：即使传了 llm，规则能判时**一次模型调用都不许有**。"""
    fake = FakeLLM({})
    for c in FIXTURES:
        if c["id"] == "unknown":
            continue
        _detect(c, llm=fake)
    assert fake.calls == [], f"默认路径不许调用模型：{fake.calls}"


def test_llm_optional_when_explicitly_enabled():
    """显式 `use_llm=True` 时才兜底；结果结构合法且可审计。"""
    fake = FakeLLM({"doctype": json.dumps({"doc_type": "thesis", "confidence": 0.66})})
    from zjnote.ingest import doctype as dt
    case = next(c for c in FIXTURES if c["id"] == "unknown")
    res = dt.detect(case["meta"], None, case["text"], pages=case["pages"],
                    probe=False, use_llm=True, llm=fake)
    assert res["doc_type"] == "thesis" and res["source"] == "llm"
    assert len(fake.calls) == 1


def test_encoding_anomaly_uses_bounded_pdf_fallback(tmp_path):
    """标题百分号编码 + 无首页文本 ⇒ 必须读 PDF 元数据/首页把类型捞回来（不是直接 unknown）。"""
    from zjnote.ingest import doctype as dt
    pdf = make_pdf(["A Dissertation submitted in partial fulfillment of the requirements",
                    "for the degree of Master of Science",
                    "Supervisor: Prof. Li", "Graduate School of Engineering"], tmp_path / "t.pdf")
    res = dt.detect({"title": pct_title, "authors": ["CNKI"]}, pdf, "", pages=88)
    assert res["doc_type"] == "thesis", res
    assert any("pdf:首页文本兜底" in s for s in res["signals"])
    # probe=False 时零 I/O（批量抽检用这条保证）
    res2 = dt.detect({"title": pct_title, "authors": ["CNKI"]}, pdf, "", pages=88, probe=False)
    assert res2["doc_type"] == "unknown"


def test_meta_status_mapping():
    from zjnote.ingest import doctype as dt
    assert dt.meta_status("paper") == "confirmed"
    assert dt.meta_status("paper", meta_incomplete=True) == "pending"
    assert dt.meta_status("thesis") == "confirmed"
    assert dt.meta_status("unknown") == "pending"
    assert dt.meta_status("") == "pending"


def test_doctype_decoupled_from_classify():
    """与学科分类解耦：两个模块互不 import（防止有人把 doc_type 塞进 domain 判定）。"""
    root = Path(__file__).resolve().parents[1]
    doctype_src = (root / "zjnote" / "ingest" / "doctype.py").read_text(encoding="utf-8")
    classify_src = (root / "zjnote" / "ingest" / "classify.py").read_text(encoding="utf-8")
    assert "ingest import classify" not in doctype_src
    assert "import doctype" not in classify_src
    assert "doc_type" not in classify_src, "classify（方向）不许参与 doc_type 判定"


# ---------------------------------------------------------------------------
# 迁移：幂等 + 只加列 + 存量不回填
# ---------------------------------------------------------------------------

DOC = "model-perf/legacy-paper"
LEGACY_ROW = {"doc_id": DOC, "domain": "model-perf", "paper_id": "legacy-paper",
              "title": "Legacy Paper", "authors_json": '["A. Author"]', "year": 2020,
              "venue": "arXiv", "doi": "", "arxiv": "2001.00001", "bibkey": "legacy",
              "status": "read", "tags_json": "[]", "added": "2026-01-01",
              "has_pdf": 1, "has_note": 0,
              "meta_json": json.dumps({"title": "Legacy Paper", "type": "paper"}),
              "pdf_path": "", "note_path": "", "updated_at": "2026-01-01T00:00:00"}


def _old_db(tmp_path: Path) -> sqlite3.Connection:
    """造一个 v1.46.0 形状的老库（0001–0017 已应用、没有 0018）。"""
    from zjnote.core.store import MIGRATIONS_DIR
    conn = sqlite3.connect(str(tmp_path / "old.sqlite"))
    conn.row_factory = sqlite3.Row
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = int(f.name.split("_", 1)[0])
        if version >= 18:
            continue
        conn.executescript(f.read_text(encoding="utf-8"))
        conn.execute("INSERT OR REPLACE INTO schema_migrations(version,name,applied_at)"
                     " VALUES(?,?,?)", (version, f.name, "2026-01-01T00:00:00"))
    conn.execute("INSERT INTO documents(doc_id,domain,paper_id,title,authors_json,year,venue,"
                 "doi,arxiv,bibkey,status,tags_json,added,has_pdf,has_note,meta_json,"
                 "pdf_path,note_path,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 tuple(LEGACY_ROW.values()))
    conn.commit()
    return conn


def test_migration_idempotent_only_adds_columns_and_never_backfills(settings, tmp_path):
    from zjnote.core import store
    conn = _old_db(tmp_path)
    try:
        before_cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)")]
        before = dict(conn.execute("SELECT * FROM documents WHERE doc_id=?", (DOC,)).fetchone())
        assert "doc_type" not in before_cols and "meta_status" not in before_cols

        applied1 = store.migrate(settings, conn)
        # 迁移清单**不写死**（后续轮次会继续加迁移，例如 B1-10 的
        # `0019_jobs_updated_at.sql`；写死清单会让别的任务的合法迁移把本用例弄红）。
        # 这里只钉"0018 确实被执行"，幂等性由下面的 `applied2 == []` 保证。
        assert "0018_doc_type.sql" in applied1, applied1

        after = dict(conn.execute("SELECT * FROM documents WHERE doc_id=?", (DOC,)).fetchone())
        # ① 只加列：旧列**逐字段不变**
        for k, v in before.items():
            assert after[k] == v, f"迁移改了旧列 {k}: {v!r} -> {after[k]!r}"
        assert set(after) == set(before) | {"doc_type", "meta_status"}
        # ② 存量不回填：doc_type/meta_status 必须是 NULL
        assert after["doc_type"] is None and after["meta_status"] is None
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE doc_type IS NOT NULL"
                            ).fetchone()[0] == 0
        # ③ 幂等：再跑一次零迁移、零改动
        applied2 = store.migrate(settings, conn)
        assert applied2 == []
        after2 = dict(conn.execute("SELECT * FROM documents WHERE doc_id=?", (DOC,)).fetchone())
        assert after2 == after
    finally:
        conn.close()


def test_upsert_document_row_falls_back_on_old_db(tmp_path):
    """没有 doc_type 列的老库也必须能写 documents 行（否则整库 build 会 `no such column` 硬失败）。"""
    import sqlite3

    from zjnote.rag.index import _DOC_UPSERT_COLS, _upsert_document_row
    conn = sqlite3.connect(str(tmp_path / "old.sqlite"))
    conn.execute("CREATE TABLE documents(doc_id TEXT PRIMARY KEY, domain TEXT NOT NULL,"
                 " paper_id TEXT NOT NULL, fingerprint TEXT, source_mode TEXT, native_ref TEXT,"
                 " title TEXT, authors_json TEXT, year INTEGER, venue TEXT, doi TEXT,"
                 " arxiv TEXT, bibkey TEXT, status TEXT, tags_json TEXT, added TEXT,"
                 " has_pdf INTEGER, has_note INTEGER, meta_json TEXT, pdf_path TEXT,"
                 " note_path TEXT, updated_at TEXT)")
    base = ("d/x", "d", "x", None, "native", "", "T", "[]", 2020, "", "", "", "k", "",
            "[]", "", 0, 0, "{}", "", "", "now")
    assert len(base) == len(_DOC_UPSERT_COLS.split(","))
    _upsert_document_row(conn, base, {"doc_type": "paper", "meta_status": "confirmed"})
    assert conn.execute("SELECT doc_id FROM documents").fetchone()[0] == "d/x"
    conn.close()


def test_rebuild_keeps_doc_type_columns_and_restores_values(settings):
    """`index build --rebuild`（也是 `make index-rebuild`）不许把新列/新值弄丢。

    为什么这条必须有：`store.drop_rebuildable()` 会 **DROP documents 再按硬编码 DDL 重建**，
    而 `schema_migrations` 不清理 ⇒ 0018 迁移不会重跑。旧 DDL 里没有 doc_type/meta_status，
    重建后列会**永久消失**（B2-03 回填后就是存量类型数据丢失）。本测试钉两件事：
      ① 重建后列仍在（DDL 已同步 + `REQUIRED_COLUMNS` 第二道保险）；
      ② 重建后值从 `meta.json` 恢复（`build()` 的 INSERT 必须带这两列）。
    """
    from zjnote.core import store
    from zjnote.rag import index

    did = "model-perf/rebuild-probe"
    pdir = Path(settings.papers_dir) / "model-perf" / "rebuild-probe"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "meta.json").write_text(json.dumps({
        "id": "rebuild-probe", "type": "paper", "doc_type": "thesis",
        "meta_status": "pending",
        "title": "Rebuild Probe: A Doctoral Dissertation on Silicon Photonics",
        "authors": ["A. Author"],
    }, ensure_ascii=False), encoding="utf-8")

    # ① 单篇刷行：值确实落库
    conn = store.connect(settings)
    try:
        store.migrate(settings, conn)
        assert index.ensure_document_row(settings, did, conn=conn) is True
        row = conn.execute("SELECT doc_type, meta_status FROM documents WHERE doc_id=?",
                           (did,)).fetchone()
        assert tuple(row) == ("thesis", "pending"), dict(row)
    finally:
        conn.close()

    # ② 生产 rebuild 路径：DROP+重建 documents → 列必须在、值必须回来
    stats = index.build(settings, rebuild=True, workers=1, with_pdf=False)
    assert stats["documents"] >= 1
    conn = store.connect(settings)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)")]
        assert "doc_type" in cols and "meta_status" in cols, f"rebuild 丢列：{cols}"
        row = conn.execute("SELECT doc_type, meta_status FROM documents WHERE doc_id=?",
                           (did,)).fetchone()
        assert row is not None and tuple(row) == ("thesis", "pending"), "rebuild 后值必须从 meta.json 恢复"
        # 老文档（meta 里没有 doc_type）重建后仍必须是 NULL（不回填）
        old = conn.execute("SELECT doc_type FROM documents WHERE doc_id=?",
                           ("model-perf/2025-wang-moe-routing",)).fetchone()
        assert old is not None and old["doc_type"] is None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 入库：meta 同时有 type 与 doc_type；旧读取路径逐字段对照
# ---------------------------------------------------------------------------

def _offline(settings) -> None:
    """导入主路径纯离线（不核验 Crossref/arXiv、不补全文献信息）。"""
    settings.raw.setdefault("ingest", {})["verify"] = False
    settings.raw.setdefault("ingest", {})["crossref"] = False


def _new_pdf(tmp_path: Path) -> Path:
    return make_pdf([
        "Permafrost Thaw Carbon Emissions in Boreal Catchments",
        "Y. Zhang, L. Wang",
        "Abstract: We quantify permafrost thaw carbon emissions across boreal catchments.",
        "References [1] Smith et al. 2020.",
    ], tmp_path / "new-paper.pdf")


def _papers(client) -> dict:
    resp = client.get("/api/v1/papers", params={"per": 200})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    items = data.get("items") if isinstance(data, dict) else data
    assert isinstance(items, list) and items, data
    return {it["doc_id"]: it for it in items}


def _ask_evidence(settings, question: str) -> dict:
    from zjnote.rag import answer as answer_mod
    fake = FakeLLM({
        "query_rewrite": json.dumps({"queries": [question], "keywords": ["cpo"]}),
        "rerank": json.dumps({"scores": []}),
        "ask": json.dumps({"claims": [], "unanswered": "", "confidence": "low"}),
    })
    ans = answer_mod.ask(settings, question, limit=5, llm=fake)
    return {"queries": list(ans.queries),
            "evidence": [(e.get("doc_id"), e.get("page"), e.get("chunk_id"))
                         for e in (ans.evidence or [])],
            "refused": bool(ans.refused),
            "unanswered": ans.unanswered or ""}


def test_import_writes_doc_type_and_keeps_legacy_type(settings, tmp_path):
    """B2-01：新入库 meta 同时写 `type`（历史兼容，仍 "paper"）与 `doc_type`/`meta_status`。"""
    from zjnote.ingest.import_ import import_pdf
    _offline(settings)
    out = import_pdf(settings, _new_pdf(tmp_path), domain="ml.training", note="none",
                     translate=False, propose=False,
                     title_hint="Permafrost Thaw Carbon Emissions in Boreal Catchments",
                     authors_hint=["Y. Zhang", "L. Wang"])
    assert out["ok"] is True, out
    d, pid = out["doc_id"].split("/", 1)
    meta = json.loads((Path(settings.papers_dir) / d / pid / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta["type"] == "paper", "历史字段 type 的语义不许变（仍 paper）"
    assert meta["doc_type"] == "paper", meta
    assert meta["meta_status"] == "confirmed", meta
    # DB 两列同步（只写这一篇）
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT doc_type, meta_status FROM documents WHERE doc_id=?",
                           (out["doc_id"],)).fetchone()
        assert dict(row) == {"doc_type": "paper", "meta_status": "confirmed"}
    finally:
        conn.close()


def test_positive_optimization_old_read_paths_unchanged(indexed, tmp_path):
    """正优化（功能不损失）：新导入 1 篇论文前后，旧文档的 papers 列表 / ask 证据 / ref.bib /
    meta.json 字节**逐字段一致**；新文档只是多了一条数据，没有改变任何旧读取路径的形状。"""
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app
    from zjnote.core import cite
    from zjnote.ingest.import_ import import_pdf

    settings, _ = indexed
    _offline(settings)
    app = create_app(settings, readonly=True)
    with TestClient(app) as client:
        papers_before = _papers(client)
    old_ids = sorted(papers_before)
    assert len(old_ids) >= 2, old_ids
    keys_before = {did: set(papers_before[did]) for did in old_ids}
    ask_before = _ask_evidence(settings, "What power saving does the co-packaged optics engine achieve?")
    bib_before = {did: cite.render_one(settings, did, "bibtex") for did in old_ids}
    meta_sha_before = {}
    for did in old_ids:
        d, pid = did.split("/", 1)
        p = Path(settings.papers_dir) / d / pid / "meta.json"
        meta_sha_before[did] = hashlib.sha256(p.read_bytes()).hexdigest()

    # 新导入 1 篇**内容无关**的论文（不改变旧文档的检索命中）
    out = import_pdf(settings, _new_pdf(tmp_path), domain="ml.training", note="none",
                     translate=False, propose=False,
                     title_hint="Permafrost Thaw Carbon Emissions in Boreal Catchments",
                     authors_hint=["Y. Zhang", "L. Wang"])
    assert out["ok"] is True, out
    new_id = out["doc_id"]
    assert new_id not in old_ids

    with TestClient(app) as client:
        papers_after = _papers(client)
    # ① 旧文档条目**逐字段**不变（含键集合与每个值）
    for did in old_ids:
        assert did in papers_after, f"旧文档从列表消失：{did}"
        assert set(papers_after[did]) == keys_before[did], "papers 列表字段集合变了"
        assert papers_after[did] == papers_before[did], f"papers 列表条目被改动：{did}"
    # ② 新文档的列表条目**形状与旧文档一致**（旧读路径不因新字段变形）
    assert set(papers_after[new_id]) == keys_before[old_ids[0]], "新文档的列表字段集合不同"
    # ③ ask 证据逐条一致
    ask_after = _ask_evidence(settings, "What power saving does the co-packaged optics engine achieve?")
    assert ask_after == ask_before, f"ask 读取路径变了：{ask_before} -> {ask_after}"
    # ④ ref.bib 逐字节一致
    assert {did: cite.render_one(settings, did, "bibtex") for did in old_ids} == bib_before
    # ⑤ 旧文档 meta.json 字节未被动过（新导入只写自己那篇）
    for did in old_ids:
        d, pid = did.split("/", 1)
        p = Path(settings.papers_dir) / d / pid / "meta.json"
        assert hashlib.sha256(p.read_bytes()).hexdigest() == meta_sha_before[did]
    # ⑥ 新文档：meta 同时有 type 与 doc_type，ref.bib 已落盘
    d, pid = new_id.split("/", 1)
    pdir = Path(settings.papers_dir) / d / pid
    new_meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
    assert new_meta["type"] == "paper" and new_meta["doc_type"] in ("paper", "thesis", "book",
                                                                   "report", "slides", "unknown")
    assert new_meta["doc_type"] == "paper"
    assert (pdir / "ref.bib").is_file() and (pdir / "ref.bib").read_text(
        encoding="utf-8").lstrip().startswith("@")


def test_detector_failure_still_yields_unknown_pending(settings, tmp_path, monkeypatch):
    """判定器自身抛异常时：入库照常成功，且 meta 必有 `doc_type=unknown`/`meta_status=pending`
    + 一条可见 warning（I3 的"任何文档都有 doc_type"不许被异常打破，也不许静默）。"""
    from zjnote.ingest import doctype as dt
    from zjnote.ingest.import_ import import_pdf

    def _boom(*_a, **_k):
        raise RuntimeError("detector-boom")

    monkeypatch.setattr(dt, "detect_for_doc", _boom)
    _offline(settings)
    out = import_pdf(settings, _new_pdf(tmp_path), domain="ml.training", note="none",
                     translate=False, propose=False,
                     title_hint="Permafrost Thaw Carbon Emissions in Boreal Catchments",
                     authors_hint=["Y. Zhang"])
    assert out["ok"] is True, out
    d, pid = out["doc_id"].split("/", 1)
    meta = json.loads((Path(settings.papers_dir) / d / pid / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta.get("doc_type") == "unknown" and meta.get("meta_status") == "pending"
    assert any("文档类型判定失败" in str(w) for w in (meta.get("ingest_warnings") or []))
    assert meta.get("type") == "paper"          # 历史字段不受影响


def test_invalid_db_columns_do_not_block_import(settings, tmp_path):
    """迁移未跑（旧库直连）时，`documents` 两列的 UPDATE 失败**不许**影响入库（I3）。"""
    import sqlite3 as _sqlite3

    from zjnote.ingest.import_ import import_pdf
    conn = _sqlite3.connect(str(settings.db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)")]
        if "doc_type" in cols:
            conn.execute("ALTER TABLE documents DROP COLUMN doc_type")
        if "meta_status" in cols:
            conn.execute("ALTER TABLE documents DROP COLUMN meta_status")
        conn.commit()
    finally:
        conn.close()
    _offline(settings)
    out = import_pdf(settings, _new_pdf(tmp_path), domain="ml.training", note="none",
                     translate=False, propose=False,
                     title_hint="Permafrost Thaw Carbon Emissions in Boreal Catchments",
                     authors_hint=["Y. Zhang"])
    assert out["ok"] is True, out
    d, pid = out["doc_id"].split("/", 1)
    meta = json.loads((Path(settings.papers_dir) / d / pid / "meta.json")
                      .read_text(encoding="utf-8"))
    assert meta.get("doc_type") == "paper", "meta.json 仍必须写 doc_type（DB 列缺失只影响 DB 侧）"
