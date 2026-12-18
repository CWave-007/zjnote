"""第 21 轮（v1.22.0）回归测试：综述版本治理 + 统计记忆。

对应本轮用户五条诉求中可离线断言的几条：
  ① 版本文件完整性：下拉只列**真实存在**的版本；
  ② 版本保留策略：默认保留最近 **5** 版，置顶上限 **4**，被清理的版本**直接删除、不进归档**；
  ③ 统计类端点用记忆化（`zjnote.core.memo`）——过期不清空，先给旧值再后台刷新。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


# ---------------------------------------------------------------- fixtures
def _mk_run(settings, slug: str, seq: int, *, chosen: bool = False,
            pinned: bool = False, make_file: bool = True, run_id: str | None = None) -> str:
    """在临时库里造一个版本行（可选造出真实 md 文件）。"""
    from zjnote.core import store

    from zjnote.survey import runs as _R

    rid = run_id or f"{slug}-v{seq:03d}"
    d = _R._dir(settings, slug)          # 与生产同一目录约定
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{rid}.md"
    if make_file:
        p.write_text(f"# v{seq}\n\n内容 {seq}\n", encoding="utf-8")
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT INTO survey_runs(run_id, slug, seq, path, mode, created_at, metrics_json,"
            " chosen, pinned, status) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (rid, slug, seq, str(p), "full", f"2026-11-05T09:{seq:02d}:00",
             json.dumps({"score": 50 + seq}), 1 if chosen else 0, 1 if pinned else 0, "ok"))
        conn.commit()
    finally:
        conn.close()
    _R._forget_run_files()               # 版本文件快照失效
    return rid


@pytest.fixture()
def slug(settings):
    from zjnote.core import store

    s = "qa--round21"
    conn = store.connect(settings)
    try:
        conn.execute("INSERT OR REPLACE INTO survey_slices(slug, kind, domain, title, papers_cnt,"
                     " stale) VALUES(?,?,?,?,?,0)", (s, "tax", "qa", "第21轮测试切片", 3))
        conn.commit()
    finally:
        conn.close()
    return s


# ---------------------------------------------------------------- ① 完整性
def test_history_hides_versions_without_file(settings, slug):
    """下拉（history）绝不能列出"文件已不在"的版本——旧实现会把它们列出来，点开空白。"""
    from zjnote.survey import runs as R

    good = _mk_run(settings, slug, 1)
    gone = _mk_run(settings, slug, 2, make_file=False)
    ids = [h["run_id"] for h in R.history(settings, slug)]
    assert good in ids
    assert gone not in ids


def test_list_slugs_counts_only_existing(settings, slug):
    """切片列表里的"版本数"必须是**能点开**的版本数。"""
    from zjnote.survey import runs as R

    _mk_run(settings, slug, 1)
    _mk_run(settings, slug, 2, make_file=False)
    row = [x for x in R.list_slugs(settings) if x["slug"] == slug][0]
    assert row["runs"] == 1


# ---------------------------------------------------------------- ② 治理策略
def test_pin_limit_is_four(settings, slug):
    """置顶上限 4：第 5 次必须被拒绝并**说明原因**（返回 dict，而不是静默失败）。"""
    from zjnote.survey import runs as R

    ids = [_mk_run(settings, slug, i) for i in range(1, 7)]
    oks = [R.pin(settings, rid, True) for rid in ids[:4]]
    assert all(r.get("ok") for r in oks)
    fifth = R.pin(settings, ids[4], True)
    assert fifth["ok"] is False
    assert fifth["limit"] == R.MAX_PINNED == 4
    assert "最多置顶" in fifth["error"]
    # 取消置顶后再置顶是可以的
    R.pin(settings, ids[0], False)
    assert R.pin(settings, ids[4], True)["ok"] is True


def test_cleanup_keeps_five_newest_and_deletes_without_archive(settings, slug):
    """cleanup：保留最近 5 版 → 更老的**文件被删且不进 survey_archive**（用户决策）。"""
    from zjnote.survey import runs as R

    ids = [_mk_run(settings, slug, i) for i in range(1, 9)]
    files = {rid: Path(str(R.get_run(settings, rid)["path"])) for rid in ids}
    arc = Path(settings.data_dir) / "survey_archive" / slug
    before = len(list(arc.glob("*"))) if arc.is_dir() else 0

    res = R.cleanup_runs(settings, slug)          # 默认 keep=5，archive=False
    assert sorted(res["removed"]) == ids[:3]      # 最老的 3 版被删
    assert len(res["kept"]) == 5
    for rid in ids[:3]:
        assert not files[rid].exists(), f"{rid} 正文仍在磁盘"
    after = len(list(arc.glob("*"))) if arc.is_dir() else 0
    assert after == before, "被清理的版本被复制进了 survey_archive（按用户决策不该留副本）"
    left = [h["run_id"] for h in R.history(settings, slug)]
    assert left == sorted(ids[3:], reverse=True)


def test_cleanup_exempts_pinned_and_chosen(settings, slug):
    """置顶与当前选用**永不**被清理（即使它在最老的一端）。"""
    from zjnote.survey import runs as R

    ids = [_mk_run(settings, slug, i) for i in range(1, 9)]
    R.pin(settings, ids[0], True)
    conn = __import__("zjnote.core.store", fromlist=["connect"]).connect(settings)
    try:
        conn.execute("UPDATE survey_runs SET chosen=1 WHERE run_id=?", (ids[1],))
        conn.commit()
    finally:
        conn.close()
    res = R.cleanup_runs(settings, slug)
    assert ids[0] in res["kept"] and ids[1] in res["kept"]
    assert ids[2] in res["removed"]               # 第 3 老的不受保护 → 被删


def test_delete_run_default_no_archive(settings, slug):
    """delete_run 默认**不留副本**（旧行为是 archive=True）。"""
    from zjnote.survey import runs as R

    rid = _mk_run(settings, slug, 1)
    path = Path(str(R.get_run(settings, rid)["path"]))
    arc = Path(settings.data_dir) / "survey_archive" / slug
    before = len(list(arc.glob("*"))) if arc.is_dir() else 0
    res = R.delete_run(settings, rid)
    assert res["ok"] and res["archived"] == []
    assert not path.exists()
    assert R.get_run(settings, rid) is None
    after = len(list(arc.glob("*"))) if arc.is_dir() else 0
    assert after == before


# ---------------------------------------------------------------- ③ 统计记忆
def test_memo_get_and_invalidate():
    from zjnote.core import memo

    memo.invalidate()
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        return calls["n"]

    assert memo.get("k1", 60, fn) == 1
    assert memo.get("k1", 60, fn) == 1        # 命中
    memo.invalidate("k")
    assert memo.get("k1", 60, fn) == 2        # 清了以后重算
    assert memo.invalidate("nope") == 0
    assert memo.info()["k1"] > 0


def test_memo_swr_returns_stale_then_refreshes():
    """过期时**先给旧值**（不阻塞），后台线程刷新后变成新值。"""
    import time

    from zjnote.core import memo

    memo.invalidate()
    n = {"v": 1}
    assert memo.get_swr("s1", 0.05, lambda: n["v"]) == 1
    n["v"] = 2
    time.sleep(0.12)                       # 过期
    assert memo.get_swr("s1", 0.05, lambda: n["v"]) == 1   # 旧值秒回
    got = 1
    for _ in range(50):                    # 后台线程应在 1 s 内换上新值
        time.sleep(0.05)
        got = memo.get_swr("s1", 0.05, lambda: n["v"])
        if got == 2:
            break
    assert got == 2


def test_memo_failure_does_not_poison_cache():
    from zjnote.core import memo

    memo.invalidate()

    def boom():
        raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        memo.get("bad", 60, boom)
    assert "bad" not in memo.info()
