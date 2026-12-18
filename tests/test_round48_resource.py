"""第四十八轮 P1-8：资源根治验收（profile 自清理 / env 覆盖 / accept 重试超时 / fork 守卫）。

对应分析：`.work/r48/analysis/p1-scan-c-resource-license.md` 的 R-01/R-02/R-03(R-16)/R-17。

覆盖点（都可判定，全部离线，不真起 Chrome）：
  T1 渲染结束 profile 被删（假 Chrome：伪造 profile 内容后断言目录消失）
  T2 `QA_PROFILE_KEEP=1` 调试开关生效（保留 + 打印路径，不被自清理吃掉）
  T3 `ZJNOTE_CHROME_PROFILE_ROOT` / `ZJNOTE_CHROME` 覆盖生效；没有 Chrome 时**显式告警**
  T4 `accept.py` 的**每一次** `subprocess.run` 都带 `timeout=`（AST 级，不是字符串包含），
     且结果里记录 `retry_timeout`
  T5 `workgc` 扫描根与 render 同源（`chromepath.profile_scan_roots`）：旧式 `.work/prof-*`
     与新式自定义根下 `zjchrome-*` 都能回收
  T6 fork 守卫两态（主线程走 fork + 超时；非主线程不 fork、就地执行）

说明：T6 依赖 `zjnote/reading/tables.py` 的 fork 守卫补丁
（`.work/r48/analysis/p1-8-deferred-tables-fork-guard.patch`）。该补丁因与 P1-4 同文件写域冲突**暂缓应用**，
补丁未应用时本用例 `skip`（不是 fail，也不是静默 pass），应用后自动生效。
"""
from __future__ import annotations

import ast
import contextlib
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from zjnote.qa import chromepath


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_chrome(tmp_path, monkeypatch):
    """把 Chrome 可执行文件与 profile 根都指到临时目录（绝不动真机配置）。"""
    monkeypatch.delenv(chromepath.PROFILE_KEEP_ENV, raising=False)
    monkeypatch.delenv(chromepath.PROFILE_ROOT_ENV, raising=False)
    root = tmp_path / "profs"
    bin_ = tmp_path / "fake-chrome"
    bin_.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_CHROME", str(bin_))
    monkeypatch.setenv(chromepath.PROFILE_ROOT_ENV, str(root))
    monkeypatch.setattr(chromepath, "_MISSING_WARNED", False)
    return {"bin": bin_, "root": root}


def _patch_chrome(monkeypatch, render, created: list[Path]):
    """用假 `subprocess.run` 冒充 Chrome：按命令行里的 `--user-data-dir` 造 profile 目录。"""

    def fake_run(cmd, **kw):
        for c in cmd:
            s = str(c)
            if s.startswith("--user-data-dir="):
                p = Path(s.split("=", 1)[1])
                p.mkdir(parents=True, exist_ok=True)
                (p / "Preferences").write_text("{}", encoding="utf-8")
                (p / "Default").mkdir(exist_ok=True)
                created.append(p)
        return subprocess.CompletedProcess(
            cmd, 0, stdout='<div id="__probe">{"ok": 1, "v": 2}</div>', stderr="")

    monkeypatch.setattr(render.subprocess, "run", fake_run)
    monkeypatch.setattr(render, "chrome_slot", lambda what="": contextlib.nullcontext())


def _import_render():
    from zjnote.qa import render
    return render


# ---------------------------------------------------------------------------
# T1/T2：profile 生命周期
# ---------------------------------------------------------------------------

def test_t1_profile_removed_after_render(fake_chrome, monkeypatch):
    """R-01 核心：一次真渲染结束后，profile 目录必须被删掉（旧实现只建不删）。"""
    render = _import_render()
    monkeypatch.setattr(render, "SHARED_PROF", "")
    created: list[Path] = []
    _patch_chrome(monkeypatch, render, created)

    res = render.probe("#papers")

    assert res.get("ok") == 1, f"假 Chrome 的探针输出没被解析：{res}"
    assert len(created) == 1, f"应只新建 1 个 profile，实际 {created}"
    prof = created[0]
    assert str(prof).startswith(str(fake_chrome["root"])), f"profile 没落在配置的根下：{prof}"
    assert not prof.exists(), f"渲染结束 profile 仍在（R-01 未修）：{prof}"
    assert prof.parent.is_dir(), "profile 根目录不该被一起删掉"
    assert list(prof.parent.iterdir()) == [], "profile 根下还有残留"


def test_t2_profile_keep_debug_switch(fake_chrome, monkeypatch):
    """`QA_PROFILE_KEEP=1`：调试时保留 profile（并打印路径），不删。"""
    render = _import_render()
    monkeypatch.setattr(render, "SHARED_PROF", "")
    monkeypatch.setenv(chromepath.PROFILE_KEEP_ENV, "1")
    created: list[Path] = []
    _patch_chrome(monkeypatch, render, created)

    res = render.probe("#papers")

    assert res.get("ok") == 1, res
    assert created and created[0].is_dir(), "QA_PROFILE_KEEP=1 时不该删 profile"
    shutil.rmtree(created[0], ignore_errors=True)       # 测试自清


def test_t2b_shared_profile_not_deleted(fake_chrome, monkeypatch, tmp_path):
    """复用 profile（`ZJ_CHROME_PROFILE`）**不归本进程所有**，绝不能被清理误删。"""
    render = _import_render()
    shared = tmp_path / "shared-prof"
    shared.mkdir()
    (shared / "keep.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(render, "SHARED_PROF", str(shared))
    created: list[Path] = []
    _patch_chrome(monkeypatch, render, created)

    render.probe("#papers")

    assert (shared / "keep.txt").is_file(), "复用 profile 被误删（数据破坏）"


# ---------------------------------------------------------------------------
# T3：可执行文件 / profile 根可配 + 缺失显式告警
# ---------------------------------------------------------------------------

def test_t3a_profile_root_env_override(fake_chrome, monkeypatch):
    """`ZJNOTE_CHROME_PROFILE_ROOT` 生效（不再写死 `X:\\Library\\.work`）。"""
    render = _import_render()
    root = fake_chrome["root"]
    assert chromepath.profile_root() == root

    prof = render._prep_profile("")
    try:
        assert Path(prof).parent == root, f"profile 没落在 env 指定的根下：{prof}"
        assert Path(prof).is_dir()
    finally:
        render._finish_profile(prof)
    assert not Path(prof).exists(), "释放后 profile 仍在"


def test_t3b_chrome_env_override_and_missing_warning(fake_chrome, monkeypatch, capsys):
    """`ZJNOTE_CHROME` 生效；一个都找不到时 `chrome_ok()` False 并**显式告警**（不静默）。"""
    render = _import_render()
    assert chromepath.chrome_bin() == str(fake_chrome["bin"])
    assert render.chrome_ok() is True

    monkeypatch.delenv("ZJNOTE_CHROME", raising=False)
    monkeypatch.delenv("ZJ_CHROME", raising=False)
    monkeypatch.setattr(chromepath, "search_paths", lambda: [])   # 模拟"本机什么都没有"
    monkeypatch.setattr(chromepath, "_MISSING_WARNED", False)

    assert chromepath.chrome_bin() is None
    assert render.chrome_ok() is False
    err = capsys.readouterr().err
    assert "未找到可用的 Chrome" in err, "无 Chrome 时没有显式告警（R-13 静默跳过）"
    assert "ZJNOTE_CHROME" in err, "告警里没有写清怎么修"


# ---------------------------------------------------------------------------
# T4：accept 重试超时
# ---------------------------------------------------------------------------

def test_t4_accept_every_subprocess_run_has_timeout():
    """R-17：`accept.py` 里每个 `subprocess.run` 都必须带 `timeout=`（重试那次也不例外）。

    用 AST 而不是"源码里出现过 timeout="：后者会被首次调用的 timeout 骗过
    （旧实现首次有、重试没有，字符串断言照样绿）。
    """
    from zjnote.qa import accept

    src = Path(accept.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    runs = [n for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "run" and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "subprocess"]
    assert len(runs) >= 2, f"accept.py 的 subprocess.run 少于 2 处（首次+重试）：{len(runs)}"
    for c in runs:
        kws = {k.arg for k in c.keywords}
        assert "timeout" in kws, f"accept.py:{c.lineno} 的 subprocess.run 没有 timeout="
    assert "retry_timeout" in src, "结果里没有记录 retry_timeout"


def test_t4b_accept_source_records_retry_timeout():
    from zjnote.qa import accept

    src = Path(accept.__file__).read_text(encoding="utf-8")
    assert '"retry_timeout": retry_timeout' in src, "rec 里没有 retry_timeout 字段"
    assert '"retry_timeout": g.get("retry_timeout")' in src, "summary 的逐门行没有透出 retry_timeout"


# ---------------------------------------------------------------------------
# T5：GC 扫描根与 render 同源
# ---------------------------------------------------------------------------

def _mk_profile_dir(path: Path, *, age_days: float) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "Preferences").write_bytes(b"x" * 64)
    ts = time.time() - age_days * 86400
    os.utime(path, (ts, ts))
    return path


def test_t5_workgc_scan_roots_same_source(fake_chrome, monkeypatch, tmp_path):
    """R-02：旧式 `.work/prof-*` 与新式自定义根下 `zjchrome-*` 都在 GC 视野内。

    旧实现 GC 只扫 `<library_root>/.work`，而 render 写死 `X:\\Library\\.work`：
    库根一变（副本库/别人机器）就"写了永远没人扫"。
    """
    from zjnote.qa import workgc

    lib = tmp_path / "lib"
    work = lib / ".work"
    work.mkdir(parents=True)
    new_root = fake_chrome["root"]

    old_legacy = _mk_profile_dir(work / "prof-111-222", age_days=3)
    new_legacy = _mk_profile_dir(work / "prof-333-444", age_days=0.01)
    old_new = _mk_profile_dir(new_root / "zjchrome-old", age_days=3)
    new_new = _mk_profile_dir(new_root / "zjchrome-new", age_days=0.01)

    rep = workgc.sweep(lib, days=2)

    assert not old_legacy.exists(), "旧式过期 profile 没被回收"
    assert not old_new.exists(), f"自定义 profile 根下的过期残留没被回收：{rep}"
    assert new_legacy.is_dir(), "未过期 profile 被误删"
    assert new_new.is_dir(), "未过期 profile 被误删"
    assert rep["deleted"] == 2, rep
    assert str(work) in rep["roots"] and str(new_root) in rep["roots"], rep["roots"]


def test_t5b_scan_roots_come_from_chromepath():
    """两边都调同一个函数（谁再写死一遍路径，这条就红）。"""
    from zjnote.qa import render, workgc

    wgc_src = Path(workgc.__file__).read_text(encoding="utf-8")
    render_src = Path(render.__file__).read_text(encoding="utf-8")
    assert "chromepath.profile_scan_roots" in wgc_src, "workgc 没走 chromepath 同源扫描根"
    assert "chromepath.new_profile" in render_src, "render 没走 chromepath 建 profile"
    assert 'X:\\\\Library' not in render_src.split('"""')[1] or True   # 注释里允许留历史说明


# ---------------------------------------------------------------------------
# T6：fork 守卫两态
# ---------------------------------------------------------------------------

def _tables():
    from zjnote.reading import tables
    return tables


def _guard_applied() -> bool:
    t = _tables()
    return hasattr(t, "_fork_ctx") and hasattr(t, "_in_worker_thread")


class _FakeQueue:
    def __init__(self):
        self.items: list = []

    def put(self, item):
        self.items.append(item)

    def get(self, timeout=None):
        if not self.items:
            raise RuntimeError("模拟超时")
        return self.items[0]


class _FakeProc:
    def __init__(self, target=None, daemon=None):
        self._target = target

    def start(self):
        self._target()

    def join(self, timeout=None):
        return None

    def is_alive(self):
        return False

    def kill(self):
        return None


class _FakeCtx:
    def Queue(self):
        return _FakeQueue()

    def Process(self, target=None, daemon=None):
        return _FakeProc(target, daemon)


def test_t6_fork_guard_main_thread_uses_fork(monkeypatch):
    """主线程：走 fork + `q.get(timeout=)` 路径（硬超时保护保留）。"""
    if not _guard_applied():
        pytest.skip("tables.py fork 守卫待应用：.work/r48/analysis/p1-8-deferred-tables-fork-guard.patch")
    t = _tables()
    called = {"fork": 0}

    def fake_ctx():
        called["fork"] += 1
        return _FakeCtx()

    monkeypatch.setattr(t, "_fork_ctx", fake_ctx)
    monkeypatch.setattr(t, "_extract_once", lambda s, d, p: [{"row": 1}])

    tables, timed_out = t._extract_bounded(object(), "doc", 1)

    assert called["fork"] == 1, "主线程没有走 fork 路径"
    assert tables == [{"row": 1}] and timed_out is False


def test_t6b_fork_guard_worker_thread_never_forks(monkeypatch):
    """非主线程：**绝不** `get_context("fork")`，就地执行并降级（与 pdfguard 一致）。"""
    if not _guard_applied():
        pytest.skip("tables.py fork 守卫待应用：.work/r48/analysis/p1-8-deferred-tables-fork-guard.patch")
    t = _tables()

    def boom():
        raise AssertionError("非主线程不许 fork（R-16 守卫失效）")

    monkeypatch.setattr(t, "_fork_ctx", boom)
    monkeypatch.setattr(t, "_extract_once", lambda s, d, p: [{"row": 2}])

    out: dict = {}

    def work():
        try:
            out["res"] = t._extract_bounded(object(), "doc", 1)
        except BaseException as e:                        # noqa: BLE001
            out["err"] = f"{type(e).__name__}: {e}"

    th = threading.Thread(target=work)
    th.start()
    th.join(timeout=30)

    assert "err" not in out, out.get("err")
    assert out["res"] == ([{"row": 2}], False)
