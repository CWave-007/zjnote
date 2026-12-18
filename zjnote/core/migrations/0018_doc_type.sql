-- 0018_doc_type.sql（第四十九轮 v1.47.0 / B2-01）
--
-- 为什么加这两列（方案 docs/2026-12-08-第四十九轮-…-分析与迭代方案.md §2.2）：
--   现状 `documents` 没有类型列，`meta["type"]` 在两条入库路径上硬编码 "paper"
--   （ingest/import_.py:780、ingest/zotero.py:187）⇒ 全库 1466/1466 都是 paper，
--   学位论文/专著/报告被"静默按论文处理"（引用兜底 arXiv preprint、按 article 必填集校验）。
--   `doc_type` 是**新体系**的类型字段（paper/thesis/book/report/slides/unknown），
--   `meta_status` 是它的可信度状态（pending=待补全/待人工确认；confirmed=判定与元数据都可信）。
--
-- 设计约束（方案 §7.1「正优化」四条件 + task-47 红线）：
--   1) **只加列**：可空、默认 NULL；不改任何既有列、不写任何数据、不动索引/触发器。
--   2) **不回填存量**：现有 1466 篇保持 NULL 是**刻意的**——回填是 B2-03 的受控 CLI
--      （dry-run / apply 两档 + 审计），不能借迁移偷偷改写存量语义。
--   3) 幂等：`store.migrate()` 按 `schema_migrations.version` 去重，重复跑零副作用。
--      （SQLite 没有 `ADD COLUMN IF NOT EXISTS`，与既有 0003/0004 等迁移同一口径。）
--   4) 只读安全：`create_app(readonly=True)` 跳过 `store.migrate`，只读路径不会执行本文件。
--
-- 回滚（只加列 ⇒ 无需数据回滚；如需撤销 schema）：
--   ALTER TABLE documents DROP COLUMN doc_type;      -- SQLite ≥ 3.35
--   ALTER TABLE documents DROP COLUMN meta_status;
--   回滚不丢任何既有字段：本迁移没有读写旧列，也没有改写任何行。

ALTER TABLE documents ADD COLUMN doc_type TEXT;
ALTER TABLE documents ADD COLUMN meta_status TEXT;
