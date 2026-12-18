"""v1.49.x：后台任务控制面（暂停/继续/重试/失败确认）回归。

只使用 tmp 库（`settings` fixture），不联网、不写真库。
"""
from __future__ import annotations

import time

import pytest


@pytest.fixture(autouse=True)
def _reset_jobs():
    from zjnote.api import jobs
    with jobs._LOCK:
        jobs._JOBS.clear()
        jobs._RETIRED.clear()
        jobs._RETIRED_AT.clear()
    jobs._RECIPES.clear()
    jobs._TLS.jid = ""
    jobs._LAST_BOUND.update({"jid": "", "at": 0.0})
    yield
    with jobs._LOCK:
        jobs._JOBS.clear()
        jobs._RETIRED.clear()
        jobs._RETIRED_AT.clear()
    jobs._RECIPES.clear()
    jobs._TLS.jid = ""


def _wait(jobs, jid, statuses, timeout=8.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in statuses:
            return j
        time.sleep(0.02)
    return jobs.get(jid) or {}


def test_schema_columns_added(settings):
    import sqlite3
    conn = sqlite3.connect(str(settings.db_path))
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    finally:
        conn.close()
    for c in ("pause_requested", "paused_at", "retry_spec_json", "ack_failed",
              "last_progress_at", "checkpoint_json"):
        assert c in cols, f"缺列 {c}"


def test_pause_at_checkpoint_then_resume_from_checkpoint(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    seen = []

    def work():
        cp = jobs.resume_context()
        start = int(cp.get("i") or 0)
        for i in range(start, 8):
            jobs.save_checkpoint({"i": i + 1})
            jobs.checkpoint(f"step {i+1}/8", i + 1, 8)
            seen.append(i)
            time.sleep(0.03)
        return {"ok": True, "steps": len(seen), "resumed_from": start}

    jid = jobs.submit("v149x-pause", work)
    assert _wait(jobs, jid, {"running"})["status"] == "running"
    time.sleep(0.08)
    r = jobs.request_pause(jid)
    assert r.get("ok") is True
    j = _wait(jobs, jid, {"paused"})
    assert j.get("status") == "paused", j
    cp = j.get("checkpoint") or {}
    assert int(cp.get("i") or 0) >= 1
    # 继续：同一 job 从检查点恢复
    rr = jobs.resume(jid)
    assert rr.get("ok") is True, rr
    j2 = _wait(jobs, jid, {"done"})
    assert j2.get("status") == "done", j2
    assert (j2.get("result") or {}).get("ok") is True
    assert seen and seen[-1] == 7


def test_queued_pause_is_immediate(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    blocker = __import__("threading").Event()

    def slow():
        blocker.wait(3)
        return {"ok": True}

    j1 = jobs.submit("v149x-block", slow)
    j2 = jobs.submit("v149x-queued", lambda: {"ok": True})
    r = jobs.request_pause(j2)
    assert r.get("ok") is True
    j = jobs.get(j2)
    assert j.get("status") == "paused"
    blocker.set()
    _wait(jobs, j1, {"done"})


def test_done_with_error_is_reported_as_error(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    jid = jobs.submit("v149x-fail", lambda: {"error": "模型没有输出", "problems": []})
    j = _wait(jobs, jid, {"error", "done"})
    assert j.get("status") == "error"
    assert "模型没有输出" in (j.get("error") or "")


def test_retry_creates_new_job_and_ack(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("first boom")
        return {"ok": True, "n": calls["n"]}

    jid = jobs.submit("v149x-retry", flaky)
    j = _wait(jobs, jid, {"error"})
    assert j.get("status") == "error"
    r = jobs.retry(jid)
    assert r.get("ok") is True and r.get("job_id"), r
    j2 = _wait(jobs, r["job_id"], {"done"})
    assert j2.get("status") == "done"
    assert calls["n"] == 2
    a = jobs.ack_failed(jid)
    assert a.get("ok") is True
    assert jobs.get(jid).get("ack_failed") == 1
