"""v1.53.11：TOC 分组误标（49 页/73 卡）的机制回归。

根因：`merge_toc_groups` 把任意 `...`/`……` 当目录证据、把编号正文/纯数字行/短英文词当
目录项 → 表格数值行、图注引导线、正文省略号被并成 `_toc_group`。修复：只认「点线+行尾页码」
强证据；普通页每组至少 1 条强证据；目录页判据不再用裸省略号/空白+数字。
"""
from zjnote.reading import layout


def _b(text, role="body", col=0, y=0.0, x0=0.0, x1=0.5, y1=None, **kw):
    d = {"text": text, "role": role, "col": col,
         "rect": {"x0": x0, "y0": y, "x1": x1, "y1": y + 0.04 if y1 is None else y1}}
    d.update(kw)
    return d


def test_ellipsis_prose_and_numeric_rows_are_not_toc_groups():
    """GeMoE p21 同类：数学/正文里的 `...` + 纯数字表行，不得成组。"""
    blocks = [
        _b("Algorithm"), _b("GeMoE 21"),
        _b("Inputs: A Batch of Tokens X = { x 1 ,x2 ,...x N }, Expert Router R"),
        _b("for i \u2208 { 1, 2 ,...,N} do R norm ( x i) = softmax ( R ( x i))"),
        _b("Method Avgk \u2193 MMMU [61] AI2D [31]"),
        *[_b(t, y=0.1 + i * 0.02) for i, t in enumerate(
            ["31.2", "67.9", "54.2", "41.8", "60.5", "53.5", "72.51", "1105.27",
             "GeMoE", "5.43", "30.5", "67.5", "54.0", "41.1", "60.1", "52.8", "72.26", "1280.80"])],
        _b("token, GeMoE effectively enhances model efficiency and overall performance."),
    ]
    assert layout.merge_toc_groups(blocks) == 0
    assert not any(b.get("_toc_group") for b in blocks)


def test_figure_guide_labels_are_not_toc_groups():
    """流水线图内 `…………` 引导线 + 编号正文，不得触发目录页/成组。"""
    blocks = [
        _b("Comp. Stream \u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026 Gate Plan ----------------------- (wait W idle)"),
        _b("\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026\u2026 -----------------------\u2026\u2026\u2026\u2026\u2026\u2026\u2026"),
        _b("2. As shown in Figure 7, the communication stream dispatches c1 before its expert FFN computation begins."),
        _b("With a sufficient overlap window, expert-parameter reload and replica-gradient transfer can be hidden."),
        _b("Comp. Stream \u2026\u2026\u2026\u2026 Gate Plan", y=0.3),
        _b("Comm. Stream \u2026\u2026\u2026\u2026\u2026", y=0.35),
    ]
    assert layout.merge_toc_groups(blocks) == 0
    assert not any(b.get("_toc_group") for b in blocks)


def test_contents_title_page_still_groups_entries():
    blocks = [_b("Contents", role="title"), _b("1 Introduction", y=0.1), _b("2 Related Work", y=0.15),
              _b("3 Method", y=0.2), _b("4 Experiments", y=0.25), _b("References", y=0.3)]
    n = layout.merge_toc_groups(blocks)
    assert n > 0
    assert blocks[0]["role"] == "title" and blocks[0]["text"] == "Contents"
    grp = [b for b in blocks if b.get("_toc_group")]
    assert len(grp) == 1
    joined = grp[0]["text"]
    for t in ("1 Introduction", "2 Related Work", "3 Method", "4 Experiments", "References"):
        assert t in joined


def test_continuation_page_with_leader_dot_and_page_numbers_groups():
    blocks = [_b("1 Introduction ...... 3", y=0.1), _b("2 Related Work ...... 5", y=0.15),
              _b("3 Method ...... 9", y=0.2), _b("4 Experiments ...... 12", y=0.25)]
    n = layout.merge_toc_groups(blocks)
    assert n == 3
    grp = [b for b in blocks if b.get("_toc_group")]
    assert len(grp) == 1 and grp[0]["_toc_group"] == 4


def test_table_page_is_not_merged_even_with_leader_lines():
    blocks = [_b("1 Introduction ...... 3"), _b("2 Related Work ...... 5"), _b("3 Method ...... 9"),
              _b("x y", role="table")]
    assert layout.merge_toc_groups(blocks) == 0


def test_numeric_rows_only_do_not_group_even_with_pagenum_like_endings():
    """旧 `_TOC_DOTS_RE` 的 `\\s{4,}\\d{1,4}$` 会把“空白+数字”行尾当目录证据。"""
    blocks = [_b(f"row {i}    12", y=0.1 + i * 0.02) for i in range(8)]
    assert layout.merge_toc_groups(blocks) == 0
