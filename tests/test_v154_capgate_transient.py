"""v1.54.0：AI 能力闸对瞬时网络/探活超时放行（任务层报真实错误），配置/鉴权错误仍 409。"""
from __future__ import annotations


def test_cap_gate_transient_passes_all_tasks(monkeypatch):
    from zjnote.api import app as A
    from zjnote.llm import capability

    monkeypatch.setattr(capability, "check", lambda s, tasks, probe=True, timeout=12: {
        "ok": False, "code": "llm_unreachable",
        "error": "LLMError: HTTP 0: TimeoutError: timed out", "tasks": []})
    for tasks in (["ask"], ["notes_gen"], ["recommend"], ["translate"], ["survey_compile"]):
        assert A._cap_gate(tasks) is None, tasks


def test_cap_gate_auth_error_still_409(monkeypatch):
    from zjnote.api import app as A
    from zjnote.llm import capability

    monkeypatch.setattr(capability, "check", lambda s, tasks, probe=True, timeout=12: {
        "ok": False, "code": "llm_auth_failed", "error": "invalid api key", "tasks": []})
    r = A._cap_gate(["ask"])
    assert r is not None and int(getattr(r, "status_code", 0)) == 409
