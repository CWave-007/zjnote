-- 0005: 后台任务持久化 + 问答历史（v1.9.0）
-- 目的：①长任务（推荐/综述/提问）切页不丢、进程重启后仍可回看；
--       ②问答历史落本地库，可回溯到"从哪一段问的"，支持多轮。

CREATE TABLE IF NOT EXISTS jobs (
  job_id     TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  status     TEXT NOT NULL,             -- queued | running | done | error | interrupted
  progress   TEXT,                      -- JSON 数组（阶段消息）
  result_json TEXT,                     -- 结果（小结果直接存；大结果存引用）
  error      TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS ask_threads (
  thread_id  TEXT PRIMARY KEY,
  title      TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS ask_messages (
  msg_id      TEXT PRIMARY KEY,
  thread_id   TEXT NOT NULL,
  role        TEXT NOT NULL,            -- user | assistant
  question    TEXT,
  answer_json TEXT,                     -- 结构化答案（claims/citations/...）
  source_doc  TEXT,                     -- 从阅读器提问时带上的上下文
  source_page INTEGER,
  source_block TEXT,
  source_para  INTEGER,
  model       TEXT,
  cost_usd    REAL,
  latency_ms  INTEGER,
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ask_msg_thread ON ask_messages(thread_id, created_at);
