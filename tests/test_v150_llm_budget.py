"""v1.50.0 / V50-201/202：真实 budget 记账 + 持续截断失败（不 mock 预算模块）。"""
from __future__ import annotations

import sqlite3

import pytest


def _fake_llm(settings, responses):
    from zjnote.llm.client import LLM
    llm = LLM(settings)
    seq = list(responses)

    def fake(profile, model, messages, *, thinking, temperature, max_tokens,
             json_mode, timeout, deadline_s=None):
        if not seq:
            raise AssertionError("unexpected extra request")
        text, finish = seq.pop(0)
        return {"model": model,
                "choices": [{"message": {"content": text}, "finish_reason": finish}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                          "total_tokens": 150}}
    llm._request = fake
    return llm


def _call_rows(settings):
    c = sqlite3.connect(str(settings.db_path))
    try:
        return c.execute("SELECT task, ok, tokens_in, tokens_out FROM llm_calls").fetchall()
    finally:
        c.close()


def test_each_truncation_attempt_is_recorded_and_usage_sums(settings):
    from zjnote.llm import budget
    llm = _fake_llm(settings, [("半截正文", "length"), ("完整正文", "stop")])
    res = llm.chat("ask", [{"role": "user", "content": "q"}], use_cache=False)
    assert res.text == "完整正文"
    rows = _call_rows(settings)
    assert len(rows) == 2, rows
    assert all(r[1] == 1 for r in rows), rows
    assert res.usage["prompt_tokens"] == 200
    assert res.usage["completion_tokens"] == 100


def test_persistent_length_raises_and_does_not_cache(settings):
    from zjnote.llm.client import LLMError
    llm = _fake_llm(settings, [("截断1", "length"), ("截断2", "length")])
    with pytest.raises(LLMError):
        llm.chat("ask", [{"role": "user", "content": "q"}], use_cache=True)
    rows = _call_rows(settings)
    assert len(rows) == 2, rows
    # 失败样本不得进入 LLM 缓存：缓存表应没有这次请求的完整结果
    c = sqlite3.connect(str(settings.db_path))
    try:
        n = c.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0]
    finally:
        c.close()
    assert n == 0, f"失败样本被缓存了：{n} 条"


def test_explicit_user_max_tokens_is_hard_cap(settings):
    """V50-203：用户显式上限不得被动态地板/思考下限突破。"""
    from zjnote.llm.client import LLM
    seen = []
    settings.raw["routes"] = dict(settings.raw.get("routes") or {})
    settings.raw["routes"]["ask"] = dict(settings.raw["routes"].get("ask") or {},
                                         max_tokens=1234, thinking="high")
    settings.raw["_routes_explicit"] = ["ask"]
    llm = LLM(settings)

    def fake(profile, model, messages, *, thinking, temperature, max_tokens,
             json_mode, timeout, deadline_s=None):
        seen.append(max_tokens)
        return {"model": model,
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    llm._request = fake
    llm.chat("ask", [{"role": "user", "content": "q"}], use_cache=False)
    assert seen and max(seen) <= 1234, seen


def test_response_format_400_fallback_records_both_attempts(settings):
    from zjnote.llm.client import LLM, LLMError
    seen = []

    def fake(profile, model, messages, *, thinking, temperature, max_tokens,
             json_mode, timeout, deadline_s=None):
        seen.append(json_mode)
        if len(seen) == 1:
            raise LLMError("HTTP 400: response_format unsupported", status=400,
                           body="response_format")
        return {"model": model,
                "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 2}}

    llm = LLM(settings)
    llm._request = fake
    data, res = llm.chat_json("ask", [{"role": "user", "content": "q"}],
                              json_mode=True, use_cache=False)
    assert data == {"ok": True}
    assert seen == [True, False]
    assert len(_call_rows(settings)) == 2


def test_budget_exhausted_before_second_attempt(settings):
    import pytest
    from zjnote.llm import budget
    from zjnote.llm.client import LLM

    settings.raw["budget"] = dict(settings.raw.get("budget") or {},
                                  daily_tokens=1, on_exceed="refuse")
    seen = []

    def fake(profile, model, messages, *, thinking, temperature, max_tokens,
             json_mode, timeout, deadline_s=None):
        seen.append(1)
        return {"model": model,
                "choices": [{"message": {"content": "截断"}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 100}}

    llm = LLM(settings)
    llm._request = fake
    with pytest.raises(budget.BudgetExceeded):
        llm.chat("ask", [{"role": "user", "content": "q"}], use_cache=False)
    assert len(seen) == 1, seen
