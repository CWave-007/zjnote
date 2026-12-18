-- 0015_progress_unit.sql（v1.35.0 / 第三十四轮 · P1）
-- 任务条进度的**单位**。用户 2026-11-15：*"只让重翻了一篇（39 页），但是后台读条显示的是
-- 「批量翻译中 15/39篇」……不要把页错当成篇。"*
-- 后端文案一直是"页"，但前端 `taskState()` 把单位硬编码成"篇"（`${label} ${done}/${total} 篇`），
-- 于是同一句话里既说页又说篇。单位随任务落库，前端只照读，不再自己猜。

ALTER TABLE jobs ADD COLUMN progress_unit TEXT DEFAULT '篇';
