-- 0011_slice_churn.sql（v1.28.0，R27-⑦）
-- 学科切片的"过期程度"：红 / 黄 / 绿点。
--
-- 为什么要落库而不是现算：
--   `load_papers()` 在这台机器上要 **67 s**（1396 篇 × note.md，走在 9p 上），
--   综述页一打开就现算 = 页面假死。真正发生变化只需要一个时机：
--   论文集合变化时（`slices.register()` 本来就会重建全部切片），以及新版本编译时（`runs.save()`）。
--   所以：**在那两个时机算好，存这里；界面只读。**
--
-- 口径（用户 2026-11-09 要求）：
--   基线 = 当前选用版本（chosen=1，排除 outline）编译时的论文集 `survey_runs.paper_keys_json`；
--   变更率 = |基线 △ 当前| / |基线|（对称差）；
--   ≤5% 绿、5–10% 黄、>10% 红。

ALTER TABLE survey_slices ADD COLUMN base_papers INTEGER DEFAULT 0;
ALTER TABLE survey_slices ADD COLUMN churn_sym   INTEGER DEFAULT 0;
ALTER TABLE survey_slices ADD COLUMN churn_pct   REAL;
ALTER TABLE survey_slices ADD COLUMN churn_at    TEXT;
