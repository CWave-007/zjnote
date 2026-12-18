"""v1.50.0 / V50-102：导入成功后 checkpoint v2 记录 item_key（不是 next_idx）。"""
from __future__ import annotations

import base64
import time
from pathlib import Path


def _wait(jid: str, timeout: float = 20.0) -> dict:
    from zjnote.api import jobs
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in ("done", "error", "timeout", "interrupted", "cancelled"):
            return j
        time.sleep(0.05)
    return jobs.get(jid) or {}


def test_import_writes_v2_checkpoint_items(settings, monkeypatch):
    from fastapi.testclient import TestClient
    from zjnote.api import jobs
    from zjnote.api.app import create_app
    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "1")
    monkeypatch.setattr(imp, "import_pdf", lambda *_a, **_k: {"ok": True, "doc_id": "x/y"})
    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    for name in ("v150-a.pdf", "v150-b.pdf"):
        (inc / name).write_bytes(b"%PDF-1.4\n% " + name.encode())
    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/import", json={"staged": ["v150-a.pdf", "v150-b.pdf"],
                                            "domain": "ml.training", "force": True})
    assert r.status_code == 200, r.text[:300]
    j = _wait(r.json()["job_id"])
    assert j.get("status") == "done", j
    cp = j.get("checkpoint") or {}
    assert cp.get("v") == 2, cp
    items = cp.get("items") or {}
    assert len(items) == 2, items
    assert all(str(k).startswith("sha256:") for k in items), items
