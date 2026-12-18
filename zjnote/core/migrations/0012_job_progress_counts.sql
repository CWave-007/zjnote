-- 0012_job_progress_counts.sql（v1.30.0 / P4）
-- 任务条要显示"批量翻译中 12/63 篇"这类**结构化**进度，而不是只从 progress 日志里抠最后一句。
--
-- 为什么加列而不是往 progress 里塞字典：`progress` 列是 JSON **数组**（阶段消息），
-- 前端/门禁都在按数组读（`(st.progress||[]).slice(-1)[0]`）；改成对象会直接打崩这些读路径。
-- 所以：日志仍走 `progress[]`，两个计数器单独成列，读写都窄。

ALTER TABLE jobs ADD COLUMN progress_done  INTEGER;
ALTER TABLE jobs ADD COLUMN progress_total INTEGER;
ALTER TABLE jobs ADD COLUMN progress_msg   TEXT;
