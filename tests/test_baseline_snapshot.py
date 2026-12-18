"""第二十八轮（v1.29.0）P0：基线快照与退化比对的单元测试。

这些测试只看**判定逻辑**（扁平化、方向表、合并语义），不碰真实库、不跑门禁——
目的是让"防止性能退化"这件事本身有回归保护：万一有人把 `LOWER_BETTER` 里的键
挪出去，`--diff` 就会把退化报成改善，而那种错**在日后的读数里看不出来**。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "baseline_snapshot", ROOT / "scripts" / "baseline_snapshot.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["baseline_snapshot"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_flatten_only_numbers():
    bs = _load()
    flat = bs._flatten({"a": 1, "b": {"c": 2.5, "d": "x"}, "e": [1, 2], "f": True})
    assert flat == {"a": 1.0, "b.c": 2.5}
    # 布尔不是数字（否则 `True` 会被当成 1 参与退化判定）
    assert "f" not in flat


def test_direction_table_matches_intent():
    bs = _load()
    # 越高越好
    for k in ("recall", "cover", "fresh_rate", "zh_rate", "render_zh_rate", "prose_zh_rate"):
        assert bs._dir(k) == 1, k
    # v1.38.1（⑨ 复盘）：**`sidecars` 段整体不给方向** —— 它的分母（图内文字条目）随版面
    # 管线重划，实测 v1.37.1→v1.38.1：条目 1149→1123、`zh_rate` 0.3185→0.3001，而同时
    # 读写层 `reader.visible_zh` 是 +4。给它方向就变成每轮 20 项假红（实测 v1.38.0 收口）。
    for k in ("sidecars.total.visible_zh", "sidecars.total.renderable",
              "sidecars.total.zh_rate", "sidecars.total.prose_missing",
              "sidecars.total.garbage"):
        assert bs._dir(k) == 0, k
    # 同名键按 section 区分：`reader.visible_zh` 是"用户真能读到多少块"，仍然判方向
    assert bs._dir("reader.total.visible_zh") == 1
    assert bs._dir("reader.total.junk_prose") == -1
    assert bs._dir("reader.total.visible") == 0
    # v1.37.1：构成类指标不判方向 —— 去重/合并/拆分都会改变条数，
    # 判方向会把 `_dedupe_texts` 删掉 1 条重复误报成"退化"。
    for k in ("texts", "with_zh", "regions", "cards"):
        assert bs._dir(k) == 0, k
    # 越低越好（缺陷计数与几何/译文质量项仍然判方向 —— 判定域收缩到"稳定口径"，
    # 不是取消判定：`fig_recall` / `fig_trans_quality` / `reader` 都还在判）
    for k in ("cards_body_2plus", "hidden_translated", "missing_zh",
              "garbled", "empty", "cards_with_caption",
              "fig_trans_quality.summary.hi_src", "fig_recall.summary.cards_with_body"):
        assert bs._dir(k) == -1, k
    # `hidden_*` 现在都落在 `sidecars` 段（分母不稳）⇒ 不判方向
    assert bs._dir("hidden_zh") == -1          # 无 section 前缀时按表判，保留旧语义
    assert bs._dir("sidecars.total.hidden_zh") == 0
    # v1.37.1：旧口径退役（99% 是误报，且漏掉最大的 merged 一类）；`wide_zh_only`
    # 衡量的是"宽但照画"的构成，**不许**给方向——给它方向就会把正常增长报成退化。
    assert bs._dir("wide_zh") == 0
    assert bs._dir("wide_zh_only") == 0
    # 时延类：`cold` / `warm1` 这类**末段就是时延语义**的键也必须判成"越低越好"
    # （最初写成 0，被 `test_diff_reports_regress_in_both_directions` 抓出来：
    #  那样服务变慢永远不会报退化，正好漏掉本轮最关心的性能项）
    # cold 是单次采样且取决于 daemon 启动时序（同一库实测 0.033 vs 0.109），不判方向
    assert bs._dir("settings_page.cold") == 0
    # v1.37.1：**单次 warmN 采样不给方向**（抖动 1–3 ms 就能把 0.011→0.012 报成退化；
    # 实测那 5 项"性能退化"在严格 A/B 下是 ±0.3 ms 噪声）。判退化只认中位。
    assert bs._dir("perf.cache_page.warm1") == 0
    # v1.38.1：中位也被机器噪声抬高（实测批间跨度 15–26%），改为**只判 `warm_best`**
    # （9 次 warm 里最快的一次；时延受压是单边效应，最快那次才是服务真实耗时的估计）。
    assert bs._dir("perf.cache_page.warm_median") == 0
    assert bs._dir("perf.cache_page.warm_best") == -1
    assert bs._dir("publish_ms") == -1
    assert bs._dir("reader_latency") == -1
    # 未知键不判方向（宁可少判，也不许瞎判）
    assert bs._dir("some_new_metric") == 0


def test_diff_reports_regress_in_both_directions():
    bs = _load()
    base = {"reader": {"total": {"visible_zh": 363, "junk_prose": 34}},
            "fig_recall": {"summary": {"cards_body_2plus": 0}},
            "fig_trans_quality": {"summary": {"cover": 0.62}},
            "perf": {"settings_page": {"warm_best": 0.476}}}
    cur = {"reader": {"total": {"visible_zh": 359, "junk_prose": 37}},   # 两个都变差
           "fig_recall": {"summary": {"cards_body_2plus": 2}},          # 变差
           "fig_trans_quality": {"summary": {"cover": 0.51}},           # 变差
           "perf": {"settings_page": {"warm_best": 1.9}}}               # 变慢
    d = bs.diff(base, cur)
    keys = {r["key"] for r in d["regress"]}
    # 这一组就是 v1.38.1 实际发生过的回滚场景（⑨ 关掉 → 4 段正文消失）：
    assert "reader.total.visible_zh" in keys
    assert "reader.total.junk_prose" in keys
    assert "fig_recall.summary.cards_body_2plus" in keys
    assert "fig_trans_quality.summary.cover" in keys
    assert "perf.settings_page.warm_best" in keys
    assert not d["better"]

    # 反向：变好必须报 better，不许报 REGRESS
    d2 = bs.diff(cur, base)
    keys2 = {r["key"] for r in d2["better"]}
    assert "reader.total.visible_zh" in keys2
    assert not d2["regress"]


def test_diff_skips_volatile_fields():
    """`seconds` / `generated_at` 这类字段每跑一次都不同，必须排除，否则每轮都红。"""
    bs = _load()
    d = bs.diff({"fig_recall": {"seconds": 100, "x": 1}},
                {"fig_recall": {"seconds": 999, "x": 1}})
    assert not d["regress"] and not d["better"] and not d["changed"]


def test_diff_ignores_missing_blocks():
    """补采时用 `--no-cards`：当前快照没有 cards 块，不许因此报退化/变化。"""
    bs = _load()
    base = {"cards": {"total_cards": 29}, "sidecars": {"total": {"texts": 980}}}
    cur = {"sidecars": {"total": {"texts": 980}}}
    d = bs.diff(base, cur)
    assert not d["regress"] and not d["changed"]
