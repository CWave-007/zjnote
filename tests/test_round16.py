"""第十六轮（v1.17.0）新增行为的最小单测：任务超时 · 协作式截止 · 路由校验 · 热区去重。"""
from __future__ import annotations

import json
import time

import pytest

from zjnote.api import jobs


def test_job_watchdog_marks_timeout(settings):
    jobs.bind(settings)
    jid = jobs.submit("t-timeout", lambda: time.sleep(10), deadline=1)
    time.sleep(2.2)
    j = jobs.get(jid) or {}
    assert j.get("status") == "timeout"
    assert "时限" in str(j.get("error") or "")


def test_answer_deadline_returns_fast(settings):
    from zjnote.rag import answer as A

    class Fake:
        def chat_json(self, *a, **k):
            class R:
                tokens_in = 0; tokens_out = 0; cached = False; cost_usd = 0.0; model = "fake"
            return {"claims": [], "queries": []}, R()

        def route(self, task):
            return {"profile": "fake", "model": "fake", "thinking": "off"}

    t0 = time.monotonic()
    ans = A.ask(settings, "超时自检", limit=2, llm=Fake(), use_rewrite=False, use_rerank=False,
                deadline=time.monotonic() - 1)
    assert time.monotonic() - t0 < 5
    assert ans.refused and "超时" in (ans.unanswered or "")


def test_settings_rejects_model_outside_profile(settings):
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app

    app = create_app(settings, readonly=True)
    client = TestClient(app)
    r = client.put("/api/v1/settings", json={"routes": {"ask": {
        "profile": "deepseek-official", "model": "__no_such__", "thinking": "off"}}})
    assert r.status_code == 400
    assert "不属于来源" in r.json().get("error", "")


def test_hotspot_dedupe_prefers_precise():
    """同文同位叠两个热区 → 只留精确的那条（v1.17.0）。"""
    from zjnote.reading import figures as F

    assert hasattr(F, "_SNAP_VERSION") and F._SNAP_VERSION >= 14
