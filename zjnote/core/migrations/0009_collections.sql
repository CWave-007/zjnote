-- 0009_collections.sql（v1.18.0，R17-③）
-- 三张表：手动分类（collections / collection_docs）+ 学科分类落库（doc_tax）。
--
-- 为什么不是给 documents 加列：
--   · 一篇论文可以同时属于多个手动分类 → 必须多对多；
--   · 学科分类是"可解释 + 可手改 + 可重算"的派生结果，跟元数据不是一回事，
--     自动重分类时只覆盖 source='auto' 的行，手改（source='manual'）永久保留；
--   · documents.domain 保持原义（**归档目录**），1405 篇不搬目录（用户 R17 决策 3）。

CREATE TABLE IF NOT EXISTS collections (
  slug        TEXT PRIMARY KEY,          -- 稳定 ID（进入综述切片 slug：col--<slug>）
  name        TEXT NOT NULL,             -- 用户命名的研究分类
  note        TEXT DEFAULT '',           -- 这一类是什么（给人和 LLM 的背景）
  prompt      TEXT DEFAULT '',           -- 写综述时的额外指令（系统提示词会带上）
  kind        TEXT DEFAULT 'manual',     -- manual | migrated（旧分类转换而来）
  sort        INTEGER DEFAULT 0,
  created_at  TEXT,
  updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS collection_docs (
  slug     TEXT NOT NULL,
  doc_id   TEXT NOT NULL,
  added_at TEXT,
  PRIMARY KEY (slug, doc_id)
);
CREATE INDEX IF NOT EXISTS idx_cdoc_doc ON collection_docs(doc_id);

CREATE TABLE IF NOT EXISTS doc_tax (
  doc_id     TEXT PRIMARY KEY,
  discipline TEXT,                       -- 门类 slug（如 computer_science）
  field      TEXT,                       -- 一级 slug（如 networks）
  topic      TEXT,                       -- 主方向 slug（如 net.dc-network）
  topics_json TEXT,                      -- 并列方向（multi 时多个；主方向在前）
  status     TEXT,                       -- classified | multi | pending_topic | unclassified
  confidence REAL DEFAULT 0,
  reason     TEXT DEFAULT '',
  source     TEXT DEFAULT 'auto',        -- auto | manual
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_doctax_topic ON doc_tax(topic);
CREATE INDEX IF NOT EXISTS idx_doctax_status ON doc_tax(status);

-- 旧分类（文件夹 domain / 标签 / 旧综述切片）→ 手动分类的迁移记录，
-- 让"哪些旧分类被转换成了手动分类"可追溯（用户 R17 决策 2：旧切片全部保留）。
CREATE TABLE IF NOT EXISTS legacy_map (
  kind      TEXT NOT NULL,               -- tag | slice | domain
  key       TEXT NOT NULL,
  target    TEXT NOT NULL,               -- 映射到的 taxonomy 路径或 col--<slug>
  note      TEXT DEFAULT '',
  at        TEXT,
  PRIMARY KEY (kind, key)
);
