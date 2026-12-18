"""v1.54.0：大纲范围抽样 + 服务端修复/校验契约（D2/D3 回归）。"""
from __future__ import annotations

from zjnote.survey import outline as O


def _papers(n: int = 828):
    return [{"ckey": f"p{i:04d}", "doc_id": f"ml.x/{i:04d}", "title": f"Paper {i}",
             "year": str(2020 + (i % 6)), "tldr": "x", "tags": [], "authors": [],
             "venue": "arXiv", "note": ""} for i in range(n)]


def test_default_scope_samples_60_for_huge_slice():
    ps = _papers(828)
    picked = O.pick_scope_papers(ps, mode="auto")
    assert len(picked) == 60
    assert len({p["ckey"] for p in picked}) == 60
    # 确定性：同日同输入同结果；且跨年份覆盖（不是简单前 60）
    assert picked == O.pick_scope_papers(ps, mode="auto")
    assert len({p["year"] for p in picked}) >= 3


def test_scope_all_and_keys_and_small():
    ps = _papers(828)
    assert len(O.pick_scope_papers(ps, mode="all")) == 828
    ks = [ps[0]["ckey"], ps[100]["ckey"], ps[-1]["ckey"]]
    got = O.pick_scope_papers(ps, mode="keys", keys=ks)
    assert [p["ckey"] for p in got] == ks  # 保持切片顺序
    small = _papers(12)
    assert len(O.pick_scope_papers(small, mode="auto")) == 12


def test_build_outline_scope_consistent_without_llm():
    ps = _papers(828)
    sl = {"slug": "tax__x", "title": "X", "papers": ps}
    out = O.build_outline(None, sl, None, use_llm=False, scope="sample")
    assert out["scope"]["mode"] == "sample"
    assert out["scope"]["count"] == 60 and out["scope"]["total"] == 828
    assert out["papers"] == 828
    allowed = set(out["scope"]["keys"])
    ok, probs = O.validate_outline(out, allowed)
    assert ok, probs
    for g in out["groups"]:
        assert set(g["keys"]) <= allowed


def test_sanitize_unknown_key_kim_case_and_dup_leads_empty_groups():
    allowed = {"a", "b", "c", "d"}
    out = {"narrative": "n", "groups": [
        {"title": "G1", "problem": "p", "keys": ["a", "kim2026bs-spec", "a", "b"],
         "leads": ["a", "kim2026bs-spec", "zzz"]},
        {"title": "G2", "problem": "p", "keys": ["c"], "leads": ["c"]},
        {"title": "G3", "problem": "p", "keys": ["bad"], "leads": ["bad"]},
    ]}
    fixed, repairs = O.sanitize_outline(out, allowed)
    ok, probs = O.validate_outline(fixed, allowed)
    assert ok, probs
    assert [g["keys"] for g in fixed["groups"]] == [["a", "b"], ["c"]]
    assert fixed["groups"][0]["leads"] == ["a"]
    kinds = {r["kind"] for r in repairs}
    assert {"unknown_key", "dup_key", "lead_outside", "empty_group"} <= kinds
    # 原始输入不被原地修改
    assert out["groups"][0]["keys"][1] == "kim2026bs-spec"


def test_sanitize_merges_more_than_8_groups_and_validates():
    allowed = {f"k{i}" for i in range(10)}
    out = {"narrative": "", "groups": [
        {"title": f"G{i}", "problem": "", "keys": [f"k{i}"], "leads": [f"k{i}"]}
        for i in range(10)
    ]}
    fixed, repairs = O.sanitize_outline(out, allowed)
    ok, probs = O.validate_outline(fixed, allowed)
    assert ok, probs
    assert len(fixed["groups"]) == 8
    assert set(fixed["groups"][7]["keys"]) == {"k7", "k8", "k9"}
    assert any(r["kind"] == "too_many_groups" for r in repairs)


def test_scope_keys_never_validate_against_whole_slice():
    ps = _papers(100)
    sl = {"slug": "s", "title": "S", "papers": ps}
    out = O.build_outline(None, sl, None, use_llm=False, scope="sample")
    allowed = set(out["scope"]["keys"])
    full = {p["ckey"] for p in ps}
    # 抽样大纲只在 scope 集合内合法；拿整切片集合校验会把"抽样"误当全量——契约要求按 scope
    assert allowed < full
    assert O.validate_outline(out, allowed)[0]
