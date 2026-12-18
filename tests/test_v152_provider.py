"""v1.52.0：Provider 新增/测试连接/删除/内置 tombstone/自定义命名（含 nanhuinfer）。"""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _ModelsHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        if not self.path.rstrip("/").endswith("/models"):
            self.send_response(404); self.end_headers(); return
        if auth == "Bearer sk-test-good":
            body = json.dumps({"data": [{"id": "m1"}, {"id": "m2"}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if auth == "Bearer sk-test-bad":
            self.send_response(401); self.end_headers(); return
        self.send_response(403); self.end_headers()


@pytest.fixture()
def mock_gateway():
    port = _free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), _ModelsHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{port}/v1"
    finally:
        srv.shutdown()
        srv.server_close()


def _home(tmp_path, monkeypatch, providers=None, routes=None, secrets=None):
    home = tmp_path / "home"
    (home / "data" / "logs").mkdir(parents=True)
    base = {
        "deepseek-official": {
            "label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
            "enabled": True, "models": ["deepseek-flash"],
            "api_key_ref": "env:DEEPSEEK_API_KEY",
        },
    }
    base.update(providers or {})
    cfg = {"version": 1, "providers": base, "routes": routes or {}}
    (home / "zjnote.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    if secrets:
        (home / "secrets.json").write_text(json.dumps(secrets, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(home / "data"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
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


def _raw(home):
    return json.loads((home / "zjnote.json").read_text(encoding="utf-8"))


def test_nanhuinfer_is_not_builtin_default(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    profs = c.get("/api/v1/providers").json()["profiles"]
    names = {p["profile"] for p in profs}
    assert "nanhuinfer" not in names, names
    assert next(p for p in profs if p["profile"] == "deepseek-official")["builtin"] is True


def test_add_custom_nanhuinfer_starts_blank_test_delete(tmp_path, monkeypatch, mock_gateway):
    """用户新增 nanhuinfer：不继承旧内置 URL/模型；测试当前表单；可删除。"""
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    # 模拟“＋新增来源”的首次保存：空 base_url / 空 models
    r = c.put("/api/v1/providers/nanhuinfer", json={
        "label": "我的南湖", "base_url": "", "models": [], "enabled": True})
    assert r.status_code == 200, r.text
    p = r.json()["provider"]
    assert p["profile"] == "nanhuinfer" and p["base_url"] == "", p
    assert p["models"] == [] and p["builtin"] is False, p
    raw = _raw(home)["providers"]["nanhuinfer"]
    assert "127.0.0.1:8788" not in json.dumps(raw), "新来源不得继承旧内置 8788 模板"
    # 不保存 base/key，直接用表单值测试（此前必须先保存、且旧值污染）
    chk = c.post("/api/v1/providers/nanhuinfer/check",
                 json={"base_url": mock_gateway, "api_key": "sk-test-good"})
    assert chk.status_code == 200 and chk.json().get("ok") is True, chk.text
    assert chk.json().get("count") == 2 and "m1" in chk.json().get("models", [])
    # 保存 URL + key；页面测试不带 override 也能成功
    r2 = c.put("/api/v1/providers/nanhuinfer", json={
        "label": "我的南湖", "base_url": mock_gateway, "models": ["m1"], "api_key": "sk-test-good"})
    assert r2.status_code == 200 and r2.json()["provider"]["has_key"] is True, r2.text
    chk2 = c.post("/api/v1/providers/nanhuinfer/check")
    assert chk2.status_code == 200 and chk2.json().get("ok") is True, chk2.text
    # 删除（被默认路由引用的是 deepseek，不是它；另有 deepseek 启用）
    d = c.delete("/api/v1/providers/nanhuinfer")
    assert d.status_code == 200 and d.json().get("removed") == "nanhuinfer", d.text
    assert "nanhuinfer" not in _raw(home)["providers"]
    assert "nanhuinfer" not in (home / "secrets.json").read_text(encoding="utf-8") if (home / "secrets.json").exists() else True


def test_check_errors_are_actionable_and_do_not_leak_key(tmp_path, monkeypatch, mock_gateway):
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    c.put("/api/v1/providers/my-api", json={"label": "My API", "base_url": mock_gateway,
                                             "models": ["m1"], "enabled": True})
    # 无 Key
    r = c.post("/api/v1/providers/my-api/check")
    j = r.json()
    assert j.get("ok") is False and j.get("health") == "no_key" and j.get("hint"), j
    # 401
    r = c.post("/api/v1/providers/my-api/check", json={"base_url": mock_gateway, "api_key": "sk-test-bad"})
    j = r.json()
    assert j.get("ok") is False and j.get("health") == "auth_error", j
    assert "sk-test-bad" not in json.dumps(j, ensure_ascii=False)
    assert "API Key" in (j.get("hint") or "")
    # 连接拒绝（关闭端口）
    closed = f"http://127.0.0.1:{_free_port()}/v1"
    r = c.post("/api/v1/providers/my-api/check", json={"base_url": closed, "api_key": "sk-test-good"})
    j = r.json()
    assert j.get("ok") is False and "无法连接" in (j.get("error") or "") or "连接被拒绝" in (j.get("error") or ""), j
    assert j.get("hint"), j
    # 10054 自环提示：把 base 指向应用自身端口（不是真实网关）
    r = c.post("/api/v1/providers/my-api/check",
               json={"base_url": "http://127.0.0.1:8788/v1", "api_key": "sk-test-good"})
    j = r.json()
    assert j.get("ok") is False and j.get("health") == "bad_base_url", j
    assert "自身端口" in (j.get("error") or "")
    # 保存非法 URL 必须 400
    r = c.put("/api/v1/providers/my-api", json={"base_url": "ftp://x"})
    assert r.status_code == 400 and "Base URL" in r.json().get("error", ""), r.text


def test_connection_reset_10054_has_specific_hint(tmp_path, monkeypatch):
    """WinError 10054 在 Linux 上以 URLError(ConnectionResetError) 模拟；文案必须可操作。"""
    import urllib.error
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    c.put("/api/v1/providers/my-api", json={"label": "My API", "base_url": "http://127.0.0.1:9/v1",
                                             "models": ["m1"], "enabled": True})
    # app.py 在函数内 import urllib.request as _u；直接 patch 模块级 urllib.request.urlopen
    import urllib.request as u
    orig = u.urlopen
    def _boom(*a, **k):
        raise urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))
    u.urlopen = _boom
    try:
        r = c.post("/api/v1/providers/my-api/check", json={"api_key": "sk-test-good"})
        j = r.json()
        assert j.get("ok") is False and j.get("health") == "unreachable", j
        assert "连接被远端重置" in (j.get("error") or ""), j
        assert "Base URL" in (j.get("hint") or "") or "代理" in (j.get("hint") or ""), j
    finally:
        u.urlopen = orig


def test_check_override_base_without_new_key_is_refused(tmp_path, monkeypatch, mock_gateway):
    """安全（逻辑审查 P1）：不能把已存 Key 发往客户端临时指定的新 Base URL。"""
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    c.put("/api/v1/providers/my-api", json={"label": "My API", "base_url": mock_gateway,
                                             "models": ["m1"], "api_key": "sk-test-stored"})
    r = c.post("/api/v1/providers/my-api/check",
               json={"base_url": "http://127.0.0.1:1/v1"})
    assert r.status_code == 400, r.text
    j = r.json()
    assert j.get("health") == "need_key" and "Key" in (j.get("error") or ""), j
    # 同时提交新 Key 才允许测试临时新地址（且不落盘）
    r2 = c.post("/api/v1/providers/my-api/check",
                json={"base_url": "http://127.0.0.1:1/v1", "api_key": "sk-test-new"})
    assert r2.status_code == 200 and r2.json().get("ok") is False, r2.text
    assert "sk-test" not in json.dumps(r2.json(), ensure_ascii=False)


def test_put_rejects_invalid_base_url(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    c = _client(home)
    for bad in ("https:///v1", "http://bad host/v1", "ftp://x/v1", "http://:9/v1"):
        r = c.put("/api/v1/providers/my-api", json={"label": "X", "base_url": bad,
                                                     "models": ["m1"]})
        assert r.status_code == 400, (bad, r.text)
        assert "Base URL" in (r.json().get("error") or ""), (bad, r.json())
