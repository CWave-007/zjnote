"""配置与存储层测试：路径解析、迁移幂等、schema 完整性。"""
from __future__ import annotations

import sqlite3


def test_settings_paths(settings):
    from zjnote.config import load_settings
    s = load_settings(settings.library_root)
    assert s.library_root.is_dir()
    assert s.data_dir.name == "data"
    assert s.db_path.parent == s.data_dir
    assert s.papers_dir.name == "papers"
    assert s.route("translate")["model"] == "fake-model"


def test_env_override_data_dir(settings, monkeypatch, tmp_path):
    from zjnote.config import load_settings
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(tmp_path / "alt"))
    s = load_settings(settings.library_root)
    assert s.data_dir == (tmp_path / "alt").resolve()
    assert s.data_dir.is_dir()


def test_migrate_idempotent(settings):
    from zjnote.core import store
    conn = store.connect(settings)
    first = store.migrate(settings, conn)
    second = store.migrate(settings, conn)
    assert first == [] or isinstance(first, list)
    assert second == []            # 重复执行不应再应用
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    for t in ("documents", "chunks", "chunks_fts", "page_layout", "notes", "survey_slices",
              "survey_runs", "survey_changes", "survey_advice", "llm_cache", "llm_calls",
              "provider_state", "profile_entries", "citation_audit"):
        assert t in tables, f"缺表 {t}"
    triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"chunks_ai", "chunks_ad", "chunks_au"} <= triggers
    conn.close()


def test_secret_resolution_and_redact(monkeypatch):
    from zjnote.config import mask_key, redact, resolve_secret
    monkeypatch.setenv("MY_TEST_KEY", "sk-abcdef1234567890")
    assert resolve_secret("env:MY_TEST_KEY") == "sk-abcdef1234567890"
    assert resolve_secret("env:NOT_SET_KEY") is None
    assert resolve_secret(None) is None
    assert "sk-abc" in mask_key("sk-abcdef1234567890")
    assert "1234567890" not in mask_key("sk-abcdef1234567890")
    assert "abcdef1234" not in redact("Bearer sk-abcdef1234567890")


def test_fts_trigger_sync(settings):
    """插入/更新/删除 chunk 后 FTS 必须自动同步（0002 迁移的触发器）。"""
    from zjnote.core import store
    conn = store.connect(settings)
    conn.execute("INSERT INTO chunks(chunk_id, doc_id, source_path, page, char_start, char_end,"
                 " kind, source_type, text) VALUES('c1','d/1','p',1,0,10,'pdf','pdf',"
                 "'quantum dot laser threshold')")
    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH '\"quantum\"'").fetchone()[0]
    assert n == 1
    conn.execute("UPDATE chunks SET text='perovskite solar cell efficiency' WHERE chunk_id='c1'")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH '\"quantum\"'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH '\"perovskite\"'").fetchone()[0] == 1
    conn.execute("DELETE FROM chunks WHERE chunk_id='c1'")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH '\"perovskite\"'").fetchone()[0] == 0
    conn.close()
