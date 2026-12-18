"""第 37 轮（v1.37.1）M1/M3：`merged` 判据与"译文可见性"口径的回归保护。

三件事必须有测试锁住，否则日后任何人一改就会静默退化：

  ① `mark_merged_texts()` **跳过** `snap=="words"` 的条目（M1）——
     并且**为此不解析 PDF 词层**（性能前置检查，见函数注释）；
  ② 需要判定时（存在 `snap!=words` 的条目）它**仍然**读词层并正经判定；
  ③ `baseline_snapshot.hidden_reason()` 与前端 `rail.js::_notLabel` 逐条同口径 ——
     特别是"宽但扁"必须判为**可见**（旧 `wide_zh` 的 99% 误报就出在这里）。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _bs():
    spec = importlib.util.spec_from_file_location(
        "baseline_snapshot", ROOT / "scripts" / "baseline_snapshot.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["baseline_snapshot"] = mod
    spec.loader.exec_module(mod)
    return mod


_OK = {"source": "Hello World", "target": "你好世界", "target_lang": "zh",
       "box_page": [0.1, 0.1, 0.2, 0.112]}


# ---------------------------------------------------------------- ③ 可见性口径


def test_hidden_reason_mirrors_frontend():
    bs = _bs()
    assert bs.hidden_reason(_OK) is None
    assert bs.hidden_reason({**_OK, "merged": True}) == "merged"
    assert bs.hidden_reason({**_OK, "box_empty": True}) == "box_empty"
    assert bs.hidden_reason({**_OK, "garbage": True}) == "garbage"
    assert bs.hidden_reason({**_OK, "kind": "garbage"}) == "garbage"
    assert bs.hidden_reason({**_OK, "source": "5"}) == "no_latin"
    assert bs.hidden_reason({**_OK, "snap": "unlocated"}) == "unlocated"
    assert bs.hidden_reason({**_OK, "box_page": None}) == "badbox"
    assert bs.hidden_reason({**_OK, "box_page": [0.2, 0.1, 0.2, 0.112]}) == "badbox"


def test_wide_but_flat_is_visible():
    """`w>0.28` 但 `h<=0.045` ⇒ 前端照画（旧 `wide_zh` 把它算成"画不出来"）。"""
    bs = _bs()
    wide_flat = {**_OK, "box_page": [0.1, 0.1, 0.42, 0.113]}      # w=0.32, h=0.013
    assert bs.hidden_reason(wide_flat) is None
    wide_tall = {**_OK, "box_page": [0.1, 0.1, 0.42, 0.20]}       # w=0.32, h=0.10
    assert bs.hidden_reason(wide_tall) == "wide_tall"


def test_merged_takes_priority_over_wide():
    """一条同时 merged 又宽高的，归 `merged`（前端 `_notLabel` 也是先判 merged）。"""
    bs = _bs()
    t = {**_OK, "merged": True, "box_page": [0.1, 0.1, 0.5, 0.20]}
    assert bs.hidden_reason(t) == "merged"


# ---------------------------------------------------------------- ①② merged 判据


def _fake_regions(snap: str) -> list[dict]:
    return [{"region_id": "r0", "texts": [
        {"source": "Alpha Beta", "target": "甲乙", "snap": snap,
         "box_page": [0.10, 0.10, 0.30, 0.115]}]}]


def test_merged_tightens_word_snapped_box(monkeypatch):
    """已吸附条目 + 框内有洞 ⇒ **收紧框**（不隐藏）。

    这正是本轮 M1 的安全形态：框里那个洞是 `_snap_to_words` 的连续切片把**不属于这条文字
    的词**并进包围盒造成的；收紧到真正消费掉 source 字符的词之后就贴合了，不需要隐藏。
    """
    from zjnote.reading import figures as FG
    from zjnote.reading import pdfsrc as _src
    monkeypatch.setattr(FG, "_pdf_of", lambda *a, **k: "/tmp/none.pdf")
    monkeypatch.setattr(_src, "words", lambda *a, **k: [
        {"x0": 0.10, "y0": 0.10, "x1": 0.14, "y1": 0.115, "t": "Alpha"},
        {"x0": 0.15, "y0": 0.10, "x1": 0.22, "y1": 0.115, "t": "Beta"},
        {"x0": 0.30, "y0": 0.10, "x1": 0.38, "y1": 0.115, "t": "noise"},   # 被并进框的邻居
    ])
    regs = [{"region_id": "r0", "texts": [
        {"source": "Alpha Beta", "target": "甲乙", "snap": "words",
         "box_page": [0.10, 0.10, 0.38, 0.115]}]}]        # 原框一直伸到 noise 末尾
    assert FG.mark_merged_texts(None, "d/p", 1, regs) == 0
    t = regs[0]["texts"][0]
    assert t.get("merged") is None                        # 不许隐藏
    assert t.get("box_tightened") is True
    assert t["box_page"] == [0.1, 0.1, 0.22, 0.115]        # 只到 Beta 的右边界


def test_merged_keeps_hidden_when_tighten_fails(monkeypatch):
    """收紧算不出来（词层对不上 source）⇒ **退回旧行为**：保持原框 + 标 merged。

    安全阀的意义：宁可少画一条，也不许拿半截框去画（"悬停 A 弹出 B"）。
    """
    from zjnote.reading import figures as FG
    from zjnote.reading import pdfsrc as _src
    monkeypatch.setattr(FG, "_pdf_of", lambda *a, **k: "/tmp/none.pdf")
    monkeypatch.setattr(_src, "words", lambda *a, **k: [
        {"x0": 0.10, "y0": 0.10, "x1": 0.14, "y1": 0.115, "t": "zzz"},
        {"x0": 0.30, "y0": 0.10, "x1": 0.38, "y1": 0.115, "t": "qqq"},
    ])
    regs = [{"region_id": "r0", "texts": [
        {"source": "Alpha Beta", "target": "甲乙", "snap": "words",
         "box_page": [0.10, 0.10, 0.38, 0.115]}]}]
    assert FG.mark_merged_texts(None, "d/p", 1, regs) == 1
    t = regs[0]["texts"][0]
    assert t.get("merged") is True
    assert t["box_page"] == [0.10, 0.10, 0.38, 0.115]      # 原框一字不动
    assert not t.get("box_tightened")


def test_merged_still_judges_when_unsnapped(monkeypatch):
    """存在 `snap!=words` 的条目 ⇒ 仍要读词层并判定（不能因为 M1 就把功能砍了）。"""
    from zjnote.reading import figures as FG
    from zjnote.reading import pdfsrc as _src
    seen = {"pdf": 0}
    monkeypatch.setattr(FG, "_pdf_of", lambda *a, **k: (seen.__setitem__("pdf", seen["pdf"] + 1),
                                                       "/tmp/none.pdf")[1])
    # 框内两个词、中间一个 6% 页宽的大洞 ⇒ 判并框
    monkeypatch.setattr(_src, "words", lambda *a, **k: [
        {"x0": 0.10, "y0": 0.10, "x1": 0.14, "y1": 0.115, "t": "Alpha"},
        {"x0": 0.20, "y0": 0.10, "x1": 0.30, "y1": 0.115, "t": "Beta"}])
    regs = _fake_regions("ocr")
    assert FG.mark_merged_texts(None, "d/p", 1, regs) == 1
    assert seen["pdf"] == 1
    assert regs[0]["texts"][0]["merged"] is True
    assert regs[0]["texts"][0]["merged_axis"] == "x"


def test_merged_no_words_returns_zero(monkeypatch):
    """词层为空（纯位图图区）⇒ 不标记，也不炸。"""
    from zjnote.reading import figures as FG
    from zjnote.reading import pdfsrc as _src
    monkeypatch.setattr(FG, "_pdf_of", lambda *a, **k: "/tmp/none.pdf")
    monkeypatch.setattr(_src, "words", lambda *a, **k: [])
    regs = _fake_regions("ocr")
    assert FG.mark_merged_texts(None, "d/p", 1, regs) == 0
    assert "merged" not in regs[0]["texts"][0]
