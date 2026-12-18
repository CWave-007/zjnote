"""R50 B1-06：`zjnote/webdir.py::web_dir()` 的**懒求值**回归钉（省掉 292 ms 启动代价）。

背景：`importlib.metadata.files()` 在本机 9p 盘上实测 **292 ms**（734 次 `posix.stat`，
cProfile 证据见 `.work/r50/evidence/b1-06-webdir-cprofile.txt`）。旧 `web_dir()` 把 5 条候选
**一次性全算完**再逐条判定，于是"仓库根 `web/`（候选 2）明明命中"也要先付候选 5 的 metadata 扫描；
这段在 `zjnote/api/app.py` 的**模块体**里（`WEB_DIR = web_dir()`），直接计进
`import zjnote.api.app`。

本文件钉三件事（lead 授权口径）：
  ① 仓库根 `web/` 命中时，**不调用** `importlib.metadata` 相关代码（`_metadata_web_dir` 零调用）；
  ② 仓库根不命中时，metadata 兜底**仍然可用**（返回值正确）；
  ③ 返回值与**旧实现逐字一致**——在同样的合成环境里，新 `web_dir()` 与
     "复刻旧算法（先全算候选再取第一个命中）"的结果相等（含全未命中 → None 的场景）。
"""
from __future__ import annotations

import importlib.metadata as _md
from pathlib import Path

import pytest

from zjnote import webdir as wd


def _make_web(root: Path) -> Path:
    web = root / "web"
    web.mkdir(parents=True, exist_ok=True)
    (web / "index.html").write_text("<!doctype html><title>webdir probe</title>", encoding="utf-8")
    return web


def _isolate_environment(monkeypatch, *, repo_root: Path, prefix: Path, data_prefix: Path) -> None:
    """把 5 条候选里除 metadata 外的环境全部指到 tmp（避免命中本机真实安装）。"""
    monkeypatch.delenv(wd.ENV_WEB_DIR, raising=False)
    monkeypatch.setattr(wd, "_repo_root", lambda: repo_root)
    monkeypatch.setattr(wd.sys, "prefix", str(prefix))
    monkeypatch.setattr(wd.sysconfig, "get_path", lambda name: str(data_prefix)
                        if name == "data" else "")


def _old_web_dir() -> Path | None:
    """**旧实现**（v1.46 及以前）的等价复刻：候选列表一次性求值后再逐条判定。

    故意直接调 `wd._metadata_web_dir()`（老代码就是这样 eagerly 算候选 5 的）。
    """
    candidates: list[tuple[str, Path | None]] = [
        (f"env {wd.ENV_WEB_DIR}",
         Path((__import__("os").environ.get(wd.ENV_WEB_DIR) or "").strip()).expanduser()
         if (__import__("os").environ.get(wd.ENV_WEB_DIR) or "").strip() else None),
        (f"仓库根 web/ ({wd._repo_root()})", wd._repo_root() / "web"),
        (f"sys.prefix", Path(wd.sys.prefix, *wd._SHARE_REL)),
        (f"sysconfig data", Path(wd.sysconfig.get_path("data") or "", *wd._SHARE_REL)),
        ("importlib.metadata 分布文件", wd._metadata_web_dir()),   # ← 关键：先算
    ]
    for _label, path in candidates:
        if wd._is_web_dir(path):
            return path
    return None


# ---------------------------------------------------------------------------
# ① 仓库根命中 → 不碰 metadata
# ---------------------------------------------------------------------------

def test_repo_hit_does_not_touch_metadata(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    web = _make_web(repo)
    _isolate_environment(monkeypatch, repo_root=repo, prefix=tmp_path / "prefix",
                         data_prefix=tmp_path / "share")

    calls: list[int] = []

    def _no_meta():
        calls.append(1)
        raise AssertionError("仓库根 web/ 命中时不该调用 _metadata_web_dir（292 ms）")

    monkeypatch.setattr(wd, "_metadata_web_dir", _no_meta)
    assert wd.web_dir() == web
    assert calls == []


def test_repo_hit_does_not_touch_importlib_metadata(monkeypatch, tmp_path):
    """更贴真因的钉子：连 `importlib.metadata` 的分布扫描都不许发生（不是只绕过包装函数）。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    web = _make_web(repo)
    _isolate_environment(monkeypatch, repo_root=repo, prefix=tmp_path / "prefix",
                         data_prefix=tmp_path / "share")

    touched: list[str] = []

    def _spy_dist(*a, **kw):
        touched.append("distribution")
        return _md.distribution(*a, **kw)

    monkeypatch.setattr(wd._md, "distribution", _spy_dist)
    assert wd.web_dir() == web
    assert touched == [], f"仓库根命中却扫了分布元数据：{touched}"


# ---------------------------------------------------------------------------
# ② 仓库根不命中 → metadata 兜底仍可用
# ---------------------------------------------------------------------------

def test_metadata_fallback_still_works(monkeypatch, tmp_path):
    repo = tmp_path / "no_such_repo"
    _isolate_environment(monkeypatch, repo_root=repo, prefix=tmp_path / "prefix",
                         data_prefix=tmp_path / "share")
    inst = tmp_path / "inst"
    meta_web = _make_web(inst / "share" / "zjnote")

    monkeypatch.setattr(wd, "_metadata_web_dir", lambda: meta_web)
    assert wd.web_dir() == meta_web
    assert wd.web_dir_candidates()[-1] == ("importlib.metadata 分布文件", meta_web)


def test_all_missing_returns_none(monkeypatch, tmp_path):
    _isolate_environment(monkeypatch, repo_root=tmp_path / "a", prefix=tmp_path / "b",
                         data_prefix=tmp_path / "c")
    monkeypatch.setattr(wd, "_metadata_web_dir", lambda: None)
    assert wd.web_dir() is None


def test_env_override_wins(monkeypatch, tmp_path):
    """`ZJNOTE_WEB_DIR` 优先级不变（候选 1），且命中时同样不求值 metadata。"""
    env_web = tmp_path / "custom" / "web"
    env_web.mkdir(parents=True)
    (env_web / "index.html").write_text("x", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_web(repo)                                  # 仓库根也存在 → 必须 env 赢
    _isolate_environment(monkeypatch, repo_root=repo, prefix=tmp_path / "p",
                         data_prefix=tmp_path / "d")
    monkeypatch.setenv(wd.ENV_WEB_DIR, str(env_web))
    monkeypatch.setattr(wd, "_metadata_web_dir",
                        lambda: (_ for _ in ()).throw(AssertionError("env 命中时不该算 metadata")))
    assert wd.web_dir() == env_web


# ---------------------------------------------------------------------------
# ③ 与旧实现逐字一致
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("scenario", ["repo_hit", "env_hit", "metadata_hit", "none"])
def test_same_result_as_old_algorithm(monkeypatch, tmp_path, scenario):
    repo = tmp_path / "repo"
    repo.mkdir()
    prefix = tmp_path / "prefix"
    data_prefix = tmp_path / "share"
    _isolate_environment(monkeypatch, repo_root=repo, prefix=prefix, data_prefix=data_prefix)
    meta_web = _make_web(tmp_path / "inst" / "share" / "zjnote")
    monkeypatch.setattr(wd, "_metadata_web_dir", lambda: meta_web)

    if scenario == "repo_hit":
        _make_web(repo)
    elif scenario == "env_hit":
        env_web = tmp_path / "envweb" / "web"
        env_web.mkdir(parents=True)
        (env_web / "index.html").write_text("x", encoding="utf-8")
        monkeypatch.setenv(wd.ENV_WEB_DIR, str(env_web))
    elif scenario == "metadata_hit":
        pass                                  # 仓库根无 web/、prefix 无 → 落到 metadata
    else:                                     # none：metadata 也不命中
        monkeypatch.setattr(wd, "_metadata_web_dir", lambda: None)

    new = wd.web_dir()
    old = _old_web_dir()
    assert new == old, f"{scenario}: 新实现 {new} != 旧实现 {old}"


def test_real_environment_matches_old_algorithm():
    """当前真实环境（仓库根 web/ 存在）下，新旧返回**同一个路径**。"""
    new = wd.web_dir()
    old = _old_web_dir()
    assert new == old
    assert new is not None and (new / "index.html").is_file()
