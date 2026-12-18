"""v1.54.0：已暂停任务可立即撤销（用户侧实测：暂停后点撤销仍停在 paused）。"""
from __future__ import annotations
import threading
import time


def test_cancel_paused_job_transitions_to_cancelled():
    from zjnote.api import jobs

    started = threading.Event()
    release = threading.Event()

    def fn():
        started.set()
        release.wait(5)
        jobs.checkpoint("step 2", 1, 2)      # 触发 JobPaused
        return {"ok": True}

    jid = jobs.submit("audit-pause-cancel", fn)
    assert started.wait(5), "任务未启动"
    assert jobs.request_pause(jid).get("ok")
    release.set()
    t0 = time.time()
    while time.time() - t0 < 8:
        j = jobs.get(jid) or {}
        if j.get("status") == "paused":
            break
        time.sleep(0.1)
    else:
        raise AssertionError(f"任务未暂停：{j.get('status')}")
    r = jobs.request_cancel(jid)
    assert r.get("ok") and r.get("status") == "cancelled", r
    j = jobs.get(jid) or {}
    assert j.get("status") == "cancelled", j
    assert j.get("cancel_requested")
