"""第四十五轮 E3：思考档归一（问答页曾四档 / 设置页三档）。

用户 2026-11-25："问答页 4 档（不思考/低/中/高）vs 设置页 3 档；问答页设'中'→ 设置页显示'不思考'"。

根因：`THINK_ALIAS` 只在**调用路径**（`Settings.route()`）生效，配置里存着 `medium` 时
GET 原样返回 `medium`，而设置页 `<select>` 只认三档 ⇒ 回落到第一项"不思考"。

本测试锁住三件事：① 归一函数；② GET 返回生效值；③ PUT 写盘前归一（不许把旧档位写回去）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import Settings                            # noqa: E402


@pytest.mark.parametrize("raw,exp", [
    ("medium", "high"), ("mid", "high"), ("normal", "high"),
    ("off", "off"), ("low", "low"), ("high", "high"), ("", ""), (None, ""),
])
def test_normalize_thinking(raw, exp):
    assert Settings.normalize_thinking(raw) == exp


def _client(home: Path):
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    # ignore_env=True：防 `.env` 读过的 ZJNOTE_DATA_DIR 把数据目录拽回真库；readonly 跳过启动写。
    return TestClient(create_app(load_settings(root=home, ignore_env=True), readonly=True))


def test_settings_get_returns_effective_thinking():
    home = Path(tempfile.mkdtemp(prefix="zj_e3_"))
    (home / "papers").mkdir(parents=True, exist_ok=True)
    (home / "data").mkdir(parents=True, exist_ok=True)
    cfg = {"routes": {"ask": {"profile": "nanhuinfer", "model": "Kimi-K3",
                              "thinking": "medium"}},
           "providers": {"nanhuinfer": {"label": "南湖", "models": ["Kimi-K3"]}}}
    (home / "zjnote.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    old = os.environ.get("ZJNOTE_HOME")
    os.environ["ZJNOTE_HOME"] = str(home)
    try:
        c = _client(home)
        ask = (c.get("/api/v1/settings").json().get("routes") or {}).get("ask") or {}
        assert ask.get("thinking") == "high", ask          # GET 必须是生效值
        r = c.put("/api/v1/settings", json={"routes": {"ask": {"thinking": "medium"}}})
        assert r.status_code == 200, r.text
        from zjnote import settings_store as SS
        stored = (SS.read_config().get("routes") or {}).get("ask") or {}
        assert stored.get("thinking") == "high", stored    # 磁盘上不许再出现 medium
    finally:
        if old is None:
            os.environ.pop("ZJNOTE_HOME", None)
        else:
            os.environ["ZJNOTE_HOME"] = old
