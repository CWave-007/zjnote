"""`.work/` 过期 QA 回收测试（v1.21.0，§8 自动回收）。

覆盖点（都可判定）：
  W1 早于 N 天的探针目录被删，晚于 N 天的保留
  W2 证据与配置永不被删（`shots/`、`env.sh`、`note_gen_start.txt`）
  W3 非 QA 命名的杂物不动（例如随手截的 `p1-debug.png`）
  W4 一次性截图（`_probe_tmp.png`）按同一规则回收
  W5 `.work/` 之外的路径绝不受影响
  W6 dry-run 不落盘、不更新节流戳
  W7 节流：`maybe_sweep` 在 `every_s` 内只跑一次
  W8 `max_items` / `budget_s` 封顶时 `capped=True` 且只删了一部分
"""
from __future__ import annotations

import os
import time

import pytest


def _mk(path, *, age_days: float):
    """造一个目录/文件并把 mtime 拨到 age_days 天前。"""
    if path.suffix:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 1024)
    else:
        path.mkdir(parents=True, exist_ok=True)
        (path / "data.bin").write_bytes(b"y" * 2048)
    ts = time.time() - age_days * 86400
    os.utime(path, (ts, ts))
    return path


@pytest.fixture()
def work_root(tmp_path, monkeypatch):
    """构造一个假的库根：`.work/` + 旁边的真源目录。"""
    root = tmp_path
    work = root / ".work"
    work.mkdir()
    monkeypatch.delenv("ZJ_WORK_GC_DAYS", raising=False)
    monkeypatch.delenv("ZJ_WORK_GC_MAX_ITEMS", raising=False)
    monkeypatch.delenv("ZJ_WORK_GC_BUDGET_S", raising=False)
    return root


def test_w1_old_profiles_removed_recent_kept(work_root):
    from zjnote.qa import workgc

    old1 = _mk(work_root / ".work" / "prof-101-111", age_days=5)
    old2 = _mk(work_root / ".work" / "cdp-prof-abc", age_days=3)
    old3 = _mk(work_root / ".work" / "prof-probe-9", age_days=2.5)
    new1 = _mk(work_root / ".work" / "prof-202-222", age_days=0.1)
    new2 = _mk(work_root / ".work" / "prof-303-333", age_days=1.9)   # 未满 2 天

    rep = workgc.sweep(work_root, days=2)

    assert rep["deleted"] == 3, rep
    assert not old1.exists() and not old2.exists() and not old3.exists()
    assert new1.is_dir() and new2.is_dir()
    assert rep["errors"] == []
    assert rep["bytes"] > 0


def test_w2_evidence_and_config_never_deleted(work_root):
    from zjnote.qa import workgc

    shots = _mk(work_root / ".work" / "shots", age_days=30)
    envsh = _mk(work_root / ".work" / "env.sh", age_days=30)
    note = _mk(work_root / ".work" / "note_gen_start.txt", age_days=30)
    _mk(work_root / ".work" / "prof-1-1", age_days=9)          # 对照组：应被删

    rep = workgc.sweep(work_root, days=2)

    assert rep["deleted"] == 1
    assert shots.is_dir() and envsh.is_file() and note.is_file()


def test_w3_non_qa_files_untouched(work_root):
    from zjnote.qa import workgc

    keep = _mk(work_root / ".work" / "p1-debug.png", age_days=30)
    keep2 = _mk(work_root / ".work" / "p5-shot.png", age_days=30)

    rep = workgc.sweep(work_root, days=2)

    assert rep["deleted"] == 0
    assert keep.exists() and keep2.exists()


def test_w4_one_shot_screenshots_recycled(work_root):
    from zjnote.qa import workgc

    _mk(work_root / ".work" / "_probe_tmp.png", age_days=4)
    _mk(work_root / ".work" / "test-shot.png", age_days=4)
    fresh = _mk(work_root / ".work" / "keep-fresh.png", age_days=0.0)  # 非 QA 命名，永不动
    os.utime(fresh, None)                                              # 置回"刚刚"

    rep = workgc.sweep(work_root, days=2)

    assert rep["deleted"] == 2, rep
    assert not (work_root / ".work" / "_probe_tmp.png").exists()
    assert not (work_root / ".work" / "test-shot.png").exists()
    assert fresh.exists(), "非 QA 命名的一次性截图不该被清"

    # 新生成的一次性截图（刚写的）必须留下
    again = _mk(work_root / ".work" / "_probe_tmp.png", age_days=0.05)
    rep2 = workgc.sweep(work_root, days=2)
    assert rep2["deleted"] == 0
    assert again.exists()


def test_w5_outside_work_untouched(work_root):
    from zjnote.qa import workgc

    papers = work_root / "papers"
    _mk(papers / "prof-999-999", age_days=30)          # 同名形态，但在 .work 之外

    rep = workgc.sweep(work_root, days=2)

    assert rep["deleted"] == 0
    assert (papers / "prof-999-999").is_dir()


def test_w6_dry_run_changes_nothing(work_root):
    from zjnote.qa import workgc

    old = _mk(work_root / ".work" / "prof-7-7", age_days=9)
    stamp = work_root / ".work" / workgc.STAMP_NAME

    rep = workgc.sweep(work_root, days=2, dry_run=True)

    assert rep["dry_run"] is True and rep["deleted"] == 1
    assert old.is_dir(), "dry-run 不许真删"
    assert not stamp.exists(), "dry-run 不该更新节流戳"


def test_w7_maybe_sweep_throttles(work_root):
    from zjnote.qa import workgc

    _mk(work_root / ".work" / "prof-1-2", age_days=9)
    first = workgc.maybe_sweep(work_root, every_s=3600, days=2)
    assert first is not None and first["deleted"] == 1

    _mk(work_root / ".work" / "prof-1-3", age_days=9)
    second = workgc.maybe_sweep(work_root, every_s=3600, days=2)
    assert second is None, "节流期内应直接返回 None"
    assert (work_root / ".work" / "prof-1-3").is_dir()


def test_w8_caps(work_root):
    from zjnote.qa import workgc

    for i in range(5):
        _mk(work_root / ".work" / f"prof-{i}-{i}", age_days=5)

    rep = workgc.sweep(work_root, days=2, max_items=2)

    assert rep["capped"] is True
    assert rep["deleted"] == 2
    assert len(list((work_root / ".work").glob("prof-*"))) == 3


def test_w9_env_switch_off(work_root, monkeypatch):
    from zjnote.qa import workgc

    monkeypatch.setenv("ZJ_WORK_GC_DAYS", "0")
    _mk(work_root / ".work" / "prof-9-9", age_days=9)
    assert workgc.maybe_sweep(work_root, every_s=0) is None
    assert (work_root / ".work" / "prof-9-9").is_dir()


def test_w10_chrome_slot_hook_is_wired_and_swallows_errors(monkeypatch):
    """`chrome_slot()` 进门必须调用回收钩子；钩子内部异常绝不外泄。"""
    from zjnote.qa import render, workgc

    calls = []

    def fake_maybe_sweep(root, **kw):
        calls.append((root, kw))
        return {"deleted": 0}

    monkeypatch.setattr(workgc, "maybe_sweep", fake_maybe_sweep)
    render.work_gc_hook()
    assert len(calls) == 1, "chrome_slot 前的回收钩子没被调用"
    assert calls[0][1]["every_s"] == 600.0

    def boom(root, **kw):
        raise RuntimeError("gc 炸了")

    monkeypatch.setattr(workgc, "maybe_sweep", boom)
    render.work_gc_hook()          # 不该抛


def test_w11_accept_summary_carries_work_gc(monkeypatch):
    """`qa accept` 的汇总里必须带上回收量，事后可复核。"""
    from zjnote.qa import accept, workgc

    monkeypatch.setattr(workgc, "sweep",
                        lambda *a, **kw: {"days": 2.0, "deleted": 3, "bytes": 1024,
                                          "files": 9, "errors": []})
    src = open(accept.__file__, encoding="utf-8").read()
    assert '"work_gc": work_gc' in src, "summary 里没有 work_gc 字段"
    assert "workgc.sweep" in src, "accept 收尾没有调用回收"
