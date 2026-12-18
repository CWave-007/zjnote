-- v1.12.0：每日推荐可回溯（本地长期缓存，可删除可回看）
-- 为什么单独建表而不是只留文件：用户要求"历史可回看 + 可删除 + 只保留最近 N 期"，
-- 文件目录缺少"谁在什么时候生成、几条、关键词是什么"的查询面；表与文件双写，
-- 表负责列表/删除/裁剪，文件保留完整 payload（JSON 原样，回看是全信息的）。
CREATE TABLE IF NOT EXISTS recommend_runs (
  day          TEXT PRIMARY KEY,   -- YYYY-MM-DD
  generated_at TEXT NOT NULL,
  items_n      INTEGER NOT NULL DEFAULT 0,
  candidates   INTEGER NOT NULL DEFAULT 0,
  keywords_json TEXT,
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recommend_runs_gen ON recommend_runs(generated_at DESC);
