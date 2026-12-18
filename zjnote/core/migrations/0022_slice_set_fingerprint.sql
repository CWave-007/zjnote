-- v1.53.7（综述可靠性）：大纲「旧论文集」判定改用**论文集集合指纹**。
-- 旧 `fingerprint` 含 note 长度/added/title[:40]，元数据一变就误判「旧论文集」；
-- 新列只哈希排序后的 ckey 集合，专门服务大纲兼容性；旧 metadata 指纹保留给版本输入/审计。
ALTER TABLE survey_slices ADD COLUMN set_fingerprint TEXT;
