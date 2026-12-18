"""R52：文献池读路径优化（缓存/当前页计数）**语义不变**的回归测试。

判据：优化前后 `/api/v1/papers` 对外字段与过滤语义必须一致；缓存只允许改变"多快"，
不允许改变"返回什么"。测试用真库 **readonly** app（不写任何数据）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_library


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.config import load_settings

    # 显式锁到**仓库真库**（ignore_env）：conftest 的 `library` fixture 会把
    # ZJNOTE_HOME/DATA_DIR 指到临时库，若这里读 env 就会拿到 2 篇文档的临时库（实测踩过）。
    root = Path(__file__).resolve().parents[1]
    s = load_settings(root, ignore_env=True)
    return TestClient(create_app(s, readonly=True))


def _get(c, **kw):
    q = {"per": 40, "page": 1}
    q.update(kw)
    r = c.get("/api/v1/papers", params=q)
    assert r.status_code == 200, r.text[:300]
    return r.json(), r.headers


def test_pagination_shape_and_no_overlap(client):
    a, _ = _get(client, page=1)
    b, _ = _get(client, page=2)
    assert len(a["items"]) == 40 and len(b["items"]) == 40
    assert a["total"] == b["total"] > 1000
    ids1 = {x["doc_id"] for x in a["items"]}
    ids2 = {x["doc_id"] for x in b["items"]}
    assert not (ids1 & ids2)
    for x in a["items"]:
        assert isinstance(x.get("translated_pages"), int)
        assert isinstance(x.get("total_pages"), int)
        assert x.get("has_translation") == (x["translated_pages"] > 0)
        assert "tags" in x and isinstance(x["tags"], list)


def test_counts_match_source_of_truth(client):
    from zjnote.api import app as A
    from zjnote.config import load_settings
    s = load_settings()
    tr = A._translation_pages(s)
    data, _ = _get(client, page=1)
    for x in data["items"]:
        assert x["translated_pages"] == tr.get(x["doc_id"], 0), x["doc_id"]


def test_filters_and_search_semantics(client):
    data, _ = _get(client, domain="optics.coherent", per=200)
    assert data["total"] >= 1
    assert all(x["domain"] == "optics.coherent" for x in data["items"])
    first = data["items"][0]["title"]
    q = first[:8]
    hit, _ = _get(client, q=q, per=200)
    assert hit["total"] >= 1
    assert any(x["doc_id"] == data["items"][0]["doc_id"] for x in hit["items"])
    tr1, _ = _get(client, translated="1", per=200)
    assert all(x["translated_pages"] > 0 for x in tr1["items"])
    tr0, _ = _get(client, translated="0", per=200)
    assert all(x["translated_pages"] == 0 for x in tr0["items"])


def test_cache_hit_header_and_bump(client):
    from zjnote.api import app as A
    A._papers_cache_bump()
    _, h1 = _get(client, page=1)
    _, h2 = _get(client, page=1)
    assert "Server-Timing" in h2
    assert "cache" in h2["Server-Timing"]
    A._papers_cache_bump()
    _, h3 = _get(client, page=1)
    assert "cache" not in h3["Server-Timing"]


def test_fast_switch_off_falls_back_to_legacy_path(client, monkeypatch):
    """`ZJNOTE_PAPERS_FAST=0` 必须完全回退旧行为（无缓存头、字段仍正确）。"""
    from zjnote.api import app as A
    monkeypatch.setenv("ZJNOTE_PAPERS_FAST", "0")
    A._papers_cache_bump()
    d1, h1 = _get(client, page=1)
    d2, h2 = _get(client, page=1)
    assert "cache" not in (h2.get("Server-Timing") or "")
    assert d1["total"] == d2["total"] > 1000
    assert len(d1["items"]) == 40
