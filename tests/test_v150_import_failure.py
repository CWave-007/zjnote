"""v1.50.0 / V50-101a：导入/增强全失败必须落 error，部分成功保留结果。"""
from __future__ import annotations

import base64
import time

import pytest


def _wait_job(jid: str, timeout: float = 20.0) -> dict:
    from zjnote.api import jobs
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in ("done", "error", "timeout", "interrupted", "cancelled"):
            return j
        time.sleep(0.05)
    return jobs.get(jid) or {}


def test_all_failed_import_is_error(settings, monkeypatch):
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app
    from zjnote.ingest import import_ as imp

    def _fail(*_a, **_k):
        return {"ok": False, "error": "synthetic import failure"}

    monkeypatch.setattr(imp, "import_pdf", _fail)
    client = TestClient(create_app(settings, readonly=True))
    pdf = b"%PDF-1.4\n% synthetic\n"
    r = client.post("/api/v1/import", json={
        "files": [{"name": "v150-fail.pdf", "b64": base64.b64encode(pdf).decode()}],
        "domain": "ml.training", "force": True,
    })
    assert r.status_code == 200, r.text[:300]
    j = _wait_job(r.json()["job_id"])
    assert j.get("status") == "error", j
    assert "导入全部失败" in (j.get("error") or ""), j
    assert (j.get("result") or {}).get("failed_items"), j
