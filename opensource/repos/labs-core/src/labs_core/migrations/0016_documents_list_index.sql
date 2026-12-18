-- 0016_documents_list_index.sql（v1.37.1 / 第三十七轮 · P3）
-- `documents` 的**覆盖索引**。`/api/v1/papers` 要一次取全表 12 个小列，而每行还塞着
-- `meta_json`（全库 2.07 MB）——4 KB 页只放得下两行，实测按主表读 **175 ms**；
-- 走覆盖索引（索引行 ~300 B）降到 **3.3 ms**。同一索引还让 4 处"扫 documents 只取少数列"
-- 的查询从 ~175 ms 降到 <2 ms（`tags_json` 过滤 / `venue LIKE` / `has_pdf=1 ORDER BY doc_id` /
-- `title` 扫描）；`WHERE doc_id=?`、`GROUP BY domain`、`LEFT JOIN` 的计划不变。
--
-- ⚠️ 写成**版本化迁移**而不是放进 `_ensure_columns()`：那里每次启动都会执行一遍 DDL，
-- 在 1.5 GB 库上即使 `IF NOT EXISTS` 也要读 catalog，实测让冷启动多 ~6 ms。
-- 迁移只在首次执行一次（`schema_migrations` 去重）。
CREATE INDEX IF NOT EXISTS idx_documents_list ON documents(
  doc_id, domain, paper_id, title, year, venue, status, tags_json, bibkey,
  added, has_pdf, has_note);
