"""v1.36.0（K）：key 单一真源 —— 界面显示的那把必须就是运行时用的那把。

实测病灶（2026-11-16）：设置页把 key 写进 `secrets.json`（尾号 6eda）并显示"已设置"，
但 `zjnote.json` 里 `api_key_ref` 还是 `env:DEEPSEEK_API_KEY`，`resolve_secret` 去读环境变量
（`.env` 的 f6db）→ **显示 6eda、计费 f6db**。本文件钉住修复后的不变量。
"""
from __future__ import annotations

import json


def _lib(tmp_path, secret_key: str, env_key: str, ref: str = "env:DEEPSEEK_API_KEY"):
    root = tmp_path / "lib"
    (root / "papers").mkdir(parents=True)
    (root / "secrets.json").write_text(
        json.dumps({"deepseek-official": secret_key}, ensure_ascii=False), encoding="utf-8")
    (root / "zjnote.json").write_text(json.dumps({
        "providers": {"deepseek-official": {
            "base_url": "https://api.deepseek.com", "api_key_ref": ref, "enabled": True,
            "models": {"deepseek-flash": {}}}},
        "routes": {k: {"profile": "deepseek-official", "model": "deepseek-flash"}
                   for k in ("translate", "figure_ocr", "ask", "notes_gen")},
    }, ensure_ascii=False), encoding="utf-8")
    (root / ".env").write_text(f"DEEPSEEK_API_KEY={env_key}\n", encoding="utf-8")
    return root


def test_secrets_json_wins_over_env(tmp_path, monkeypatch):
    """`secrets.json` 存在时，`env:` 引用必须被改写成 `secret:<profile>`（内存层）。"""
    from zjnote.config import load_settings, resolve_secret

    root = _lib(tmp_path, "sk-secret-AAAA6eda", "sk-env-BBBBBf6db")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(root / "data"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    s = load_settings(root)
    ref = (s.providers.get("deepseek-official") or {}).get("api_key_ref")
    assert ref == "secret:deepseek-official", ref
    assert resolve_secret(ref) == "sk-secret-AAAA6eda"
    assert resolve_secret(ref) != "sk-env-BBBBBf6db"
    assert any("env:DEEPSEEK_API_KEY" in w for w in (s.raw.get("_key_warnings") or []))


def test_no_secrets_file_keeps_env_ref(tmp_path, monkeypatch):
    """没有 `secrets.json` 的库不得被改写（老库/CI 兼容）。"""
    from zjnote.config import load_settings

    root = _lib(tmp_path, "x", "sk-env-BBBBBf6db")
    (root / "secrets.json").unlink()
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    s = load_settings(root)
    assert (s.providers.get("deepseek-official") or {})["api_key_ref"] == "env:DEEPSEEK_API_KEY"
    assert not (s.raw.get("_key_warnings") or [])
