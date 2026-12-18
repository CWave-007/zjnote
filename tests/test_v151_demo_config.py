"""v1.51.0：demo 包只保留 DeepSeek 官方来源（用户自建来源仍保留）。"""
from __future__ import annotations

import json


def _mk(root, cfg, monkeypatch):
    (root / "data").mkdir(parents=True)
    (root / "papers").mkdir()
    (root / "zjnote.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
    return root


def test_demo_hides_builtin_nanhu(tmp_path, monkeypatch):
    from zjnote.config import load_settings
    root = _mk(tmp_path / "lib", {
        "demo": True,
        "providers": {"deepseek-official": {"label": "DeepSeek 官方",
                                            "base_url": "https://api.deepseek.com",
                                            "models": {"deepseek-flash": {}}, "enabled": True}},
        "routes": {},
    }, monkeypatch)
    s = load_settings(root, ignore_env=True)
    assert list((s.raw.get("providers") or {}).keys()) == ["deepseek-official"]
    assert all(r.get("profile") == "deepseek-official" for r in (s.raw.get("routes") or {}).values())


def test_demo_keeps_user_added_provider(tmp_path, monkeypatch):
    from zjnote.config import load_settings
    root = _mk(tmp_path / "lib", {
        "demo": True,
        "providers": {
            "deepseek-official": {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                                  "models": {"deepseek-flash": {}}, "enabled": True},
            "siliconflow": {"label": "SiliconFlow", "base_url": "https://api.siliconflow.cn/v1",
                            "models": {"Qwen/Qwen3": {}}, "enabled": True},
        },
        "routes": {"ask": {"profile": "siliconflow", "model": "Qwen/Qwen3"}},
    }, monkeypatch)
    s = load_settings(root, ignore_env=True)
    assert "siliconflow" in (s.raw.get("providers") or {})
    assert "nanhuinfer" not in (s.raw.get("providers") or {})
    assert (s.raw.get("routes") or {})["ask"]["profile"] == "siliconflow"


def test_settings_store_also_filters_demo(tmp_path, monkeypatch):
    from zjnote import settings_store as SS
    root = _mk(tmp_path / "lib", {"demo": True, "providers": {}, "routes": {}}, monkeypatch)
    cfg = SS.read_config()
    assert "nanhuinfer" not in (cfg.get("providers") or {})
    assert "deepseek-official" in (cfg.get("providers") or {})


def test_provider_put_does_not_persist_builtin_nanhu(tmp_path, monkeypatch):
    """P4 残余：demo 下保存 provider 只能写原文，不能把默认南湖落盘后重新放出来。"""
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    root = _mk(tmp_path / "lib", {
        "demo": True,
        "providers": {"deepseek-official": {"label": "DeepSeek 官方",
                                            "base_url": "https://api.deepseek.com",
                                            "models": {"deepseek-flash": {}}, "enabled": True}},
        "routes": {},
    }, monkeypatch)
    s = load_settings(root, ignore_env=True)
    c = TestClient(create_app(s, readonly=True))
    r = c.put("/api/v1/providers/deepseek-official", json={"label": "DeepSeek 官方"})
    assert r.status_code == 200, r.text[:300]
    raw = json.loads((root / "zjnote.json").read_text(encoding="utf-8"))
    assert "nanhuinfer" not in ((raw.get("providers") or {})), raw
    s2 = load_settings(root, ignore_env=True)
    assert list((s2.raw.get("providers") or {}).keys()) == ["deepseek-official"]
