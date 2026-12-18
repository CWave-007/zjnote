-- 0010_survey_outlines.sql（v1.28.0，R27-②）
-- 大纲与"综述版本"彻底分家。
--
-- 为什么要这张表（用户 2026-11-09 实测：一次"生成大纲 → 成文"消耗掉 2 个切片版本）：
--   旧实现把大纲也写成 `survey_runs` 的一行（mode='outline'），于是
--     · 版本下拉里混进大纲（history() 不排除 mode='outline'）；
--     · "保留最近 5 版"的额度被大纲吃掉，真版本的 md/json 被 prune() 直接 unlink
--       （实测 tax__computer_science：5 个保留位 = 大纲 2 + 真综述 3，另有 2 个真版本被提前删除）。
--   大纲不是综述版本：它没有 metrics、不参与对比、不该占版本号。
--
-- 语义：每个切片最多一份"当前大纲"（PRIMARY KEY = slug），历史快照留在
--   notes/surveys/outlines/<slug>/<ts>.json（文件是真源，库是可查询的索引）。

CREATE TABLE IF NOT EXISTS survey_outlines (
  slug          TEXT PRIMARY KEY,
  title         TEXT DEFAULT '',
  outline_json  TEXT NOT NULL,          -- 完整大纲（narrative/groups/slug/fingerprint/source…）
  valid         INTEGER DEFAULT 0,      -- 是否通过 validate_outline
  problems_json TEXT DEFAULT '[]',      -- 校验问题（前 12 条）
  papers        INTEGER DEFAULT 0,      -- 生成时的论文数
  fingerprint   TEXT DEFAULT '',        -- 生成时的论文集指纹（用于"是否过期"判断）
  profile       TEXT DEFAULT '',
  model         TEXT DEFAULT '',
  prompt        TEXT DEFAULT '',        -- 用户给的方向提示
  raw_path      TEXT DEFAULT '',        -- 原始 LLM 输出留证（data/qa/outline_raw/…）
  path          TEXT DEFAULT '',        -- 本次大纲的快照文件
  created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_outline_created ON survey_outlines(created_at);
