-- 版面抽取器版本号：抽取算法变更后，可据此只重抽"旧版本"的页面。
-- 2 = 2026-10-29 起启用"双栏栏缝检测 + 按栏阅读顺序"的抽取器。
ALTER TABLE page_layout ADD COLUMN lv INTEGER DEFAULT 0;
