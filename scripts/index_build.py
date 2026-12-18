#!/usr/bin/env python3
"""index_build.py —— 全量/增量索引构建：切块 + 嵌入 + FTS5 + sqlite-vec。

数据流：papers/**/meta.json+paper.pdf+note.md, notes/**.md
       → 文本抽取 → 切块(≈500 token, 15% overlap) → 嵌入(可选)
       → 关系表 papers/chunks/meta + FTS5(chunks_fts) + sqlite-vec(chunks_vec, 可选)

索引库位置：XDG_DATA_HOME/Library/index/kb.sqlite（WSL 原生盘，不在 /mnt/e）。
--rebuild 完全重建；默认增量（按 source_path+page+char 区间去重，幂等）。

用法：
  python3 index_build.py                 # 增量构建
  python3 index_build.py --rebuild       # 全量重建
  python3 index_build.py --no-embed      # 跳过嵌入，仅 FTS5

规范真源：docs/2026-10-14-知识库架构规范.md §8。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import urllib.request
from pathlib import Path

import common

# ---------------------------------------------------------------------------
# 切块参数（§8 M3）
# ---------------------------------------------------------------------------

CHUNK_TOKENS = 500          # 目标 token 数（汉字按字、英文按词粗估）
OVERLAP_RATIO = 0.15        # 15% overlap

# ---------------------------------------------------------------------------
# DB 连接与 schema
# ---------------------------------------------------------------------------

def connect_db(rebuild: bool = False) -> sqlite3.Connection:
    common.INDEX_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(common.INDEX_DB))
    conn.execute("PRAGMA journal_mode=WAL")
    if rebuild:
        _drop_all(conn)
    _create_schema(conn)
    return conn

def _drop_all(conn: sqlite3.Connection):
    for t in ("chunks_vec", "chunks_fts", "chunks", "papers", "codes", "meta"):
        conn.execute(f"DROP TABLE IF EXISTS {t}")
    conn.execute("DROP TABLE IF EXISTS meta")

def _create_schema(conn: sqlite3.Connection):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS papers (
            id TEXT NOT NULL,              -- paper-id
            domain TEXT NOT NULL,
            title TEXT,
            authors TEXT,                  -- JSON 数组
            year INTEGER,
            venue TEXT,
            doi TEXT,
            arxiv TEXT,
            source_path TEXT NOT NULL,     -- 相对 ROOT 的路径
            meta_hash TEXT,                -- meta.json 内容哈希（增量检测）
            status TEXT,                   -- 阅读状态
            added TEXT,                    -- 入库日期 YYYY-MM-DD
            PRIMARY KEY (domain, id)       -- E7: 复合主键，跨域同 id 不冲突
        );
        CREATE TABLE IF NOT EXISTS codes (
            slug TEXT PRIMARY KEY,
            source_path TEXT NOT NULL,
            meta_hash TEXT
        );
        CREATE TABLE IF NOT EXISTS chunks (
            id TEXT PRIMARY KEY,           -- sha1(source+page+char range)
            paper_id TEXT,                 -- 论文 id（可为 NULL，notes 无 paper）
            code_slug TEXT,                -- 代码库 slug（可为 NULL）
            source_path TEXT NOT NULL,
            page INTEGER,                  -- PDF 页（从 1 开始；非 PDF 为 0）
            char_start INTEGER,
            char_end INTEGER,
            kind TEXT NOT NULL,            -- pdf|note|meta|notes|code
            text TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            text, content='chunks', content_rowid='rowid', tokenize='trigram'
        );
        CREATE INDEX IF NOT EXISTS idx_chunks_paper ON chunks(paper_id);
        CREATE INDEX IF NOT EXISTS idx_chunks_code  ON chunks(code_slug);
        """
    )

# ---------------------------------------------------------------------------
# 文本抽取（PDF 用 pypdf，无第三方依赖兜底）
# ---------------------------------------------------------------------------

def extract_pdf_pages(pdf_path: Path) -> list[str]:
    """抽取 PDF 每页文本；失败返回空列表并打警告（不中断构建）。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        print(f"  警告: 缺少 pypdf，跳过 PDF 文本抽取: {pdf_path}", file=sys.stderr)
        return []
    try:
        reader = PdfReader(str(pdf_path))
        pages = []
        for p in reader.pages:
            try:
                pages.append(p.extract_text() or "")
            except Exception:
                pages.append("")
        return pages
    except Exception as e:
        print(f"  警告: PDF 抽取失败 {pdf_path}: {e}", file=sys.stderr)
        return []

# ---------------------------------------------------------------------------
# 切块
# ---------------------------------------------------------------------------

def _token_count(text: str) -> int:
    # 粗估：中文逐字、英文按空白分词，简单可靠即可
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    words = len(re.findall(r"[A-Za-z0-9_]+", text))
    return cjk + words

def chunk_text(text: str, start_offset: int = 0, page: int = 0,
               kind: str = "note", token_tgt: int = CHUNK_TOKENS,
               overlap: float = OVERLAP_RATIO) -> list[dict]:
    """把一段文本切成 ≈token_tgt 的块，带稳定 char 定位（不含 id，调用方补 source_path 后生成）。"""
    chunks: list[dict] = []
    text = text or ""
    if not text.strip():
        return chunks
    step_chars = max(1, int(token_tgt * 1.8 * (1 - overlap)))
    window_chars = max(step_chars + 1, int(token_tgt * 1.8))
    pos = 0
    n = len(text)
    while pos < n:
        end = min(n, pos + window_chars)
        # 尝试在句末/换行处断开，避免切断
        if end < n:
            for brk in (". ", "。\n", "。", "\n", " ", "；", ";"):
                k = text.rfind(brk, pos, end + 1)
                if k > pos + step_chars * 0.6:
                    end = k + len(brk)
                    break
        seg = text[pos:end]
        if seg.strip():
            chunks.append({
                "char_start": start_offset + pos,
                "char_end": start_offset + end,
                "text": seg,
            })
        pos = end
        if pos >= n:
            break
        # 重叠：回退 overlap 部分
        pos = max(pos - int(window_chars * overlap), pos - 1)
    return chunks

def chunk_id(source_path: str, page: int, char_start: int, char_end: int,
             kind: str) -> str:
    """稳定 chunk id：跨重建不变（基于源路径+定位，而非数据库内部 id）。"""
    s = f"{source_path}|{page}|{char_start}|{char_end}|{kind}"
    return hashlib.sha1(s.encode("utf-8")).hexdigest()

# ---------------------------------------------------------------------------
# 收集源文件
# ---------------------------------------------------------------------------

def _rel(path: Path) -> str:
    return str(path.relative_to(common.ROOT))

def _hash_file(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.md5(path.read_bytes()).hexdigest()

def collect_sources() -> list[dict]:
    """返回待索引的源描述（papers+notes），携带增量检测哈希。"""
    sources: list[dict] = []
    for dom, pdir, meta in common.iter_papers():
        rel = _rel(pdir)
        borders: list = [("note", pdir / "note.md")]
        pdf = pdir / meta.get("pdf", "paper.pdf")
        if pdf.exists():
            borders.append(("pdf", pdf))
        # 元数据块：保证 title/authors/doi 等入口可被 FTS 命中（R1：PDF 正文并非都入库）
        meta_txt = " | ".join(filter(None, [
            meta.get("title", ""),
            " ".join(meta.get("authors") or []) if isinstance(meta.get("authors"), list) else meta.get("authors", ""),
            meta.get("doi", ""), meta.get("arxiv", ""),
            meta.get("venue", ""), meta.get("id", "")]))
        if meta_txt.strip():
            borders.append(("meta", pdir / "meta.json"))
        sources.append({
            "type": "paper",
            "id": meta["id"],
            "domain": dom,
            "dir": pdir,
            "rel": rel,
            "meta": meta,
            "hash": _hash_file(pdir / "meta.json"),
            "borders": borders,
        })
    # notes/ 顶层 md
    notes_dir = common.ROOT / "notes"
    if notes_dir.exists():
        for f in sorted(notes_dir.rglob("*.md")):
            r = _rel(f)
            sources.append({
                "type": "notes",
                "id": r.replace("/", "__").replace("\\", "__"),
                "domain": "",
                "dir": f.parent,
                "rel": r,
                "meta": {},
                "hash": _hash_file(f),
                "borders": [("notes", f)],
            })
    return sources

# ---------------------------------------------------------------------------
# 构建主体
# ---------------------------------------------------------------------------

def build_index(rebuild: bool = False, with_embed: bool = True,
                connector=None) -> dict:
    """执行索引构建。返回统计 dict。`connector` 可注入以复用连接。"""
    conn = connector or connect_db(rebuild=rebuild)
    embed_ok = False
    if with_embed:
        embed_ok = _check_embeddings()
        if not embed_ok:
            print("  [P4门] 网关 embeddings 不可用，降级为仅 FTS5", file=sys.stderr)

    stats = {"papers": 0, "codes": 0, "chunks": 0, "embed": embed_ok}

    _build_fts(conn)
    if embed_ok:
        _build_vec(conn)

    sources = collect_sources()
    insert_chunks: list[dict] = []

    for src in sources:
        if src["type"] == "paper":
            _upsert_paper(conn, src)
            stats["papers"] += 1
        for kind, path in src["borders"]:
            if not path.exists():
                continue
            if kind == "pdf":
                pages = extract_pdf_pages(path)
                for i, page_text in enumerate(pages, start=1):
                    for ch in chunk_text(page_text, page=i, kind=kind, start_offset=0):
                        ch.update({"paper_id": src.get("id"), "code_slug": None,
                                   "source_path": _rel(path), "page": i, "kind": kind})
                        ch["id"] = chunk_id(ch["source_path"], i, ch["char_start"],
                                            ch["char_end"], kind)
                        insert_chunks.append(ch)
            elif kind == "meta":
                m2 = json.loads(path.read_text(encoding="utf-8"))
                txt = " | ".join(filter(None, [
                    m2.get("title", ""),
                    " ".join(m2.get("authors", []) or []),
                    m2.get("doi", ""), m2.get("arxiv", ""),
                    m2.get("venue", ""), m2.get("id", "")]))
                for ch in chunk_text(txt, page=0, kind="meta", start_offset=0):
                    ch.update({"paper_id": src.get("id"), "code_slug": None,
                               "source_path": _rel(path), "page": 0, "kind": "meta"})
                    ch["id"] = chunk_id(ch["source_path"], 0, ch["char_start"],
                                        ch["char_end"], "meta")
                    insert_chunks.append(ch)

            elif kind in ("note", "notes"):
                text = path.read_text(encoding="utf-8", errors="replace")
                for ch in chunk_text(text, page=0, kind=kind, start_offset=0):
                    pid = src.get("id") if src["type"] == "paper" else None
                    ch.update({"paper_id": pid, "code_slug": None,
                               "source_path": _rel(path), "page": 0, "kind": kind})
                    ch["id"] = chunk_id(ch["source_path"], 0, ch["char_start"],
                                        ch["char_end"], kind)
                    insert_chunks.append(ch)

    _insert_chunks(conn, insert_chunks)
    stats["chunks"] = len(insert_chunks)
    _set_meta(conn, "last_build", {"chunks": stats["chunks"], "embed": embed_ok})

    if connector is None:
        conn.commit()
        conn.close()
    return stats

def _build_fts(conn: sqlite3.Connection):
    if not _table_exists(conn, "chunks_fts"):
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='rowid', tokenize='trigram')")

def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    r = conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
    return bool(r)

def _build_vec(conn: sqlite3.Connection):
    if _table_exists(conn, "chunks_vec"):
        return
    try:
        import sqlite_vec
        sqlite_vec.load(conn)
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec USING vec0(chunk_id TEXT PRIMARY KEY, embedding float[1024])"
        )
    except Exception as e:
        print(f"  警告: 创建 sqlite-vec 失败: {e}", file=sys.stderr)

def _upsert_paper(conn: sqlite3.Connection, src: dict):
    """E7 修复：papers 表 PRIMARY KEY(domain, id)，跨域同 id 不再互相覆盖。"""
    meta = src["meta"]
    pid_raw = meta.get("id", src["id"])
    conn.execute(
        """INSERT INTO papers(id, domain, title, authors, year, venue, doi, arxiv, source_path, meta_hash, status, added)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(domain, id) DO UPDATE SET meta_hash=excluded.meta_hash, title=excluded.title,
               status=excluded.status, added=excluded.added""",
        (pid_raw, src.get("domain", ""), meta.get("title", ""),
         __import__("json").dumps(meta.get("authors", []), ensure_ascii=False),
         meta.get("year", 0), meta.get("venue", ""), meta.get("doi", ""),
         meta.get("arxiv", ""), src["rel"], src["hash"],
         meta.get("status", "unread"), meta.get("added", "")),
    )

def _sanitize_text(t: str) -> str:
    """清除 UTF-8 之外的孤立 surrogate 等非法字符（pypdf 抽取的数学符号常见），
    否则 sqlite UTF-8 校验会拒绝插入导致整个构建中断。"""
    return t.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")


def _insert_chunks(conn: sqlite3.Connection, chunks: list[dict]):
    if not chunks:
        return
    # 增量：按 id 去重（ON CONFLICT 幂等保留）
    for ch in chunks:
        conn.execute(
            """INSERT OR REPLACE INTO chunks(id, paper_id, code_slug, source_path, page, char_start, char_end, kind, text)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (ch["id"], ch.get("paper_id"), ch.get("code_slug"), ch.get("source_path"),
             ch.get("page", 0), ch.get("char_start", 0), ch.get("char_end", 0),
             ch.get("kind", ""), _sanitize_text(ch.get("text", ""))),
        )
    # 同步 FTS5
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")

def _check_embeddings() -> bool:
    try:
        vecs = common.embed(["gateway-ping"])
        return isinstance(vecs, list) and len(vecs) == 1 and len(vecs[0]) > 0
    except Exception as e:
        print(f"  [P4门] 嵌入测试失败: {e}", file=sys.stderr)
        return False

def _set_meta(conn: sqlite3.Connection, key: str, value):
    import json
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
        (key, json.dumps(value, ensure_ascii=False)),
    )

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="构建 Library 检索索引")
    p.add_argument("--rebuild", action="store_true", help="全量重建（删除表）")
    p.add_argument("--no-embed", action="store_true", help="跳过嵌入，仅 FTS5")
    p.add_argument("--check-embed", action="store_true", help="仅测试 embeddings 网关")
    args = p.parse_args(argv)

    if args.check_embed:
        ok = _check_embeddings()
        print("embeddings 网关可用" if ok else "embeddings 网关不可用")
        return 0 if ok else 1

    stats = build_index(rebuild=args.rebuild, with_embed=not args.no_embed)
    print("索引构建完成:", stats)
    return 0

if __name__ == "__main__":
    sys.exit(main())