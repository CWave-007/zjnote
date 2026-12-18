-- 0020_jobs_control.sql（v1.49.x / 可用性迭代）
-- 后台任务控制面：暂停/继续/重试/失败确认 + 检查点。
-- 只加列，不改旧列、不重写旧行；老库由 store.REQUIRED_COLUMNS 幂等补齐。
--
-- 回滚（只加列）：
--   ALTER TABLE jobs DROP COLUMN pause_requested;
--   ALTER TABLE jobs DROP COLUMN paused_at;
--   ALTER TABLE jobs DROP COLUMN retry_spec_json;
--   ALTER TABLE jobs DROP COLUMN ack_failed;
--   ALTER TABLE jobs DROP COLUMN last_progress_at;
--   ALTER TABLE jobs DROP COLUMN checkpoint_json;

ALTER TABLE jobs ADD COLUMN pause_requested INTEGER DEFAULT 0;
ALTER TABLE jobs ADD COLUMN paused_at TEXT;
ALTER TABLE jobs ADD COLUMN retry_spec_json TEXT;
ALTER TABLE jobs ADD COLUMN ack_failed INTEGER DEFAULT 0;
ALTER TABLE jobs ADD COLUMN last_progress_at TEXT;
ALTER TABLE jobs ADD COLUMN checkpoint_json TEXT;
