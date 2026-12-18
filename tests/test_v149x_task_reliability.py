"""v1.49.x：推荐总预算/部分结果 + 任务失败语义（离线，使用 tmp 库）。"""
from __future__ import annotations

import pytest


def test_recommend_budget_returns_partial_not_silent_hang(settings, monkeypatch):
    from zjnote.recommend import rank, fetch

    # 全部外网依赖都本地化：不联网、不跑经典
    monkeypatch.setattr(fetch, "translate_terms", lambda *_a, **_k: [])
    monkeypatch.setattr(fetch, "build_query", lambda domains, keywords: ("", []))
    monkeypatch.setattr(fetch, "build_queries", lambda *_a, **_k: ["q1", "q2"])
    monkeypatch.setattr(fetch, "search", lambda *_a, **_k: [])
    monkeypatch.setattr(rank, "fill_supplement", lambda *_a, **_k: [])
    import zjnote.recommend.classics as classics
    monkeypatch.setattr(classics, "pick", lambda *_a, **_k: {"items": [], "evidence": []})

    out = rank.run_daily(settings, limit=2, force=True, day="2099-01-01", deadline_s=0.0)
    assert out["partial"] is True
    assert out["deadline_exceeded"] is True
    assert out["items"] == []
    assert out["day"] == "2099-01-01"


def test_job_result_with_error_is_status_error(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    try:
        jid = jobs.submit("v149x-survey-fail", lambda: {"error": "模型没有任何可用输出"})
        for _ in range(200):
            j = jobs.get(jid) or {}
            if j.get("status") in ("error", "done"):
                break
            __import__("time").sleep(0.02)
        j = jobs.get(jid) or {}
        assert j.get("status") == "error"
        assert "模型没有任何可用输出" in (j.get("error") or "")
    finally:
        with jobs._LOCK:
            jobs._JOBS.clear()
