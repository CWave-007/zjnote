-- 0013_job_key_cancel.sql（v1.31.0 / 第三十轮）
-- ① `job_key`：批量导入的幂等键（同一批文件重复提交时复用同一个任务，不再建第二个）；
-- ② `cancel_requested`：撤销请求标记（协作式取消，在步骤/页边界生效，不强杀线程）。

ALTER TABLE jobs ADD COLUMN job_key TEXT;
ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_jobs_key ON jobs(job_key);
