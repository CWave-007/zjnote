"""存储层：SQLite 连接、迁移、通用读写。

不可重建的数据（用户笔记 / 综述版本选择）同时落文件，
因此本库任何时刻都可以整体删除后用 `zjnote index rebuild` 重建检索部分。
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from labs_core.config import Settings

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


# ---------------------------------------------------------------------------
# 连接
# ---------------------------------------------------------------------------

# 进程级 WAL 确认缓存 + 目录确认缓存。
# v1.42.0（第四十二轮 D10/D11）：在 9p 挂载的 1.5 GB 库上逐项实测单次 `store.connect()` 的代价：
#   纯 connect 2.09 ms ｜ +row_factory 2.17 ｜ **+synchronous=NORMAL 13.88** ｜ +foreign_keys 2.03（免费）
#   ｜ +journal_mode=WAL 13.57 ｜ `ensure_dirs()` 单独 **2.90 ms**（4 次 mkdir 走 9p）
# 结论：`journal_mode` 与 `synchronous` 这两个 pragma 在该文件系统上各要 ~11.6 ms
# （库本来就是 wal，设置它纯属重复），`ensure_dirs()` 每次连接白付 2.9 ms。
# 所以：**WAL 每进程确认一次**、`ensure_dirs()` 每进程做一次（失败时兜底重试）。
# `synchronous=NORMAL` 保持每连接设置（它是连接级语义，不做「优化」以免动摇持久性口径）。
_WAL_CONFIRMED: set[str] = set()
_DIRS_CONFIRMED: set[str] = set()


def connect(settings: Settings, *, readonly: bool = False,
            timeout: float = 30.0) -> sqlite3.Connection:
    """打开索引库（WAL、外键、行工厂）。

    `timeout` 是 SQLite busy timeout（秒）。默认 30 s 保持旧口径不变；
    v1.47.0（第四十九轮 B1-02）起 `api/jobs.py` 的后台落库线程显式传 1.5 s：
    请求线程不再等库，而是由后台 flusher 用短超时快速失败 + 退避重试。
    """

    dkey = str(settings.data_dir)
    if dkey not in _DIRS_CONFIRMED:
        settings.ensure_dirs()
        _DIRS_CONFIRMED.add(dkey)
    try:
        if readonly:
            uri = f"file:{settings.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=timeout, check_same_thread=False)
        else:
            conn = sqlite3.connect(str(settings.db_path), timeout=timeout, check_same_thread=False)
    except sqlite3.OperationalError:
        # 目录在运行期被删了（用户手动清理 / 挂载重来）⇒ 重建后重试一次，不让请求硬失败
        settings.ensure_dirs()
        _DIRS_CONFIRMED.add(dkey)
        if readonly:
            uri = f"file:{settings.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=timeout, check_same_thread=False)
        else:
            conn = sqlite3.connect(str(settings.db_path), timeout=timeout, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if not readonly:
        key = str(settings.db_path)
        if key not in _WAL_CONFIRMED:
            try:
                cur = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            except sqlite3.Error:
                cur = ""
            if cur != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            _WAL_CONFIRMED.add(key)
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session(settings: Settings):
    conn = connect(settings)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 迁移
# ---------------------------------------------------------------------------

def applied_versions(conn: sqlite3.Connection) -> set[int]:
    try:
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        return {r[0] for r in rows}
    except sqlite3.OperationalError:
        return set()


# 老库升级用：迁移文件之外需要补齐的列（幂等；SQLite 没有 ADD COLUMN IF NOT EXISTS）
REQUIRED_COLUMNS: dict[str, dict[str, str]] = {
    "survey_runs": {"doc_ids_json": "TEXT", "paper_keys_json": "TEXT"},
    "survey_slices": {"set_fingerprint": "TEXT"},   # v1.53.7：论文集集合指纹
    "page_layout": {"lv": "INTEGER"},
    # v1.28.0（R27-⑦）：切片红/黄/绿点（见 migrations/0011_slice_churn.sql）
    # v1.30.0（P4）：任务条的结构化进度（批量翻译 X/XX 篇）
    "jobs": {"progress_done": "INTEGER", "progress_total": "INTEGER", "progress_msg": "TEXT",
             # v1.35.0（第 34 轮·P1）：进度单位（批量翻译=页，其余=篇；见 migrations/0015）
             "progress_unit": "TEXT DEFAULT '篇'",
             # v1.31.0（第 30 轮）：导入幂等键 + 撤销请求（见 migrations/0013）
             "job_key": "TEXT", "cancel_requested": "INTEGER DEFAULT 0",
             # v1.49.x：任务控制面（见 migrations/0020_jobs_control.sql）
             "pause_requested": "INTEGER DEFAULT 0", "paused_at": "TEXT",
             "retry_spec_json": "TEXT", "ack_failed": "INTEGER DEFAULT 0",
             "last_progress_at": "TEXT", "checkpoint_json": "TEXT",
             # v1.50.0：retry 关联/幂等（见 migrations/0021）
             "retry_of": "TEXT", "operation_key": "TEXT", "attempt_key": "TEXT"},
    "survey_slices": {"base_papers": "INTEGER DEFAULT 0",
                      # v1.32.0：未纳入当前版本的新论文数（见 migrations/0014）
                      "churn_new": "INTEGER",
                      "churn_sym": "INTEGER DEFAULT 0",
                      "churn_pct": "REAL", "churn_at": "TEXT"},
    # v1.47.0（第四十九轮 B2-01）：`documents.doc_type/meta_status` 的**自愈兜底**。
    # 为什么需要：`drop_rebuildable()` 会把 documents 整个 DROP 再按硬编码 DDL 重建，
    # 而 `schema_migrations` 不做清理 ⇒ 0018 迁移不会重跑。只靠 DDL 同步改容易漏
    # （任何一处重建 SQL 忘改，列就永久消失、B2-03 回填的数据全丢）。这里让
    # `migrate()` 每次启动都幂等补齐，等于"列存在"这条不变量有第二道保险。
    "documents": {"doc_type": "TEXT", "meta_status": "TEXT"},
}


def _ensure_columns(conn: sqlite3.Connection) -> None:
    for table, cols in REQUIRED_COLUMNS.items():
        try:
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        except sqlite3.OperationalError:
            continue
        if not have:
            continue
        for name, typ in cols.items():
            if name not in have:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
                except sqlite3.OperationalError:
                    pass
    # v1.37.0 续修：**版面版本必须有索引**。门禁（W21/W37/`_pages_lv21`）与
    # `retranslate-stale` 都在跑 `WHERE lv>=?`；没有索引时 SQLite 会**全表扫描**那张
    # 1.45 GB、每行带 `lines_json` 的表（实测一次查询几十秒到几分钟）。
    # 建索引后 `COUNT(*) WHERE lv>=21` 从"分钟级"→ **0.00 s**（一次性建索引 160 s）。
    # ⚠ 必须放在这里而不是建表脚本里：`lv` 列是 `REQUIRED_COLUMNS` 里**后加的**，
    # 建表脚本里还查不到它（实测会让所有用临时库的测试 `no such column: lv`）。
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_page_layout_lv ON page_layout(lv)")
    except sqlite3.OperationalError:
        pass
    # v1.37.1（P3）：`documents` 的覆盖索引是**版本化迁移** `0016_documents_list_index.sql`，
    # 不放在这里。为什么：这段代码**每次启动**都会执行一遍，1.5 GB 库上即使 `IF NOT EXISTS`
    # 也要读 catalog，实测让冷启动多 ~6 ms；迁移靠 `schema_migrations` 去重，只跑一次。
    # 效果（迁移那条 SQL 的注释里写了完整的量化）：列表查询 175→3.3 ms、4 处扫描查询 →<2 ms。


def migrate(settings: Settings, conn: sqlite3.Connection | None = None) -> list[str]:
    """按文件名顺序应用未执行的迁移。返回已应用的迁移文件名列表。"""
    own = conn is None
    conn = conn or connect(settings)
    done = applied_versions(conn)
    applied: list[str] = []
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        try:
            version = int(f.name.split("_", 1)[0])
        except ValueError:
            continue
        if version in done:
            continue
        conn.executescript(f.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT OR REPLACE INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
            (version, f.name, time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
        applied.append(f.name)
    _ensure_columns(conn)
    conn.commit()
    if own:
        conn.close()
    return applied


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def set_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def get_setting(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return default


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


def fts_rebuild(conn: sqlite3.Connection) -> None:
    """整表重建 FTS（仅在建库/修复时用；日常写入靠 0002 迁移里的触发器增量同步）。"""
    try:
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
    except sqlite3.OperationalError:
        pass


# ---------------------------------------------------------------------------
# FTS 一致性（v1.48.0 / 第四十九轮 R50-B1-08，MC02-H3）
# ---------------------------------------------------------------------------
# ⚠ 为什么不能用 `SELECT COUNT(*) FROM chunks_fts` 当判据（已实测，见
# `.work/r50/evidence/b1-fts-criterion.txt`，合成库四场景）：
#   `chunks_fts` 是 **external-content** FTS5 表（`content='chunks'`），它的 `COUNT(*)`
#   走内容表 ⇒ **恒等于 `COUNT(chunks)`**。哪怕索引被整体清空，它也返回 5/5：
#     · 正常 5 行                     → chunks=5 fts=5 docsize=5
#     · `DELETE FROM chunks_fts` 清空 → chunks=5 fts=**5** docsize=0（检索静默 0 条）
#     · 只回填 2 行                   → chunks=5 fts=**5** docsize=2
#   旧 `fts_repair` 因此永远 `before >= total`、`repaired=0`（检索永久静默 0）。
#   `INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')` 对这种表**也只校验
#   索引内部一致性**：上面三种失同步状态它**全部返回 OK**（实测），所以只靠它也抓不到
#   "chunks 有、索引没有"的静默失同步。
#   唯一可靠且便宜的口径：**逐 rowid 比对 `chunks` 与 FTS 的 docsize 表**
#   （`chunks_fts_docsize`，fts5 默认 `columnsize=1`，每个已索引 rowid 一行）。

_FTS_MISSING_SQL = ("SELECT COUNT(*) FROM chunks c LEFT JOIN chunks_fts_docsize d"
                    " ON d.id = c.rowid WHERE d.id IS NULL")
_FTS_ORPHAN_SQL = ("SELECT COUNT(*) FROM chunks_fts_docsize d LEFT JOIN chunks c"
                   " ON c.rowid = d.id WHERE c.rowid IS NULL")


def fts_docsize_available(conn: sqlite3.Connection) -> bool:
    """FTS 是否有 docsize 表（fts5 默认有；`columnsize=0` 建的表没有）。"""
    try:
        return bool(table_exists(conn, "chunks_fts_docsize")) and \
            bool(table_exists(conn, "chunks_fts"))
    except sqlite3.Error:
        return False


def fts_indexed_rows(conn: sqlite3.Connection) -> int | None:
    """索引里**实际已索引**的行数（docsize 行数）；None = 该库没有 docsize 表。"""
    if not fts_docsize_available(conn):
        return None
    return int(conn.execute("SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0])


def fts_missing_count(conn: sqlite3.Connection) -> int | None:
    """**失同步**行数：chunks 里有、FTS 索引里没有。

    这是"检索静默 0"的正向判据（MC02-H3）。返回 None 表示该库无法用便宜口径判定
    （没有 docsize 表 / 没有 FTS 表）——调用方必须显式降级，**不许当 0**。
    """
    if not fts_docsize_available(conn):
        return None
    return int(conn.execute(_FTS_MISSING_SQL).fetchone()[0])


def fts_orphan_count(conn: sqlite3.Connection) -> int | None:
    """**幽灵**行数：FTS 索引里有、chunks 里已不存在（历史未走触发器删除的存量）。

    它不造成"静默 0"（查询命中后 JOIN chunks 会丢弃），但会污染 bm25 语料统计，
    且占用 `LIMIT` 候选槽位；`rebuild` 会一并清掉。真库实测 24,568 行。

    ⚠ 用**算术**而不是反查 SQL：`indexed - (chunks - missing)`。
    逐 rowid 反查（`_FTS_ORPHAN_SQL`）要对 10 万条 docsize 各做一次 chunks 主键查找，
    每次都要读整行长文本 —— 真库冷缓存实测 **199 s**（本机 9p），门禁/verify 不能这么跑。
    而 indexed / chunks / missing 三个计数都只碰小表/索引，毫秒级，且等式恒成立
    （`existing = chunks - missing`）。
    """
    if not fts_docsize_available(conn):
        return None
    indexed = fts_indexed_rows(conn)
    chunks = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
    missing = fts_missing_count(conn)
    if indexed is None or missing is None:
        return None
    return max(0, int(indexed) - (chunks - int(missing)))


def fts_integrity_check(conn: sqlite3.Connection) -> str:
    """跑一次 FTS5 `integrity-check`。返回 "ok" / "error: ..." / "skipped: <原因>"。

    ⚠ 它**只校验索引内部一致性**，不能代替上面的逐 rowid 比对（见本节开头）。
    而且它是写语句：只读连接上会 `attempt to write a readonly database`（返回 skipped）。
    """
    try:
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")
        return "ok"
    except sqlite3.OperationalError as e:
        msg = str(e)
        if "readonly" in msg.lower() or "read-only" in msg.lower():
            return "skipped: readonly"
        return f"error: {msg[:160]}"
    except sqlite3.Error as e:
        return f"error: {type(e).__name__}: {str(e)[:160]}"


def fts_consistency(conn: sqlite3.Connection, *, deep: bool = False,
                    include_orphan: bool = True) -> dict:
    """FTS 与 chunks 的一致性快照（只读口径；`deep=True` 额外跑 integrity-check）。

    `ok` 的判据：**失同步（missing）= 0**（且 deep 时 integrity 不报错）。
    幽灵行（orphan）单独报告、不参与 ok —— 它不造成静默 0，且清理需要整表 rebuild
    （真库 1.5 GB/9p 上是分钟级写），由 `index verify --fix` 显式触发。
    """
    t0 = time.time()
    out: dict = {"ok": True, "criterion": "", "chunks": None, "indexed": None,
                 "missing": None, "orphan": None, "integrity": "skipped",
                 "notes": [], "elapsed_ms": 0}
    try:
        if not table_exists(conn, "chunks"):
            out.update({"ok": False, "criterion": "unavailable",
                        "notes": ["chunks 表不存在（库还没建索引）"]})
            return out
        out["chunks"] = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        if not fts_docsize_available(conn):
            out.update({"ok": False, "criterion": "unavailable",
                        "notes": ["chunks_fts/chunks_fts_docsize 不存在：FTS 表缺失，需要重建索引"]})
            return out
        out["criterion"] = "docsize-rowid"
        out["indexed"] = fts_indexed_rows(conn)
        out["missing"] = fts_missing_count(conn)
        if include_orphan:
            # 算术口径（见 fts_orphan_count 注释：反查 SQL 在真库冷缓存上要 199 s）
            out["orphan"] = max(0, int(out["indexed"] or 0)
                                - (int(out["chunks"] or 0) - int(out["missing"] or 0)))
            out["orphan_method"] = "arithmetic:indexed-(chunks-missing)"
        if deep:
            out["integrity"] = fts_integrity_check(conn)
        if out["missing"]:
            out["ok"] = False
            out["notes"].append(
                f"失同步：{out['missing']} 块在 chunks 里但不在 FTS 索引里"
                f"（检索会静默漏掉这些块）")
        if out["integrity"].startswith("error"):
            out["ok"] = False
            out["notes"].append(f"integrity-check 报错：{out['integrity']}")
        if out.get("orphan"):
            out["notes"].append(
                f"幽灵行：{out['orphan']} 个 rowid 只在 FTS 索引里（chunks 已删）；"
                f"不造成静默 0，但会污染 bm25 统计；`index verify --fix` 会一并清理")
    except sqlite3.Error as e:
        out.update({"ok": False, "criterion": "error",
                    "notes": [f"{type(e).__name__}: {str(e)[:160]}"]})
    out["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
    return out


def fts_repair(conn: sqlite3.Connection, *, deep: bool = False,
               clean_orphans: bool = False, log=None) -> dict:
    """按**正确口径**检测失同步并按需 rebuild（v1.48.0 / R50-B1-08 根治 MC02-H3）。

    旧实现（v1.47.0 及以前）：
      `before = COUNT(chunks_fts)`（external-content 表 ⇒ 恒等于内容表行数）
      `if before >= total: return repaired=0`  → 失同步时**永远不修**，检索静默 0。

    新口径：
      · 失同步 = `chunks` 有、`chunks_fts_docsize` 没有的 rowid（便宜、可重复、只读）；
      · `deep=True` 额外跑 fts5 `integrity-check`，报错也触发 rebuild；
      · `clean_orphans=True` 时把"幽灵行"也算触发条件（`index verify --fix` 用）。
    重建用 FTS5 官方 `'rebuild'` 命令（整表回填 + 重置 docsize，一次事务），**有日志**。

    返回键（前 4 个保持向后兼容；`before` 语义已修正为"修复前已索引行数"）：
      before/after/total/repaired/missing_before/missing_after/orphan_before/
      rebuilt/criterion/elapsed_ms/notes
    """
    t0 = time.time()
    out: dict = {"before": None, "after": None, "total": None, "repaired": 0,
                 "missing_before": None, "missing_after": None, "orphan_before": None,
                 "rebuilt": False, "criterion": "", "elapsed_ms": 0, "notes": []}
    if log is None:
        log = print

    def _emit(msg: str) -> None:
        try:
            log(f"[fts] {msg}")
        except Exception:                                          # noqa: BLE001
            pass

    try:
        if not table_exists(conn, "chunks"):
            out.update({"criterion": "unavailable", "notes": ["chunks 表不存在"]})
            return out
        out["total"] = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        if not fts_docsize_available(conn):
            out.update({"criterion": "unavailable",
                        "notes": ["FTS 表缺失：需要 `zjnote index build --rebuild` 重建"]})
            _emit("FTS 表缺失，无法增量修复（需要 index build --rebuild）")
            return out
        out["criterion"] = "docsize-rowid"
        out["before"] = fts_indexed_rows(conn)
        out["missing_before"] = fts_missing_count(conn)
        out["orphan_before"] = fts_orphan_count(conn)
        integrity = fts_integrity_check(conn) if deep else "skipped"
        if integrity.startswith("error"):
            out["notes"].append(f"integrity-check 报错：{integrity}")
        need = bool(out["missing_before"]) or integrity.startswith("error") or \
            bool(clean_orphans and out["orphan_before"])
        if not need:
            out["missing_after"] = out["missing_before"]
            out["after"] = out["before"]
            out["notes"].append("一致：无需修复")
            out["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
            return out
        _emit(f"检测到 FTS 失同步：missing={out['missing_before']} "
              f"orphan={out['orphan_before']} integrity={integrity} "
              f"（chunks={out['total']} indexed={out['before']}）→ 开始 rebuild")
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        conn.commit()
        out["rebuilt"] = True
        out["after"] = fts_indexed_rows(conn)
        out["missing_after"] = fts_missing_count(conn)
        out["repaired"] = max(0, int(out["after"] or 0) - int(out["before"] or 0))
        _emit(f"rebuild 完成：indexed {out['before']}→{out['after']}，"
              f"missing_after={out['missing_after']}，repaired={out['repaired']}，"
              f"耗时 {int((time.time() - t0) * 1000)} ms")
        if out["missing_after"]:
            out["notes"].append(f"rebuild 后仍有 {out['missing_after']} 行失同步（检查 chunks 行是否损坏）")
    except sqlite3.Error as e:
        out["notes"].append(f"{type(e).__name__}: {str(e)[:160]}")
        _emit(f"修复失败：{type(e).__name__}: {e}")
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
    out["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
    return out


REBUILDABLE_TABLES = ("chunks_fts", "chunks", "page_layout", "documents")


def drop_rebuildable(conn: sqlite3.Connection) -> None:
    """重建前清空"可从文件重建"的表。

    注意：**不动 schema_migrations**，也不动触发器所在的其他表；
    这里删掉的 4 张表由 `recreate_rebuildable()` 按当前 schema 重建。
    """
    for t in REBUILDABLE_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {t}")
    conn.commit()
    recreate_rebuildable(conn)


def recreate_rebuildable(conn: sqlite3.Connection) -> None:
    """重建被 drop_rebuildable 删掉的可重建表（含 FTS 与触发器）。"""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, domain TEXT NOT NULL,
          paper_id TEXT NOT NULL, fingerprint TEXT, source_mode TEXT DEFAULT 'native',
          native_ref TEXT, title TEXT, authors_json TEXT, year INTEGER, venue TEXT, doi TEXT,
          arxiv TEXT, bibkey TEXT, status TEXT, tags_json TEXT, added TEXT,
          has_pdf INTEGER DEFAULT 0, has_note INTEGER DEFAULT 0, meta_json TEXT, pdf_path TEXT,
          note_path TEXT, updated_at TEXT,
          -- v1.47.0（B2-01）：重建时**必须**带上这两列，否则 `index build --rebuild`
          -- 之后列消失（schema_migrations 不清理 → 0018 不会重跑），B2-03 回填值全丢。
          -- `migrate()` 的 REQUIRED_COLUMNS 另有一道幂等补齐，两处必须同时保留。
          doc_type TEXT, meta_status TEXT);
        CREATE INDEX IF NOT EXISTS idx_documents_domain ON documents(domain);
        CREATE INDEX IF NOT EXISTS idx_documents_bibkey ON documents(bibkey);
        CREATE TABLE IF NOT EXISTS chunks (chunk_id TEXT PRIMARY KEY, doc_id TEXT,
          source_path TEXT NOT NULL, page INTEGER DEFAULT 0, char_start INTEGER DEFAULT 0,
          char_end INTEGER DEFAULT 0, kind TEXT NOT NULL, source_type TEXT NOT NULL,
          heading TEXT, text TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
        CREATE INDEX IF NOT EXISTS idx_chunks_type ON chunks(source_type);
        CREATE INDEX IF NOT EXISTS idx_chunks_page ON chunks(doc_id, page);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
          text, content='chunks', content_rowid='rowid', tokenize='trigram');
        CREATE TABLE IF NOT EXISTS page_layout (doc_id TEXT NOT NULL, page INTEGER NOT NULL,
          width REAL, height REAL, lines_json TEXT, blocks_json TEXT, built_at TEXT,
          cols_json TEXT, PRIMARY KEY (doc_id, page));
        DROP TRIGGER IF EXISTS chunks_ai;
        DROP TRIGGER IF EXISTS chunks_ad;
        DROP TRIGGER IF EXISTS chunks_au;
        CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
          INSERT INTO chunks_fts(rowid, text) VALUES (new.rowid, new.text); END;
        CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
          INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.rowid, old.text); END;
        CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
          INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
          INSERT INTO chunks_fts(rowid, text) VALUES (new.rowid, new.text); END;
    """)
    conn.commit()



def stats(conn: sqlite3.Connection) -> dict:
    out: dict = {}
    for t in ("documents", "chunks", "page_layout", "notes", "survey_slices", "survey_runs", "llm_cache", "llm_calls"):
        try:
            out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.OperationalError:
            out[t] = None
    try:
        out["by_type"] = {
            r[0]: r[1] for r in conn.execute(
                "SELECT source_type, COUNT(*) FROM chunks GROUP BY source_type").fetchall()
        }
    except sqlite3.OperationalError:
        out["by_type"] = {}
    return out
