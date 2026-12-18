-- 0017_page_layout_lv_scan.sql（第四十四轮 v1.44.3）
-- `page_layout` 的**覆盖索引**，专治 `qa tasks` 里 `_pages_lv21` 的那句扫描：
--   SELECT doc_id, page FROM page_layout WHERE lv>=21 ORDER BY doc_id, page
-- 现场（时间采样栈 13 次采样里 12 次落在这一句）：旧计划走主键索引
-- （`sqlite_autoindex_page_layout_1`）**回表**取 lv 再过滤 → 实测 **12,739 ms**；
-- 建 `(doc_id, page, lv)` 覆盖索引后计划变 `SCAN … USING COVERING INDEX` → **31 ms（≈410×）**。
-- 注意：索引列序必须**匹配 ORDER BY 前缀**（doc_id, page），把 lv 放最后才能既覆盖又免排序；
-- 先建过一版 `(lv, doc_id, page)`，计划器不采用（仍需临时排序），已删除。
CREATE INDEX IF NOT EXISTS idx_page_layout_doc_page_lv ON page_layout(doc_id, page, lv);
DROP INDEX IF EXISTS idx_page_layout_lv_doc_page;
