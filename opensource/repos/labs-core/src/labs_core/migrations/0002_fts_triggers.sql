-- zjnote schema v2：FTS 自动同步触发器
-- 为什么需要：v1 靠"每次写入后整表 rebuild"，在 7.7 万块规模下要几十秒，
-- 且并发写入会长时间占锁。改为触发器增量同步后，插入/更新/删除只维护受影响的行。
-- 注意：已有内容需一次性回填（`zjnote index fts-repair`），之后由触发器接管。

DROP TRIGGER IF EXISTS chunks_ai;
DROP TRIGGER IF EXISTS chunks_ad;
DROP TRIGGER IF EXISTS chunks_au;

CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, text) VALUES (new.rowid, new.text);
END;

CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
END;

CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO chunks_fts(rowid, text) VALUES (new.rowid, new.text);
END;
