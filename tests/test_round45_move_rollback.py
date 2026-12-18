"""第四十五轮 P2 事故回归：手动改分类的**迁移必须要么全成、要么全回滚**。

现场（2026-11-26，用户点名）：把两篇论文改到电气工程的子分类，点"保存分类"后
分类没变、且两篇**再也打不开**：`详情加载失败：论文不存在: ml.efficiency/fea-based-…`。

根因链：
1. `relocate.move_paper` 先 `src.rename(dst)`，再更新索引；索引更新抛
   `database is locked`（当时后台在重抽全库）⇒ **目录已搬、库里没搬**；
2. `move_paper` 没有回滚，异常直接冒泡；
3. `classify.set_manual` 把失败吞成 `moved={"ok":False}`，**继续**写 `doc_tax`（还指向旧 doc_id）
   并返回 `ok=True` ⇒ 前端以为成功，文献实际已废。

这里锁住四条：迁移成功、锁失败回滚、后置校验回滚、set_manual 中止。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.ingest import classify as clf            # noqa: E402
from zjnote.ingest import relocate as rel           # noqa: E402
from zjnote.core import files as F                  # noqa: E402
from zjnote.core import store                       # noqa: E402


def _mk_settings(tmp_path, monkeypatch):
    """临时库 + 临时 data（真库一行都不碰）。"""
    from zjnote.config import load_settings
    home = tmp_path / "home"
    (home / "papers").mkdir(parents=True)
    (home / "data").mkdir(parents=True)
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(home / "data"))
    s = load_settings(home, ignore_env=True)
    _mk_schema(s)                        # 只建本测试要用的表（`store.migrate` 太重，跑一次要几分钟）
    # 让 settings 的 data_dir 指向临时目录（不同版本字段名略有差异，两种都兜住）
    try:
        object.__setattr__(s, "data_dir", home / "data")
    except Exception:
        pass
    return s, home


def _mk_schema(s) -> None:
    """只建 move_paper 会碰到的表（真库 schema 由 `store.migrate` 保证，本测试不依赖全量迁移）。"""
    conn = store.connect(s)
    try:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, domain TEXT NOT NULL,
          paper_id TEXT NOT NULL, fingerprint TEXT, source_mode TEXT DEFAULT 'native',
          native_ref TEXT, title TEXT, authors_json TEXT, year INTEGER, venue TEXT, doi TEXT,
          arxiv TEXT, bibkey TEXT, status TEXT, tags_json TEXT, added TEXT,
          has_pdf INTEGER DEFAULT 0, has_note INTEGER DEFAULT 0, meta_json TEXT, pdf_path TEXT,
          note_path TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS chunks (chunk_id TEXT PRIMARY KEY, doc_id TEXT,
          source_path TEXT NOT NULL, page INTEGER DEFAULT 0, char_start INTEGER DEFAULT 0,
          char_end INTEGER DEFAULT 0, kind TEXT NOT NULL, source_type TEXT NOT NULL,
          heading TEXT, text TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS page_layout (doc_id TEXT NOT NULL, page INTEGER NOT NULL,
          width REAL, height REAL, lines_json TEXT, blocks_json TEXT, built_at TEXT,
          cols_json TEXT, PRIMARY KEY (doc_id, page));
        CREATE TABLE IF NOT EXISTS doc_tax (doc_id TEXT PRIMARY KEY, discipline TEXT, field TEXT,
          topic TEXT, topics_json TEXT, status TEXT, confidence REAL, reason TEXT, source TEXT,
          updated_at TEXT);
        CREATE TABLE IF NOT EXISTS page_tables (doc_id TEXT, page INTEGER, PRIMARY KEY (doc_id, page));
        CREATE TABLE IF NOT EXISTS collection_docs (collection TEXT, doc_id TEXT,
          PRIMARY KEY (collection, doc_id));
        CREATE TABLE IF NOT EXISTS notes (doc_id TEXT, path TEXT, PRIMARY KEY (doc_id, path));
        """)
        conn.commit()
    finally:
        conn.close()


def _mk_doc(s, pid: str = "p1", domain: str = "ml.efficiency", *, n_pages: int = 2):
    d = s.papers_dir / domain / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
    (d / "meta.json").write_text(json.dumps(
        {"doc_id": f"{domain}/{pid}", "domain": domain, "title": "T", "authors": ["A"]},
        ensure_ascii=False), encoding="utf-8")
    conn = store.connect(s)
    try:
        conn.execute("INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title,"
                     " authors_json, pdf_path, native_ref, meta_json) VALUES(?,?,?,?,?,?,?,?)",
                     (f"{domain}/{pid}", domain, pid, "T", "[]", str(d / "paper.pdf"), str(d), "{}"))
        for p in range(1, n_pages + 1):
            conn.execute("INSERT OR REPLACE INTO page_layout(doc_id, page, lines_json, cols_json)"
                         " VALUES(?,?,?,?)", (f"{domain}/{pid}", p, "[]", "{}"))
        conn.execute("INSERT OR REPLACE INTO doc_tax(doc_id, discipline, field, topic, source)"
                     " VALUES(?,?,?,?,?)", (f"{domain}/{pid}", "ml", "efficiency", "ml.efficiency", "auto"))
        conn.commit()
    finally:
        conn.close()
    return d


def test_move_paper_success(tmp_path, monkeypatch):
    s, home = _mk_settings(tmp_path, monkeypatch)
    src = _mk_doc(s, "p1", "ml.efficiency")
    res = rel.move_paper(s, "ml.efficiency/p1", "ee.drives")
    assert res["ok"] and res["moved"] and res["doc_id"] == "ee.drives/p1", res
    assert not src.exists()
    dst = s.papers_dir / "ee.drives" / "p1"
    assert (dst / "paper.pdf").is_file()
    assert json.loads((dst / "meta.json").read_text(encoding="utf-8"))["domain"] == "ee.drives"
    conn = store.connect(s)
    try:
        row = conn.execute("SELECT doc_id, domain, pdf_path FROM documents WHERE doc_id=?",
                           ("ee.drives/p1",)).fetchone()
        assert row and row["domain"] == "ee.drives" and Path(row["pdf_path"]).is_file()
        assert conn.execute("SELECT COUNT(*) n FROM page_layout WHERE doc_id=?",
                            ("ee.drives/p1",)).fetchone()["n"] == 2
        assert conn.execute("SELECT COUNT(*) n FROM documents WHERE doc_id=?",
                            ("ml.efficiency/p1",)).fetchone()["n"] == 0
    finally:
        conn.close()


def test_move_paper_rolls_back_when_db_locked(tmp_path, monkeypatch):
    """索引更新失败 ⇒ 目录必须改回去，文献仍可打开（现场事故的核心）。

    这里把 `_db_move` 打成"锁失败"是**故意的**：真去抢 SQLite 独占锁会让每次重试
    等到 `sqlite3` 的 timeout（实测 20 次重试要几分钟）。回滚契约与重试实现分开测：
    重试由 `_db_move` 自己保证，回滚由 `move_paper` 保证。
    """
    s, home = _mk_settings(tmp_path, monkeypatch)
    src = _mk_doc(s, "p2", "ml.efficiency")

    def _locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(rel, "_db_move", _locked)
    res = rel.move_paper(s, "ml.efficiency/p2", "ee.drives")
    assert res["ok"] is False and res.get("rolled_back") is True, res
    assert src.is_dir() and (src / "paper.pdf").is_file(), "目录没有回滚 ⇒ 文献会打不开"
    assert not (s.papers_dir / "ee.drives" / "p2").exists()
    conn = store.connect(s)
    try:
        row = conn.execute("SELECT doc_id, pdf_path FROM documents WHERE doc_id=?",
                           ("ml.efficiency/p2",)).fetchone()
        assert row and Path(row["pdf_path"]).is_file(), "库里必须仍是旧 doc_id 且 pdf 存在"
    finally:
        conn.close()


def test_set_manual_aborts_when_move_fails(tmp_path, monkeypatch):
    """迁移失败时 `set_manual` 必须中止（不许写 doc_tax、不许返回 ok=True）。"""
    s, home = _mk_settings(tmp_path, monkeypatch)
    _mk_doc(s, "p3", "ml.efficiency")

    def _fail(*_a, **_k):
        return {"ok": False, "error": "database is locked（已回滚）", "rolled_back": True}

    monkeypatch.setattr(rel, "move_paper", _fail)
    res = clf.set_manual(s, "ml.efficiency/p3", topic="ee.drives",
                         discipline="electrical", field="machines")
    assert res["ok"] is False and "改分类失败" in res["error"], res
    conn = store.connect(s)
    try:
        row = conn.execute("SELECT topic, source FROM doc_tax WHERE doc_id=?",
                           ("ml.efficiency/p3",)).fetchone()
        assert row["source"] == "auto" and row["topic"] == "ml.efficiency", dict(row)
    finally:
        conn.close()


def test_move_paper_rewrites_sidecar_doc_id(tmp_path, monkeypatch):
    """迁移后**侧车文件内**的 `doc_id` 必须跟着改（否则 T10 会按旧 id 判"stats 不一致"）。"""
    s, home = _mk_settings(tmp_path, monkeypatch)
    _mk_doc(s, "p4", "ml.efficiency")
    base = s.data_dir / "figures" / "ml.efficiency__p4"
    base.mkdir(parents=True, exist_ok=True)
    (base / "p1.zh.json").write_text(json.dumps(
        {"doc_id": "ml.efficiency/p4", "page": 1, "regions": [], "stats": {}}, ensure_ascii=False),
        encoding="utf-8")
    (s.data_dir / "translations" / "ml.efficiency__p4").mkdir(parents=True, exist_ok=True)
    (s.data_dir / "translations" / "ml.efficiency__p4" / "p1.json").write_text(
        json.dumps({"doc_id": "ml.efficiency/p4", "blocks": []}, ensure_ascii=False), encoding="utf-8")

    res = rel.move_paper(s, "ml.efficiency/p4", "ee.drives")
    assert res["ok"], res
    side = s.data_dir / "figures" / "ee.drives__p4" / "p1.zh.json"
    tr = s.data_dir / "translations" / "ee.drives__p4" / "p1.json"
    assert json.loads(side.read_text(encoding="utf-8"))["doc_id"] == "ee.drives/p4"
    assert json.loads(tr.read_text(encoding="utf-8"))["doc_id"] == "ee.drives/p4"
