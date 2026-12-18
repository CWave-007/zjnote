"""v1.50.0 / V50-102/104：检查点 v2 序列化 + retry 继承/幂等字段。"""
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
    yield
    with jobs._LOCK:
        jobs._JOBS.clear()
    jobs._RECIPES.clear()
    jobs._TLS.jid = ""


def _wait(jobs, jid, statuses, timeout=6.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in statuses:
            return j
        time.sleep(0.02)
    return jobs.get(jid) or {}


def test_checkpoint_seq_old_write_does_not_overwrite(settings):
    from zjnote.api import jobs
    jobs.bind(settings)

    def work():
        jobs.save_checkpoint({"v": 2, "seq": 2, "total": 3, "items": {"b": True}})
        jobs.save_checkpoint({"v": 2, "seq": 1, "total": 3, "items": {"a": True}})
        return {"ok": True}

    jid = jobs.submit("cp-seq", work)
    _wait(jobs, jid, {"done"})
    j = jobs.get(jid) or {}
    cp = j.get("checkpoint") or {}
    assert cp.get("seq") == 2, cp
    assert cp.get("items") == {"b": True}, cp


def test_retry_inherits_checkpoint_and_records_attempt(settings):
    from zjnote.api import jobs
    jobs.bind(settings)

    def work():
        jobs.save_checkpoint({"v": 2, "total": 2, "items": {"x": True}})
        raise RuntimeError("boom")

    jid = jobs.submit("retry-cp", work, job_key="op-1")
    j = _wait(jobs, jid, {"error"})
    assert j.get("status") == "error", j
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    new = jobs.get(r["job_id"]) or {}
    assert new.get("checkpoint", {}).get("items") == {"x": True}, new
    assert new.get("job_key") == "op-1", new
    assert new.get("retry_of") == jid, new
    assert new.get("operation_key"), new
    # 双击 retry：同一 operation 只允许一个活动 attempt
    r2 = jobs.retry(r["job_id"])
    assert r2.get("ok") is False, r2


def test_resume_without_recipe_is_actionable(settings):
    from zjnote.api import jobs
    jobs.bind(settings)

    def work():
        jobs.save_checkpoint({"v": 2, "total": 1, "items": {}})
        jobs.checkpoint("x", 0, 1)
        return {"ok": True}

    jid = jobs.submit("resume-legacy", work)
    _wait(jobs, jid, {"running"})
    jobs.request_pause(jid)
    j = _wait(jobs, jid, {"paused"})
    if j.get("status") == "paused":
        # 模拟重启：清掉内存配方
        jobs._RECIPES.pop(jid, None)
        r = jobs.resume(jid)
        assert r.get("ok") is False
        assert "重试" in (r.get("error") or "") or "重新发起" in (r.get("error") or "")


def test_retry_can_rebuild_from_factory_after_recipe_loss(settings):
    from zjnote.api import jobs
    jobs.bind(settings)

    def work():
        raise RuntimeError("boom")

    jobs.register_factory("v150-test", lambda spec: {
        "fn": lambda: {"ok": True}, "args": (), "kwargs": {},
        "run": lambda: {"ok": True}, "name": "v150-test", "deadline": None,
        "job_key": "", "retry_spec": {"kind": "v150-test"},
    })
    jid = jobs.submit("v150-test", work, retry_spec={"kind": "v150-test"})
    _wait(jobs, jid, {"error"})
    jobs._RECIPES.pop(jid, None)          # 模拟进程重启：内存配方丢失
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    j = _wait(jobs, r["job_id"], {"done"})
    assert j.get("status") == "done", j
