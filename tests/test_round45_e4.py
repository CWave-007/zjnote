"""第四十五轮 E4：思考档的 max_tokens 下限（问答空内容的根因之一）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.llm.client import THINKING_MIN_TOKENS, effective_max_tokens   # noqa: E402


def test_thinking_off_keeps_route_value():
    assert effective_max_tokens(3000, "off") == 3000
    assert effective_max_tokens(3000, None) == 3000
    assert effective_max_tokens(3000, "none") == 3000


def test_thinking_on_raises_floor():
    """Kimi-K3 + high + max_tokens=3000 的现场：必须抬到下限。"""
    assert effective_max_tokens(3000, "high") == THINKING_MIN_TOKENS
    assert effective_max_tokens(2000, "low") == THINKING_MIN_TOKENS
    assert effective_max_tokens(3000, "medium") == THINKING_MIN_TOKENS


def test_thinking_on_never_lowers_explicit_large_value():
    assert effective_max_tokens(32000, "high") == 32000


# ---------------------------------------------------------------------------
# 空内容重试计划（E4 下半）
# ---------------------------------------------------------------------------
from zjnote.llm.client import empty_retry_plan      # noqa: E402


def test_plan_for_stop_with_thinking_goes_straight_to_off():
    """Kimi-K3 + high 的现场：必须一次降到 off，而不是降一档到 low。"""
    plan = empty_retry_plan("stop", "high", 8000)
    assert plan and plan[0]["thinking"] == "off", plan
    assert plan[0]["max_tokens"] == 8000


def test_plan_for_length_doubles_and_turns_thinking_off():
    plan = empty_retry_plan("length", "high", 8000)
    assert plan[0]["max_tokens"] == 16000 and plan[0]["thinking"] == "off", plan


def test_plan_without_thinking_doubles_budget():
    plan = empty_retry_plan("stop", "off", 4000)
    assert plan == [{"max_tokens": 8000, "thinking": "off",
                     "why": "空内容→max_tokens×2(8000)"}], plan
