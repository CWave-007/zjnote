"""v1.52.0：AI 能力预检（无 Key 不建 job/不空跑；纯元数据导入/local 能力放行）。"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest


def _home(tmp_path, monkeypatch, *, key=False, routes=None):
    home = tmp_path / "home"
    (home / "data" / "logs").mkdir(parents=True)
    (home / "papers").mkdir(parents=True)
    cfg = {
        "version": 1,
        "providers": {
            "deepseek-official": {
                "label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                "enabled": True, "models": ["deepseek-flash"],
                "api_key_ref": "env:DEEPSEEK_API_KEY",
            },
        },
        "routes": routes or {},
        "ingest": {"crossref": False, "verify": False},
        "translate": {"doc_terms": True, "figure_enabled": True},
    }
    (home / "zjnote.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(home / "data"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    if key:
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-v152-cap")
    from zjnote import settings_store as SS
    SS.invalidate()
    return home


def _client(home):
    from starlette.testclient import TestClient
    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    from zjnote.core import store
    s = load_settings(root=home, ignore_env=True)
    conn = store.connect(s)
    try:
        store.migrate(s, conn)
    finally:
        conn.close()
    return TestClient(create_app(s, readonly=True))


def _jobs(c):
    return c.get("/api/v1/jobs").json().get("jobs") or []


def _must_block(c, path, body):
    before = len(_jobs(c))
    r = c.post(path, json=body)
    assert r.status_code == 409, f"{path} 无 Key 应 409，实际 {r.status_code}: {r.text[:300]}"
    j = r.json()
    assert j.get("ok") is False, (path, j)
    assert str(j.get("code") or "").startswith("llm_"), (path, j)
    assert j.get("hint"), (path, j)
    assert "sk-test" not in json.dumps(j, ensure_ascii=False), f"{path} 响应泄露 Key"
    assert len(_jobs(c)) == before, f"{path} 无 Key 仍创建了 job：{_jobs(c)}"
    return j


def test_requirements_for_import_mapping():
    from zjnote.llm import capability
    assert capability.requirements_for_import(note="none", translate=False, propose=False) == []
    assert capability.requirements_for_import(note="tldr", translate=False, propose=False) == ["notes_gen"]
    assert capability.requirements_for_import(note="none", translate=True, propose=False) == ["translate"]
    assert capability.requirements_for_import(note="none", translate=False, propose=True) == ["survey_compile"]
    assert capability.requirements_for_import(note="full", translate=True, propose=True) == [
        "notes_gen", "translate", "survey_compile"]


def test_status_and_check_without_key(tmp_path, monkeypatch):
    from zjnote.config import load_settings
    from zjnote.llm import capability
    home = _home(tmp_path, monkeypatch)
    s = load_settings(root=home, ignore_env=True)
    st = capability.status(s)
    assert st["ok"] is False
    assert "translate" in st["missing_tasks"] and "notes_gen" in st["missing_tasks"]
    for t in st["tasks"]:
        assert t["ok"] is False and t["code"] == "llm_key_missing" and t["hint"], t
    r = capability.check(s, ["translate", "notes_gen"], probe=True)
    assert r["ok"] is False and r["code"] == "llm_key_missing"
    assert r["missing_tasks"] == ["translate", "notes_gen"]
    # 纯元数据：不需要任何 AI 任务
    assert capability.check(s, [], probe=True)["ok"] is True


def test_status_with_key_fast_is_ok(tmp_path, monkeypatch):
    from zjnote.config import load_settings
    from zjnote.llm import capability
    home = _home(tmp_path, monkeypatch, key=True)
    s = load_settings(root=home, ignore_env=True)
    st = capability.status(s)
    assert st["ok"] is True, st
    assert capability.check(s, ["translate"], probe=False)["ok"] is True
    r = capability.as_http_error({"ok": False, "code": "llm_key_missing", "error": "x",
                                  "hint": "h", "missing_tasks": ["translate"]})
    assert r["ok"] is False and r["code"] == "llm_key_missing" and "sk-" not in json.dumps(r)


def test_all_ai_endpoints_reject_without_key_and_create_no_job(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    # 导入：默认 note=tldr / translate / propose 都须拦截
    _must_block(c, "/api/v1/import", {"arxiv": ["2401.00001"], "note": "tldr"})
    _must_block(c, "/api/v1/import", {"arxiv": ["2401.00001"], "note": "none", "translate": True})
    _must_block(c, "/api/v1/import", {"arxiv": ["2401.00001"], "note": "none", "propose": True})
    # 批量/单页/块/字符串
    _must_block(c, "/api/v1/batch/notes", {"doc_ids": ["ml.attention/1706.03762"], "note": "tldr"})
    _must_block(c, "/api/v1/batch/translate", {"doc_ids": ["ml.attention/1706.03762"]})
    _must_block(c, "/api/v1/doc/translate", {"doc_id": "ml.attention/1706.03762", "page": 1})
    _must_block(c, "/api/v1/doc/translate/blocks", {"doc_id": "ml.attention/1706.03762", "page": 1})
    _must_block(c, "/api/v1/doc/translate/block",
                {"doc_id": "ml.attention/1706.03762", "page": 1, "block_index": 0})
    _must_block(c, "/api/v1/doc/translate/strings", {"items": ["hello"], "doc_id": "ml.attention/1706.03762"})
    # 问答/笔记/综述/推荐
    _must_block(c, "/api/v1/ask", {"question": "hello"})
    _must_block(c, "/api/v1/survey/compile", {"slug": "s", "use_llm": True})
    _must_block(c, "/api/v1/survey/outline", {"slug": "s", "use_llm": True})
    _must_block(c, "/api/v1/survey/propose", {"slug": "s"})
    _must_block(c, "/api/v1/recommend/run", {})
    # 术语/图内文字（翻译）入口；图内本地 OCR 不在此测（无需模型）
    _must_block(c, "/api/v1/doc/terms", {"doc_id": "ml.attention/1706.03762"})
    _must_block(c, "/api/v1/glossary/domain/build", {"domain": "ml.attention"})
    rg = c.get("/api/v1/doc/figures", params={"doc_id": "ml.attention/1706.03762", "page": 1,
                                               "translate": "true"})
    assert rg.status_code == 409, rg.text
    assert str(rg.json().get("code") or "").startswith("llm_"), rg.json()
    _must_block(c, "/api/v1/doc/figure_rebuild",
                {"doc_id": "ml.attention/1706.03762", "page": 1, "fig_idx": 0})
    # v1.52.0 审查修正：advice/analyze 是纯规则（无 LLM），不得被 AI 闸误拦
    ra = c.post("/api/v1/survey/advice/analyze", json={})
    assert ra.status_code == 200 and ra.json().get("job_id"), ra.text


def test_metadata_only_import_still_allowed_without_key(tmp_path, monkeypatch):
    """纯元数据导入（note=none & translate=false）不调用模型，必须可用。"""
    from conftest import make_pdf
    # 单测不依赖外网：Crossref 补全在离线/慢网下会拖 30s+；本用例只验证“纯元数据+无 Key”路径。
    monkeypatch.setattr("zjnote.ingest.crossref.lookup", lambda *a, **k: {})
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    pdf = make_pdf(["Metadata Only Test Paper", "Jane Doe", "2024"], tmp_path / "m.pdf")
    b64 = base64.b64encode(pdf.read_bytes()).decode()
    r = c.post("/api/v1/import", json={
        "files": [{"name": "m.pdf", "b64": b64}], "domain": "unclassified",
        "note": "none", "translate": False, "propose": False,
    })
    assert r.status_code == 200, r.text
    j = r.json()
    assert j.get("ok") is True and j.get("job_id"), j
    # 等任务结束（纯元数据，不调模型）
    for _ in range(120):
        row = c.get(f"/api/v1/jobs/{j['job_id']}").json()
        if str(row.get("status") or "") in ("done", "error", "failed", "cancelled"):
            break
        time.sleep(0.25)
    row = c.get(f"/api/v1/jobs/{j['job_id']}").json()
    assert row.get("status") == "done", row
    res = row.get("result") or {}
    assert not res.get("ai_unavailable"), res
    assert int(res.get("succeeded") or 0) >= 1, res
    # 不产生 enhance AI job（note=none/translate=false）
    assert not res.get("enhance_job_id"), res


def test_llm_status_endpoint_no_secrets_and_missing(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    r = c.get("/api/v1/llm/status")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j.get("ok") is False and "translate" in j.get("missing_tasks", []), j
    txt = json.dumps(j, ensure_ascii=False)
    assert "sk-" not in txt and "api_key" not in txt.lower(), txt


def test_route_missing_is_blocked_before_job(tmp_path, monkeypatch):
    # 路由指向不存在的来源/模型；即便有 Key 也必须 409
    home = _home(tmp_path, monkeypatch, key=True, routes={
        "ask": {"profile": "no-such", "model": "m", "thinking": "off"}})
    c = _client(home)
    r = c.post("/api/v1/ask", json={"question": "hi"})
    assert r.status_code == 409, r.text
    j = r.json()
    assert j.get("code") in ("llm_provider_missing", "llm_route_missing"), j
    assert not any(x.get("name") == "ask" for x in _jobs(c))


def test_precomputed_figure_sidecar_is_readable_without_key_and_never_overwritten(tmp_path, monkeypatch):
    """v1.52.0（Windows 包实测回归）：无 Key 时已有图内文字译文必须直接读缓存，
    不得触发 VLM 重算/把预置 sidecar 冲成 partial/空；force=true 才要求模型。"""
    home = _home(tmp_path, monkeypatch)
    safe = "unclassified__x"
    p = home / "data" / "figures" / safe / "p1.zh.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    side = {"doc_id": "unclassified/x", "page": 1, "target": "zh", "stage": "translated",
            "regions": [{"region_id": "r0", "rect": {"x0": .1, "y0": .1, "x1": .5, "y1": .5},
                         "texts": [{"source": "Hello", "target": "你好", "kind": "prose"}]}]}
    p.write_text(json.dumps(side, ensure_ascii=False), encoding="utf-8")
    before = p.read_bytes()
    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("无 Key 且已有译文侧车时不得调用 analyze_page")

    monkeypatch.setattr("zjnote.reading.figures.analyze_page", _boom)
    c = _client(home)
    r = c.get("/api/v1/doc/figures", params={"doc_id": "unclassified/x", "page": 1,
                                             "translate": "true"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j.get("stage") == "translated" and j.get("from_sidecar") is True, j
    assert j["regions"][0]["texts"][0]["target"] == "你好", j
    assert called["n"] == 0 and p.read_bytes() == before, "缓存被调用/改写"
    # 显式强制重建：需要模型；无 Key 应 409，不进入重算
    r2 = c.get("/api/v1/doc/figures", params={"doc_id": "unclassified/x", "page": 1,
                                              "translate": "true", "force": "true"})
    assert r2.status_code == 409, r2.text
    assert called["n"] == 0
