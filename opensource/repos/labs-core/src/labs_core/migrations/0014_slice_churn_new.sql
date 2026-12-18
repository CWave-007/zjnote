-- 0014_slice_churn_new.sql（v1.32.0 / 第三十一轮）
-- 综述切片行要显示「未纳入 N 篇（红）/ 总数」：
--   churn_new = 当前论文集里**不在**"当前选用版本编译时论文集"中的篇数（新增且未纳入）。
-- 与既有 `churn_sym`（对称差，含被删掉的）不同：用户要看的是"有多少新论文还没进版本"。

ALTER TABLE survey_slices ADD COLUMN churn_new INTEGER;
