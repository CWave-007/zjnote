import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zjnote.reading.merge import merge_fragments


def _b(text, col=0, role="body"):
    return {"block_id": "x", "role": role, "col": col, "text": text,
            "rect": {"x0": 0.1, "y0": 0.1, "x1": 0.9, "y1": 0.12},
            "_lines": [{"t": text}], "_spans": [[0, len(text), 0]]}


def test_merges_open_ended_forward():
    out = merge_fragments([_b("half a sentence"), _b("finishes here.")])
    assert len(out) == 1 and out[0]["text"].endswith("here.")


def test_keeps_terminated_blocks():
    out = merge_fragments([_b("done."), _b("next one.")])
    assert len(out) == 2


def test_does_not_cross_columns():
    # 右栏首块以大写开头 = 新段落，不合并
    out = merge_fragments([_b("left open", col=0), _b("Right done.", col=1)])
    assert len(out) == 2


def test_cross_column_continuation_is_flagged_not_merged():
    """换栏续接：**不再合并**，改成给下一块打 `cont_in` 标记（v1.13.0，T1）。

    为什么改：跨栏合并会把两段的 bbox 并成"整幅大矩形"（2609.30914 p1 的 b5 因此覆盖
    x 0.08–0.92 / y 0.41–0.91，把同页 6 个块整个包住，点哪儿都命中它）。
    阅读连续性由卡片顺序 + 「续上栏」标记表达，几何不再硬并。
    """
    out = merge_fragments([_b("between x(i) and", col=0), _b("b_k. A controller scales", col=1)])
    assert len(out) == 2, "换栏续接不应合并成一块"
    assert out[1].get("cont_in") is True
    assert out[1].get("cont_kind") == "col"
    assert out[1]["text"] == "b_k. A controller scales"


def test_hyphen_join():
    out = merge_fragments([_b("serv-"), _b("ice layer.")])
    assert out[0]["text"].startswith("service")
