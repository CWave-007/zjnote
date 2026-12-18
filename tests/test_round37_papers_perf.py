"""第 37 轮（v1.37.1）P3：文献池端点提速的**等价性**与**查询计划**回归测试。

两个改动都必须"只快不变"——快而错是净退化，所以这里断言的全是语义：

  · `_translation_pages()`：8 线程并行目录读替代 `Path.glob("*/p*.json")`，
    计数必须与 v1.37.0 的旧实现**逐条相同**（含"非 p*.json 不计入""嵌套目录不展开"）；
  · `idx_documents_list`：`documents` 表的覆盖索引。列表查询必须真的走
    `SCAN documents USING COVERING INDEX`，而 `WHERE doc_id=?` 这类单行查
    **必须仍走唯一索引**（覆盖索引不能把它挤到更差的计划上）。
  · 同一 SQL 走索引与 `NOT INDEXED` 全表扫，返回的行必须逐行相同。

旧实现 `_old_glob_pages()` 刻意原样保留：它是等价性的唯一基准，删了就没法回看。
"""
from __future__ import annotations

_LIST_SQL = ("SELECT doc_id, domain, paper_id, title, year, venue, status,"
             " tags_json, bibkey, added, has_pdf, has_note FROM documents")


def _old_glob_pages(settings) -> dict[str, int]:
    """v1.37.0 的旧实现（原样保留，作为等价性基准）。"""
    tr: dict[str, int] = {}
    for f in (settings.data_dir / "translations").glob("*/p*.json"):
        key = f.parent.name.replace("__", "/")
        tr[key] = tr.get(key, 0) + 1
    return tr


# ---------------------------------------------------------------- 译文页数


def test_translation_pages_matches_old_glob(settings):
    """并行计数 == 旧 glob 计数（含两个干扰项）。"""
    from zjnote.api.app import _translation_pages
    root = settings.data_dir / "translations"
    layout = {
        "optical-interconnect__2024-chen-cpo-engine": ["p1.json", "p2.json", "p3.json"],
        "model-perf__2025-wang-moe-routing": ["p1.json"],
    }
    for sub, files in layout.items():
        d = root / sub
        d.mkdir(parents=True, exist_ok=True)
        for fn in files:
            (d / fn).write_text("{}", encoding="utf-8")
    keep = root / "optical-interconnect__2024-chen-cpo-engine"
    (keep / "notes.txt").write_text("x", encoding="utf-8")   # 不是 json
    (keep / "q1.json").write_text("{}", encoding="utf-8")    # 不是 p 开头
    (keep / "nested").mkdir(exist_ok=True)                   # 嵌套目录不展开
    (keep / "nested" / "p9.json").write_text("{}", encoding="utf-8")

    got = _translation_pages(settings)
    assert got == _old_glob_pages(settings)
    assert got == {"optical-interconnect/2024-chen-cpo-engine": 3,
                   "model-perf/2025-wang-moe-routing": 1}


def test_translation_pages_missing_dir_is_empty(settings):
    """`data/translations` 不存在时返回空表，不能抛。"""
    from zjnote.api.app import _translation_pages
    root = settings.data_dir / "translations"
    assert not root.exists()
    assert _translation_pages(settings) == {}


def test_translation_pages_empty_dir_is_empty(settings):
    from zjnote.api.app import _translation_pages
    (settings.data_dir / "translations").mkdir(parents=True, exist_ok=True)
    assert _translation_pages(settings) == {}


# ---------------------------------------------------------------- 覆盖索引


def test_documents_covering_index_created(settings):
    """`migrate` 必须把覆盖索引建出来（旧库靠它，不靠重建）。"""
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        names = {r[1] for r in conn.execute("PRAGMA index_list(documents)").fetchall()}
    finally:
        conn.close()
    assert "idx_documents_list" in names


def test_ensure_columns_is_idempotent(settings):
    """连续两次 migrate 不能报错（`CREATE INDEX IF NOT EXISTS` 的幂等性）。"""
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        store._ensure_columns(conn)
        store._ensure_columns(conn)
    finally:
        conn.close()


def test_list_query_uses_covering_index(settings):
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + _LIST_SQL))
    finally:
        conn.close()
    assert "COVERING INDEX idx_documents_list" in plan


def test_docid_lookup_plan_not_hijacked(settings):
    """单行查必须仍走 `doc_id` 的唯一索引——覆盖索引不许把它带偏。"""
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        plan = " ".join(str(r[3]) for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT title FROM documents WHERE doc_id='x'"))
    finally:
        conn.close()
    assert "sqlite_autoindex_documents_1" in plan
    assert "idx_documents_list" not in plan


def test_covering_index_returns_identical_rows(settings):
    """走索引与强制全表扫，逐行逐列相同（索引不许改变可见数据）。"""
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title, year,"
            " venue, tags_json, bibkey, added, has_pdf, has_note) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("optical-interconnect/2024-chen-cpo-engine", "optical-interconnect",
             "2024-chen-cpo-engine", "Co-Packaged Optics Engine", 2024, "OFC 2024",
             '["cpo"]', "chen2024cpo", "2026-10-20", 1, 0))
        conn.commit()
        a = [tuple(r) for r in conn.execute(_LIST_SQL).fetchall()]
        b = [tuple(r) for r in conn.execute(
            _LIST_SQL.replace("FROM documents", "FROM documents NOT INDEXED")).fetchall()]
    finally:
        conn.close()
    assert a and a == b
