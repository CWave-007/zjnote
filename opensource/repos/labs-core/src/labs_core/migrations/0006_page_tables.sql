-- v1.10.0：表格结构缓存（pdfplumber 抽取的 rows×cols，按 lv 失效）
CREATE TABLE IF NOT EXISTS page_tables (
  doc_id TEXT NOT NULL,
  page   INTEGER NOT NULL,
  lv     INTEGER NOT NULL,
  json   TEXT NOT NULL,
  PRIMARY KEY (doc_id, page, lv)
);
