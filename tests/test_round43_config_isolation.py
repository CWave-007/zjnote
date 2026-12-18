"""第四十三轮 D37 回归：**配置写入不得越界**（我改崩用户环境的根因）。

## 事故

用户在 Windows 双击 `start.bat` 后，网页设置页两个来源都显示"（已停用）"。查下来：

1. `settings_store._root()` 写死 `Path(__file__).parent.parent`（**源码仓库根**），
   完全不看 `ZJNOTE_HOME` ⇒ 所有"库副本"跑的是同一份源码，**在副本上点一次保存，
   写的是真库的 `zjnote.json`**。这与第四十二轮的 D31（副本 DB 存真库绝对路径）是同一族：
   **"副本"不是安全属性，"路径级隔离"才是**。
2. `web/js/settings.js` 保存时无条件发送 `enabled: $("#pf-enabled").checked` 与 `base_url`，
   于是"渲染那一刻的表单快照"会覆盖真值 ⇒ `deepseek-official` 被写成 `enabled:false`、
   `nanhuinfer.base_url` 被写成 `http://127.0.0.1:8788/maas/v1`（正好是本服务自己的端口，必然连不上）。

本文件钉住 ①：`config_path()/secrets_path()` 必须跟着 `ZJNOTE_HOME` 走。
（② 属于前端行为，由 `scripts/availability_check.py` 的 C 段 + 设置页视觉复核覆盖。）
"""
from __future__ import annotations

import json

import pytest


def test_config_paths_follow_zjnote_home(tmp_path, monkeypatch):
    """给了 `ZJNOTE_HOME`（副本/演练）⇒ 配置与密钥都落在副本里，绝不碰仓库根。"""
    from zjnote import settings_store as SS

    home = tmp_path / "copy"
    home.mkdir()
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    assert str(SS.config_path()).startswith(str(home.resolve()))
    assert str(SS.secrets_path()).startswith(str(home.resolve()))
    assert SS.config_path().name == "zjnote.json"


def test_config_paths_default_to_repo_root(monkeypatch):
    """没给 env（正常启动）⇒ 与旧版一致：库根 = 仓库根。"""
    from zjnote import settings_store as SS
    from zjnote.config import _library_root

    monkeypatch.delenv("ZJNOTE_HOME", raising=False)
    assert SS.config_path().parent == _library_root()


def test_write_config_in_copy_does_not_touch_real_config(tmp_path, monkeypatch):
    """写一次副本配置：真库那份**逐字节不变**（这是事故的正面复现）。"""
    from zjnote import settings_store as SS
    from zjnote.config import _library_root

    real = _library_root() / "zjnote.json"
    before = real.read_bytes() if real.is_file() else b""
    home = tmp_path / "copy2"
    home.mkdir()
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    SS.write_config({"providers": {"deepseek-official": {"enabled": False}}})
    after = real.read_bytes() if real.is_file() else b""
    assert before == after, "副本写配置竟然改到了真库 zjnote.json"
    written = json.loads((home / "zjnote.json").read_text(encoding="utf-8"))
    assert written["providers"]["deepseek-official"]["enabled"] is False


def test_provider_put_keeps_enabled_when_field_absent(tmp_path, monkeypatch):
    """`PUT /providers/{p}` 只在 payload **显式带** enabled 时才改（缺字段 ≠ 关掉）。"""
    from zjnote import settings_store as SS

    home = tmp_path / "copy3"
    home.mkdir()
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    SS.write_config({"providers": {"deepseek-official": {"label": "DeepSeek 官方",
                                                       "enabled": True,
                                                       "base_url": "https://api.deepseek.com"}}})

    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    from starlette.testclient import TestClient

    app = create_app(load_settings(root=home, ignore_env=True))
    c = TestClient(app)
    r = c.put("/api/v1/providers/deepseek-official", json={"label": "DeepSeek 官方（改名）"})
    assert r.status_code == 200, r.text
    cfg = json.loads((home / "zjnote.json").read_text(encoding="utf-8"))
    p = cfg["providers"]["deepseek-official"]
    assert p["enabled"] is True, "缺 enabled 字段却把来源关掉了"
    assert p["base_url"] == "https://api.deepseek.com", "缺 base_url 却把地址清掉了"
    assert p["label"] == "DeepSeek 官方（改名）"


def test_provider_put_writes_audit_log(tmp_path, monkeypatch):
    """每次改 provider 都留一条 `data/logs/config-changes.jsonl`（不含密钥）。"""
    from zjnote import settings_store as SS

    home = tmp_path / "copy4"
    (home / "data" / "logs").mkdir(parents=True)
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    SS.write_config({"providers": {"deepseek-official": {"enabled": True}}})

    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    from starlette.testclient import TestClient

    app = create_app(load_settings(root=home, ignore_env=True))
    c = TestClient(app)
    r = c.put("/api/v1/providers/deepseek-official", json={"label": "x", "api_key": "sk-should-not-appear"})
    assert r.status_code == 200, r.text
    log = home / "data" / "logs" / "config-changes.jsonl"
    assert log.is_file(), "没有写变更留痕"
    text = log.read_text(encoding="utf-8")
    assert "sk-should-not-appear" not in text, "密钥被写进日志了"
    assert "deepseek-official" in text
