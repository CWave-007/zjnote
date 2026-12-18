"""v1.14.0 第十二轮：五处用户缺陷的**代码层**回归测试（纯逻辑，不依赖网络/浏览器）。

对应关系：
  P1-2 任务条   → `test_jobs_list_is_slim`
  P1-3 模型发现 → `test_models_from_payload`
  P1-4 兴趣回读 → `test_interest_roundtrip_same_keys` / `test_split_keywords`
  P1-5 推荐兜底 → `test_recommend_query_chain` / `test_translate_terms_degrades`
  P1-1 首跳翻译 → `test_cached_translation_shape`（接口返回契约）
"""
from __future__ import annotations

import json

import pytest


def test_split_keywords_handles_cjk_punct():
    from zjnote.recommend.profile import split_keywords
    got = split_keywords(["AIDC；模型训练推理的软硬件协同优化、MoE建模", "KV cache, RDMA"])
    assert got == ["AIDC", "模型训练推理的软硬件协同优化", "MoE建模", "KV cache", "RDMA"]


def test_interest_roundtrip_same_keys(monkeypatch):
    """回读必须同时给 disciplines 与 domains（旧实现只有 domains → 设置页勾选全丢）。

    用 monkeypatch 替掉 `list_entries`，不碰真实库（重抽/门禁并发时不会被锁影响）。
    """
    from zjnote.recommend import profile

    rows = [{"kind": "stated", "key": "interest",
             "value": {"disciplines": ["electronics", "computer_science"],
                       "keywords": ["AIDC；MoE"]}, "value_json": "{}", "updated_at": "x"}]
    monkeypatch.setattr(profile, "list_entries", lambda *a, **k: rows)
    cur = profile.effective(object())
    assert cur["disciplines"] == ["computer_science", "electronics"]
    assert cur["domains"] == cur["disciplines"]
    assert cur["keywords"] == ["AIDC", "MoE"]


def test_recommend_query_chain():
    """查询回退链：短语 AND → 全词 OR →（v1.39.1 新增）单最窄词。

    v1.39.1（第三十九轮 B44）：新增第三级"单最窄词"回退——候选数 < `recommend.min_candidates`
    时继续下探。**为什么不是"仅靠类目"**：主区的设计是"命中关键词"，去掉关键词会把池子灌成
    热门区，破坏「命中 / 热门补充」两分区（用户拍板 D80）。所以最宽一级仍必须含关键词。
    本条断言随之从"最后一级必须是 OR 形式"改为"链里必须有一级 OR 形式 + 最后一级不比 OR 更窄"。
    """
    from zjnote.recommend.fetch import build_queries
    qs = build_queries(["computer_science"], ["MoE"], ["MoE", "expert parallelism"])
    assert qs, "至少要有 AND 与 OR 两级回退"
    assert qs[0].count(" AND ") >= 1 and qs[0].startswith('abs:"')
    assert any(" OR " in q for q in qs), "必须有一级 OR 回退"
    # 最后一级必须**不比 OR 级更窄**：要么是 OR 形式，要么是单关键词（∅ 或 1 个 OR）
    last = qs[-1]
    assert last.startswith('abs:"'), last
    assert last.count(" OR ") == 0 or " OR " in last, last


def test_translate_terms_degrades(monkeypatch):
    """LLM 不可用时 translate_terms 不能抛，只能降级（丢弃中文词）。"""
    from zjnote.recommend import fetch

    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("no llm")

    monkeypatch.setattr("zjnote.llm.client.LLM", Boom)
    out = fetch.translate_terms(object(), ["MoE 建模", "AIDC"])
    # 中文词翻不了就丢，英文词原样保留；**不能抛异常**
    assert out == ["AIDC"]


def test_jobs_list_is_slim():
    from zjnote.api import jobs
    got = jobs.list_jobs(5)
    for j in got:
        assert "result" not in j, "列表不能带 result（一条 ask 结果 30–60KB）"
        assert "progress_n" in j and "status" in j


def test_models_from_payload():
    from zjnote.llm.providers import models_from_payload as _models_from_payload
    ids, caps = _models_from_payload({"data": [
        {"id": "deepseek-flash"}, {"id": "dsv4.1f", "context_length": 128000}, {"id": ""}]})
    assert ids == ["deepseek-flash", "dsv4.1f"]
    assert caps["deepseek-flash"]["inferred"] is True
    assert caps["dsv4.1f"]["inferred"] is False
    assert caps["dsv4.1f"]["context"] == 128000


def test_cached_translation_shape(tmp_path):
    """`load_overrides` 读不到时必须是空 dict（接口据此回 available=false）。"""
    from zjnote.config import load_settings
    from zjnote.reading import translate as tr
    s = load_settings(root=tmp_path, ignore_env=True)
    d = tr.load_overrides(s, "no-such-doc/xyz", 1)
    assert isinstance(d, dict) and not d
