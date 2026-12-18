-- v1.13.0：推荐**跨期去重**（用户 2026-11-02 第 3 条）
-- 现象：10-30 与 10-31 两期推荐几乎完全相同（只分数有微小差异）。
-- 根因：候选池按 submittedDate 取最新 60 条，每天新增相关论文很少；且只排除"已在库"，
--       没有"最近推荐过"的记忆。此表记录每篇论文最近一次被推荐的时间，用于 30 天抑制。
CREATE TABLE IF NOT EXISTS recommend_seen (
  arxiv_id   TEXT PRIMARY KEY,
  first_day  TEXT NOT NULL,
  last_day   TEXT NOT NULL,
  times      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_recommend_seen_last ON recommend_seen(last_day DESC);
