-- 版面栏结构：每页存 [{i,x0,x1}] 栏带（归一化坐标）与 kind=gutter/kind=one，
-- 阅读器据此做"单栏条带裁切 / 双栏 L-R 切换 / 通栏块"渲染。
-- lv = 3 起写入（2026-10-30 第三轮）。
ALTER TABLE page_layout ADD COLUMN cols_json TEXT;
