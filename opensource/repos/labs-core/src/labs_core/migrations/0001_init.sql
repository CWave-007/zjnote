-- zjnote schema v1（2026-10-29）
-- 设计原则：文件是真源，本库可整体重建；唯一不可重建的是「用户笔记」与「综述版本选择」，
--          这两者同时落文件（annotations.md / surveys/history/），删库不丢数据。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- 文档
CREATE TABLE IF NOT EXISTS documents (
  doc_id       TEXT PRIMARY KEY,          -- "<domain>/<paper_id>"
  domain       TEXT NOT NULL,
  paper_id     TEXT NOT NULL,
  fingerprint  TEXT,                      -- meta.json 内容哈希（增量检测）
  source_mode  TEXT DEFAULT 'native',     -- native | adopter(Zotero)
  native_ref   TEXT,
  title        TEXT,
  authors_json TEXT,
  year         INTEGER,
  venue        TEXT,
  doi          TEXT,
  arxiv        TEXT,
  bibkey       TEXT,
  status       TEXT,
  tags_json    TEXT,
  added        TEXT,
  has_pdf      INTEGER DEFAULT 0,
  has_note     INTEGER DEFAULT 0,
  meta_json    TEXT,
  pdf_path     TEXT,
  note_path    TEXT,
  updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_documents_domain ON documents(domain);
CREATE INDEX IF NOT EXISTS idx_documents_bibkey ON documents(bibkey);

-- ---------------------------------------------------------------- 文本块
CREATE TABLE IF NOT EXISTS chunks (
  chunk_id    TEXT PRIMARY KEY,           -- sha1(doc|kind|page|start|end|text)
  doc_id      TEXT,
  source_path TEXT NOT NULL,
  page        INTEGER DEFAULT 0,
  char_start  INTEGER DEFAULT 0,
  char_end    INTEGER DEFAULT 0,
  kind        TEXT NOT NULL,              -- pdf|note|meta|notes|survey|user_note|excerpt
  source_type TEXT NOT NULL,              -- 检索权重用：pdf|note_llm|note_user|excerpt|meta|survey|notes
  heading     TEXT,
  text        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_chunks_type ON chunks(source_type);
CREATE INDEX IF NOT EXISTS idx_chunks_page ON chunks(doc_id, page);

-- FTS5 trigram（中文子串可检索；英文按 trigram 也能命中）
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  text, content='chunks', content_rowid='rowid', tokenize='trigram'
);

-- ---------------------------------------------------------------- 版面（引用高亮 + 阅读器）
CREATE TABLE IF NOT EXISTS page_layout (
  doc_id    TEXT NOT NULL,
  page      INTEGER NOT NULL,
  width     REAL,
  height    REAL,
  lines_json TEXT,                        -- [{no,x0,top,x1,bottom,cs,ce,text}] 归一化坐标
  blocks_json TEXT,                       -- 段落块（阅读器/翻译单元）
  built_at  TEXT,
  PRIMARY KEY (doc_id, page)
);

-- ---------------------------------------------------------------- 用户笔记（不可重建 → 同步落 md）
CREATE TABLE IF NOT EXISTS notes (
  note_id    TEXT PRIMARY KEY,
  doc_id     TEXT,
  kind       TEXT NOT NULL,               -- excerpt | note
  content    TEXT NOT NULL,
  quote      TEXT,
  page       INTEGER,
  char_start INTEGER,
  char_end   INTEGER,
  rects_json TEXT,
  tags_json  TEXT,
  origin     TEXT DEFAULT 'user',         -- user | ai_draft
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_notes_doc ON notes(doc_id);

-- ---------------------------------------------------------------- 综述
CREATE TABLE IF NOT EXISTS survey_slices (
  slug        TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,              -- dom|sub|theme|topic
  domain      TEXT,
  key         TEXT,
  title       TEXT,
  spec_hash   TEXT,
  fingerprint TEXT,
  papers_cnt  INTEGER DEFAULT 0,
  stale       INTEGER DEFAULT 0,
  updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS survey_runs (
  run_id       TEXT PRIMARY KEY,
  slug         TEXT NOT NULL,
  seq          INTEGER NOT NULL,
  mode         TEXT NOT NULL,             -- full|incremental|candidate
  profile      TEXT,
  model        TEXT,
  prompt_version TEXT,
  spec_hash    TEXT,
  input_fingerprint TEXT,
  status       TEXT,                      -- ok|skeleton|failed
  chosen       INTEGER DEFAULT 0,
  pinned       INTEGER DEFAULT 0,
  parent_run   TEXT,
  sections_json TEXT,
  metrics_json TEXT,
  problems_json TEXT,
  tokens_in    INTEGER DEFAULT 0,
  tokens_out   INTEGER DEFAULT 0,
  cost_usd     REAL DEFAULT 0,
  path         TEXT,
  created_at   TEXT,
  doc_ids_json   TEXT,                    -- 本版本覆盖的论文（增量提案判断"哪些是新的"）
  paper_keys_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_slug ON survey_runs(slug, seq DESC);

CREATE TABLE IF NOT EXISTS survey_changes (
  entry_id    TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL,
  slug        TEXT NOT NULL,
  section     TEXT,
  change_type TEXT,                       -- add|modify|flag
  evidence_keys TEXT,
  diff_summary TEXT,
  decision    TEXT DEFAULT 'pending',     -- pending|accepted|rejected|modified
  decided_at  TEXT,
  proposal_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_changes_run ON survey_changes(run_id, decision);

CREATE TABLE IF NOT EXISTS survey_advice (
  advice_id   TEXT PRIMARY KEY,
  slug        TEXT NOT NULL,
  trigger_kind TEXT,                      -- new_papers|venue|milestone|stale
  detail_json TEXT,
  created_at  TEXT,
  dismissed   INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_advice_slug ON survey_advice(slug, dismissed);

-- ---------------------------------------------------------------- LLM 缓存与计量
CREATE TABLE IF NOT EXISTS llm_cache (
  key         TEXT PRIMARY KEY,           -- sha256(task|profile|model|prompt_version|params|payload)
  task        TEXT,
  profile     TEXT,
  model       TEXT,
  prompt_version TEXT,
  ref         TEXT,                       -- inline:<json> 或 blob:<相对路径>
  bytes       INTEGER DEFAULT 0,
  tokens_in   INTEGER DEFAULT 0,
  tokens_out  INTEGER DEFAULT 0,
  cost_usd    REAL DEFAULT 0,
  hits        INTEGER DEFAULT 0,
  pinned      INTEGER DEFAULT 0,
  meta_json   TEXT,
  created_at  TEXT,
  last_hit_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_cache_task ON llm_cache(task);
CREATE INDEX IF NOT EXISTS idx_cache_created ON llm_cache(created_at);

CREATE TABLE IF NOT EXISTS llm_calls (
  call_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  task       TEXT,
  profile    TEXT,
  model      TEXT,
  cached     INTEGER DEFAULT 0,
  ok         INTEGER DEFAULT 1,
  latency_ms INTEGER DEFAULT 0,
  tokens_in  INTEGER DEFAULT 0,
  tokens_out INTEGER DEFAULT 0,
  cost_usd   REAL DEFAULT 0,
  at         TEXT,
  error      TEXT
);
CREATE INDEX IF NOT EXISTS idx_calls_at ON llm_calls(at);
CREATE INDEX IF NOT EXISTS idx_calls_task ON llm_calls(task);

-- ---------------------------------------------------------------- provider 与画像
CREATE TABLE IF NOT EXISTS provider_state (
  profile     TEXT PRIMARY KEY,
  models_json TEXT,
  health      TEXT,                       -- ok | auth_error | unreachable | disabled | unknown
  last_check  TEXT,
  detail      TEXT,
  quality_json TEXT
);

CREATE TABLE IF NOT EXISTS profile_entries (
  entry_id   TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,               -- stated|inferred|confirmed
  key        TEXT,
  value_json TEXT,
  confidence REAL,
  updated_at TEXT
);

-- ---------------------------------------------------------------- 引用核验审计
CREATE TABLE IF NOT EXISTS citation_audit (
  audit_id   TEXT PRIMARY KEY,
  ref        TEXT,                        -- answer_id / run_id
  claim_hash TEXT,
  verdict    TEXT,                        -- strong|weak|unsupported
  method     TEXT,                        -- rule|llm
  evidence_json TEXT,
  at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_cite_ref ON citation_audit(ref);

-- ---------------------------------------------------------------- 元信息
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  version    INTEGER PRIMARY KEY,
  name       TEXT,
  applied_at TEXT
);
