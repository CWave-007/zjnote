-- 0021_job_retry_fields.sql（v1.50.0）
-- retry 的“原任务—新尝试”关联与操作幂等；只加列，不改旧行。
ALTER TABLE jobs ADD COLUMN retry_of TEXT;
ALTER TABLE jobs ADD COLUMN operation_key TEXT;
ALTER TABLE jobs ADD COLUMN attempt_key TEXT;
