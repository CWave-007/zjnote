"""第二十八轮（v1.29.0）P6/P7：文献池排序与「一周内上新」的判定表。

排序是**用户天天用的东西**，而它的坑都是"看不出错"的那种：
* 同一入库日的文献有 1300+ 篇 —— 没有 tiebreak 时两次请求顺序可能不同，翻页会重复/漏项；
* `year` 有 24 篇为空 —— 升序时它们会跑到最前面，把"最早论文"顶掉；
* "一周内上新"如果前端自己比日期，跨零点/改时钟就会和服务端不一致。

所以这三个语义都抽成纯函数（`app._sort_papers` / `app._mark_new`）并用真实数据形状的用例锁住。
"""
from __future__ import annotations

from datetime import date


def _items():
    return [
        {"doc_id": "ml.a/2501.00001", "added": "2026-11-04", "year": 2024, "title": "beta"},
        {"doc_id": "ml.b/2501.00002", "added": "2026-11-07", "year": None, "title": "Alpha"},
        {"doc_id": "ml.c/2501.00003", "added": "2026-11-04", "year": 2026, "title": "gamma"},
        {"doc_id": "ml.d/2501.00004", "added": "", "year": 2020, "title": "Delta"},
    ]


def test_added_sort_both_directions():
    from zjnote.api.app import _sort_papers
    it = _items()
    _sort_papers(it, "added", "desc")
    assert [x["doc_id"][-5:] for x in it] == ["00002", "00001", "00003", "00004"]
    it = _items()
    _sort_papers(it, "added", "asc")
    assert [x["doc_id"][-5:] for x in it] == ["00001", "00003", "00002", "00004"]


def test_missing_values_always_last():
    """空值不许随方向翻转跑到最前——这是"升序就看见一堆空年份"的根因。"""
    from zjnote.api.app import _sort_papers
    for order in ("asc", "desc"):
        it = _items()
        _sort_papers(it, "year", order)
        assert it[-1]["year"] is None, (order, [x["year"] for x in it])
        it = _items()
        _sort_papers(it, "added", order)
        assert it[-1]["added"] == "", (order, [x["added"] for x in it])


def test_year_and_title_directions():
    from zjnote.api.app import _sort_papers
    it = _items()
    _sort_papers(it, "year", "desc")
    assert [x["year"] for x in it][:3] == [2026, 2024, 2020]
    it = _items()
    _sort_papers(it, "year", "asc")
    assert [x["year"] for x in it][:3] == [2020, 2024, 2026]
    it = _items()
    _sort_papers(it, "title", "asc")
    # 标题按**小写**比较（"Delta" 与 "delta" 不许被分成两段），所以顺序是
    # alpha < beta < delta < gamma —— 不是 ASCII 大小写序（那样 "Delta" 会排在 "beta" 前）。
    assert [x["title"] for x in it] == ["Alpha", "beta", "Delta", "gamma"]


def test_stable_tiebreak_by_doc_id():
    """同一入库日必须按 doc_id 定序：否则两次请求顺序不同，翻页会重复/漏项。"""
    from zjnote.api.app import _sort_papers
    it = _items()
    _sort_papers(it, "added", "desc")
    first = [x["doc_id"] for x in it]
    it = _items()
    _sort_papers(it, "added", "desc")
    assert first == [x["doc_id"] for x in it]
    # 同为 2026-11-04 的两条按 doc_id 升序
    same = [x["doc_id"] for x in it if x["added"] == "2026-11-04"]
    assert same == sorted(same)


def test_is_new_boundary_is_seven_days():
    """判据是"相差 < 7 天"：今天、第 6 天前算新；第 7 天前不算（用户口径"一周内"）。"""
    from zjnote.api.app import _mark_new
    it = [
        {"doc_id": "x0", "added": "2026-11-11"},   # 今天
        {"doc_id": "x6", "added": "2026-11-05"},   # 6 天前
        {"doc_id": "x7", "added": "2026-11-04"},   # 7 天前 → 不算
        {"doc_id": "xbad", "added": "not-a-date"},
    ]
    _mark_new(it, today=date(2026, 11, 11))
    assert [x["is_new"] for x in it] == [True, True, False, False]
    assert all(x["added_ts"] is not None for x in it)
    assert it[3]["added_ts"] == "not-a-date"[:10]


def test_mark_new_idempotent_and_does_not_reorder():
    from zjnote.api.app import _mark_new
    it = _items()
    before = [x["doc_id"] for x in it]
    _mark_new(it, today=date(2026, 11, 11))
    _mark_new(it, today=date(2026, 11, 11))
    assert [x["doc_id"] for x in it] == before
