"""r50 / B1-10：`jobs` 生命周期加固的回归测试（task-45）。

背景（第四十九轮 MC01-H2 / MC03-H3 / MC11-H6；证据 `.work/r50/` 的
`mc-a-02-mc01-fault.txt` / `mc-a-04-mc03-fault.txt` / `mc-d-jobs.txt`）：
  ① 任务完成/被淘汰即从 `_JOBS` pop → 迟到访问拿 KeyError 或库里永远 running（W7 反复红）；
  ② `jobs.progress()` 在非任务线程调用被**静默丢弃**；
  ③ `list_jobs` 被 `_LOCK` 卡 29.56 s（`_persist` 持锁期间），任务条一起僵住；
  ④ ask 无幂等：同题并发 2 thread / 4 msg；
  ⑤ `jobs` 表没有 `updated_at`，`mark_interrupted` 只能靠 started_at + 0.35 s 写探测近似。

本文件钉六类：
  A. 终态保留（有界 LRU + TTL）：淘汰后迟到访问返回**终态**，不是 None/KeyError；
  B. 非任务线程 `progress()` 回退到最近绑定任务，且**绝不静默**（显式告警一次）；
  C. `list_jobs` 在长写锁下仍快返回，且**锁下 <100 ms**；
  D. ask 幂等：同指纹 TTL 内复用进行中/刚完成任务（`deduped=True`），并发只建 1 个；
  E. `updated_at` 迁移幂等 + `_persist` 写它 + `mark_interrupted` 精确判据（无参旧语义不变）；
  F. Future 异常显式记录（不静默、不留幽灵 running）。
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest


# ---------------------------------------------------------------------------
# 工具 / 状态隔离
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _reset_jobs_state():
    """进程级 jobs 状态复位（模块全局，不清会串味到 W7 之类的后续门禁）。"""
    from zjnote.api import jobs
    yield
    with jobs._LOCK:
        jobs._JOBS.clear()
        jobs._RETIRED.clear()
        jobs._RETIRED_AT.clear()
    jobs._TLS.jid = ""
    jobs._LAST_BOUND.update({"jid": "", "at": 0.0})
    jobs._NOJID.update({"fallback": 0, "dropped": 0, "warned": False})
    jobs._FUTURE_ERRORS.clear()
    with jobs._DEDUP_LOCK:
        jobs._DEDUP.clear()


def _bind(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    return jobs


def _wait(jobs, jid: str, timeout: float = 5.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in ("done", "error", "interrupted", "cancelled", "timeout"):
            return j
        time.sleep(0.02)
    return jobs.get(jid) or {}


def _db(settings):
    conn = sqlite3.connect(str(settings.db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _insert_job(settings, jid: str, status: str, created: str,
                started: str | None = None, updated: str | None = None) -> None:
    conn = _db(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO jobs(job_id,name,status,created_at,started_at,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (jid, "r50-lifecycle", status, created, started or created, updated))
        conn.commit()
    finally:
        conn.close()


def _ts(delta_s: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + delta_s))


def _hold_write_lock(settings, seconds: float):
    """外部连接拿 SQLite 写锁（模拟导入建索引的长写事务），`seconds` 后自动释放。

    返回 `(released_event, conn)`；调用方也可提前 `conn.rollback()` 释放。
    """
    conn = sqlite3.connect(str(settings.db_path), timeout=1.0, check_same_thread=False)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('r50-b10-hold','1')")
    released = threading.Event()

    def _release():
        if released.is_set():
            return
        try:
            conn.rollback()
        finally:
            try:
                conn.close()
            except Exception:                                  # noqa: BLE001
                pass
            released.set()

    timer = threading.Timer(seconds, _release)
    timer.daemon = True
    timer.start()
    return released, conn


# ---------------------------------------------------------------------------
# A. 终态保留：淘汰 ≠ 消失（迟到访问返回终态）
# ---------------------------------------------------------------------------

def test_late_access_after_eviction_returns_terminal(settings):
    """`_trim` 淘汰终态任务后，`get()` 仍返回**终态快照**（旧实现返回 None → "任务不存在"）。"""
    jobs = _bind(None)                    # 不落库：隔离掉 DB，只验证终态保留
    n_extra = jobs.MAX_KEEP + 8
    with jobs._LOCK:
        for i in range(n_extra):
            jid = f"r50-ev-{i:03d}"
            jobs._JOBS[jid] = {
                "job_id": jid, "name": "r50-evict", "status": "done",
                "created_at": _ts(-100 + i), "started_at": _ts(-100 + i),
                "finished_at": _ts(-50 + i), "result": {"token": f"ok-{i}"},
                "progress": [], "progress_done": 1, "progress_total": 1,
                "progress_msg": "", "progress_unit": "篇", "cancel_requested": 0,
            }
        jobs._trim()
    evicted = [jid for jid in (f"r50-ev-{i:03d}" for i in range(n_extra))
               if jid not in jobs._JOBS]
    assert evicted, "测试前置失败：_trim 没有淘汰任何终态任务"
    for jid in evicted:
        got = jobs.get(jid)
        assert got is not None, f"淘汰后迟到访问拿不到任务（旧实现 KeyError/None）：{jid}"
        assert got.get("status") == "done", got
        assert (got.get("result") or {}).get("token", "").startswith("ok-"), got
        assert got.get("from_retired") is True, "迟到访问没有标记为终态保留快照"


def test_terminal_retention_is_bounded_and_expires(settings):
    """终态保留是**有界 LRU + TTL**：不无界增长，过期后清除。"""
    from zjnote.api import jobs
    _bind(None)
    with jobs._LOCK:
        for i in range(jobs.TERMINAL_KEEP_MAX + 20):
            jobs._retire_locked({"job_id": f"r50-lru-{i:03d}", "status": "done",
                                 "created_at": _ts(-10), "finished_at": _ts(-5),
                                 "result": None, "progress": []})
        assert len(jobs._RETIRED) <= jobs.TERMINAL_KEEP_MAX, "终态保留没有上界"
        assert "r50-lru-000" not in jobs._RETIRED, "有界 LRU 没丢最旧条目"
        newest = f"r50-lru-{jobs.TERMINAL_KEEP_MAX + 19:03d}"
        assert newest in jobs._RETIRED
        # TTL 过期 → 迟到访问不再返回它，且条目被清掉
        stale_id = f"r50-lru-{jobs.TERMINAL_KEEP_MAX - 5:03d}"
        assert stale_id in jobs._RETIRED, "测试前置失败：该条目应仍在保留窗口内"
        jobs._RETIRED_AT[stale_id] = time.time() - jobs.TERMINAL_KEEP_S - 5
    assert jobs.get(stale_id) is None, "过期终态仍被返回"
    assert stale_id not in jobs._RETIRED, "过期终态没有被清掉"


def test_terminal_retention_visible_in_list_jobs(settings):
    """**任务条视角**：淘汰后 `list_jobs()` 仍能看到终态（不会凭空消失）。"""
    jobs = _bind(None)
    with jobs._LOCK:
        for i in range(jobs.MAX_KEEP + 4):
            jid = f"r50-ls-{i:03d}"
            jobs._JOBS[jid] = {"job_id": jid, "name": "r50-list", "status": "done",
                               "created_at": _ts(-60 + i), "started_at": _ts(-60 + i),
                               "finished_at": _ts(-30 + i), "result": None, "progress": [],
                               "progress_done": 0, "progress_total": 0, "progress_msg": "",
                               "progress_unit": "篇", "cancel_requested": 0}
        jobs._trim()
    evicted = [jid for jid in (f"r50-ls-{i:03d}" for i in range(jobs.MAX_KEEP + 4))
               if jid not in jobs._JOBS]
    assert evicted, "测试前置失败：_trim 没有淘汰任何终态任务"
    items = jobs.list_jobs(limit=100)
    got = {x["job_id"]: x for x in items}
    missing = [jid for jid in evicted if jid not in got]
    assert not missing, f"被淘汰的终态任务从任务条上消失了：{missing}"
    assert got[evicted[0]]["status"] == "done", got[evicted[0]]


# ---------------------------------------------------------------------------
# B. 非任务线程 progress：回退到最近绑定任务 + 绝不静默
# ---------------------------------------------------------------------------

def test_progress_from_non_task_thread_falls_back_to_bound_job(settings, capsys):
    """任务里 spawn 的 worker（无 `_TLS.jid`）调 `progress()` → 落到最近绑定任务，不丢。"""
    from zjnote.api import jobs
    _bind(settings)
    jobs._NOJID.update({"fallback": 0, "dropped": 0, "warned": False})

    def _task():
        def _worker():
            time.sleep(0.1)               # 等任务线程先绑定
            jobs.progress(3, 7, "worker 上报", unit="页")   # 故意不传 jid
        th = threading.Thread(target=_worker, name="r50-worker", daemon=True)
        th.start()
        th.join(3.0)
        time.sleep(0.1)
        return "ok"

    jid = jobs.submit("r50-worker-progress", _task)
    j = _wait(jobs, jid)
    assert j.get("status") == "done", j
    got = jobs.get(jid) or {}
    assert got.get("progress_done") == 3, f"非任务线程的进度被静默丢弃：{got.get('progress_done')}"
    assert got.get("progress_total") == 7
    assert got.get("progress_unit") == "页"
    assert jobs._NOJID["fallback"] >= 1, "回退绑定没有计数（等于静默）"
    out = capsys.readouterr().out
    assert "回退绑定到最近任务" in out, f"回退没有任何告警（静默是缺陷本身）：\n{out[-500:]}"


def test_progress_without_context_warns_once_instead_of_silent_drop(settings, capsys):
    """连回退都没有时：**显式告警一次**（旧实现 `return` 静默丢，MC01-H2）。"""
    from zjnote.api import jobs
    _bind(settings)
    jobs._TLS.jid = ""
    jobs._LAST_BOUND.update({"jid": "", "at": 0.0})
    jobs._NOJID.update({"fallback": 0, "dropped": 0, "warned": False})
    jobs.progress(1, 2, "无上下文 1")
    jobs.progress(2, 2, "无上下文 2")
    assert jobs._NOJID["dropped"] == 2, "无上下文的 progress 没有被计数（静默丢）"
    out = capsys.readouterr().out
    assert out.count("这条进度被丢弃") == 1, f"告警不是「只喊一次」：{out[-800:]}"
    assert jobs._NOJID["warned"] is True


# ---------------------------------------------------------------------------
# C. list_jobs：长写锁下快返回 + 锁下 <100 ms
# ---------------------------------------------------------------------------

def test_list_jobs_fast_under_long_write_lock(settings):
    """外部写锁 3 s 期间，`list_jobs()` 必须 <0.5 s 返回并仍能看到任务（旧实现 29.56 s）。"""
    jobs = _bind(settings)
    jid = jobs.submit("r50-list-under-lock", lambda: time.sleep(1.0) or "ok")
    released, blocker = _hold_write_lock(settings, 3.0)
    try:
        t0 = time.time()
        items = jobs.list_jobs()
        dt = time.time() - t0
        assert dt < 0.5, f"list_jobs 在长写锁下用了 {dt:.2f}s（旧实现被卡 29.56 s）"
        assert any(x.get("job_id") == jid for x in items), "库忙时任务条丢了内存里的任务"
    finally:
        try:
            blocker.rollback()
            blocker.close()
        except Exception:                                        # noqa: BLE001
            pass
        released.set()


def test_list_jobs_holds_lock_under_100ms(settings):
    """`list_jobs` 持 `_LOCK` 的时间 <100 ms（锁外做 I/O 是本次修复的核心）。"""
    jobs = _bind(settings)
    for _ in range(3):
        jobs.submit("r50-lock-budget", lambda: "ok")
    time.sleep(0.3)
    waits: list[float] = []
    stop = threading.Event()

    def _probe():
        while not stop.is_set():
            t0 = time.time()
            with jobs._LOCK:
                pass
            waits.append(time.time() - t0)
            time.sleep(0.001)

    th = threading.Thread(target=_probe, name="r50-lock-probe", daemon=True)
    th.start()
    try:
        for _ in range(40):
            jobs.list_jobs()
    finally:
        stop.set()
        th.join(2.0)
    assert waits, "锁探针没有跑起来"
    assert max(waits) < 0.1, f"list_jobs 锁下最长 {max(waits) * 1000:.1f}ms（要求 <100 ms）"


# ---------------------------------------------------------------------------
# D. ask 幂等：指纹 TTL 内复用同一 job / 并发只建一个
# ---------------------------------------------------------------------------

def test_submit_dedup_concurrent_only_one_job(settings):
    """同指纹 4 个并发提交 → 只跑 1 个任务、同一个 job_id、后 3 个 `deduped=True`。"""
    jobs = _bind(settings)
    calls = {"n": 0}
    lock = threading.Lock()

    def _work():
        with lock:
            calls["n"] += 1
        time.sleep(0.4)
        return {"token": "ask-ok"}

    key = jobs.dedupe_key("ask", "同一个问题", 8, {"thread": ""})
    barrier = threading.Barrier(4)
    results: list[tuple[str, bool]] = []

    def _call():
        barrier.wait()
        results.append(jobs.submit_dedup("ask", _work, dedup_key=key, dedup_ttl_s=60.0))

    ths = [threading.Thread(target=_call, name=f"r50-dedup-{i}") for i in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(5.0)
    t_wait = time.time()
    for _ in range(100):
        if calls["n"]:
            break
        time.sleep(0.05)
    waited = time.time() - t_wait
    assert len(results) == 4
    assert len({r[0] for r in results}) == 1, f"同指纹并发建了多个任务：{results}"
    assert sum(1 for r in results if r[1]) == 3, f"去重命中数不对：{results}"
    jid0 = results[0][0]
    assert calls["n"] == 1, (
        f"任务函数被跑了 {calls['n']} 次（旧实现 2 thread/4 msg）；"
        f"waited={waited:.2f}s job={(jobs.get(jid0) or {}).get('status')}; "
        f"threads={[(t.name, t.is_alive()) for t in threading.enumerate()]}; "
        f"future_err={jobs._FUTURE_ERRORS}")
    jid = results[0][0]
    assert _wait(jobs, jid).get("status") == "done"


def test_submit_dedup_reuses_finished_within_ttl_and_splits_on_ttl(settings):
    """刚完成（TTL 内）也复用；TTL 过期 / 指纹不同 → 新任务。"""
    jobs = _bind(settings)
    key = jobs.dedupe_key("ask", "TTL 问题", {"limit": 8})
    jid1, d1 = jobs.submit_dedup("ask", lambda: "a", dedup_key=key, dedup_ttl_s=60.0)
    assert d1 is False
    assert _wait(jobs, jid1).get("status") == "done"
    jid2, d2 = jobs.submit_dedup("ask", lambda: "b", dedup_key=key, dedup_ttl_s=60.0)
    assert (jid2, d2) == (jid1, True), "刚完成的任务在 TTL 内没有被复用"

    other = jobs.dedupe_key("ask", "另一个问题", {"limit": 8})
    jid3, d3 = jobs.submit_dedup("ask", lambda: "c", dedup_key=other, dedup_ttl_s=60.0)
    assert d3 is False and jid3 != jid1, "不同指纹被误去重"

    # TTL 过期：同一指纹超过 TTL → 重新建任务（不许无限期复用旧结果）
    ttl_key = jobs.dedupe_key("ask", "短 TTL 问题", {"limit": 8})
    ja, da = jobs.submit_dedup("ask", lambda: "e", dedup_key=ttl_key, dedup_ttl_s=0.2)
    assert da is False
    time.sleep(0.35)
    jb, db = jobs.submit_dedup("ask", lambda: "f", dedup_key=ttl_key, dedup_ttl_s=0.2)
    assert db is False and jb != ja, "指纹 TTL 过期后仍在复用旧任务"


def test_ask_endpoint_idempotent(settings, monkeypatch):
    """`POST /api/v1/ask` 同题连发两次：同一 job_id，第二次 `deduped: true`，只答一次。"""
    from fastapi.testclient import TestClient
    from zjnote import settings_store as _SS
    from zjnote.rag import answer as answer_mod

    calls = {"n": 0}

    class _Ans:
        def as_dict(self) -> dict:
            return {"claims": [], "citations": [], "model": "fake"}

    def _fake_ask(cur, question, **kw):                            # noqa: ANN001, ANN003
        calls["n"] += 1
        time.sleep(0.3)
        return _Ans()

    monkeypatch.setattr(answer_mod, "ask", _fake_ask)
    monkeypatch.setattr(_SS, "current", lambda: settings)

    from zjnote.api.app import create_app
    app = create_app(settings)
    with TestClient(app) as cli:
        r1 = cli.post("/api/v1/ask", json={"question": "R50 幂等验收：同一问题"})
        r2 = cli.post("/api/v1/ask", json={"question": "R50 幂等验收：同一问题"})
        assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
        j1, j2 = r1.json(), r2.json()
        assert j1.get("job_id"), j1
        assert j2.get("job_id") == j1["job_id"], f"同题两次提交给了两个任务：{j1} / {j2}"
        assert j2.get("deduped") is True, f"第二个请求没有标记 deduped：{j2}"
        jobs = _bind(settings)
        j = _wait(jobs, j1["job_id"], timeout=8.0)
        assert j.get("status") == "done", j
    assert calls["n"] == 1, f"同一问题被模型回答了 {calls['n']} 次（旧实现 2 thread/4 msg）"


def test_progress_three_way_consistency_mem_slim_db(settings):
    """W73/W74 依赖的"内存/瘦身视图/数据库三处一致"口径**不放宽**（本文件不改门禁，
    但要用同一判据守住：jobs 生命周期改动后三处仍逐字段一致）。"""
    jobs = _bind(settings)
    jid = jobs.submit("r50-three-way", lambda: time.sleep(0.8) or "ok")
    time.sleep(0.15)
    jobs.progress(3, 7, "批量翻译中", jid=jid, unit="页")
    assert jobs.flush(timeout=5.0), "落库没刷完（三处一致的前提失败）"
    mem = jobs.get(jid) or {}
    slim = [x for x in jobs.list_jobs(limit=100) if x.get("job_id") == jid]
    assert slim, "瘦身视图里没有该任务"
    slim = slim[0]
    conn = _db(settings)
    try:
        row = conn.execute("SELECT status, progress_done, progress_total, progress_unit"
                           " FROM jobs WHERE job_id=?", (jid,)).fetchone()
    finally:
        conn.close()
    assert row is not None, "数据库里没有该任务"
    trio = ((mem.get("progress_done"), mem.get("progress_total"), mem.get("progress_unit")),
            (slim.get("progress_done"), slim.get("progress_total"), slim.get("progress_unit")),
            (row["progress_done"], row["progress_total"], row["progress_unit"]))
    assert trio[0] == trio[1] == trio[2] == (3, 7, "页"), f"三处不一致：{trio}"


# ---------------------------------------------------------------------------
# E. updated_at 迁移 + _persist 写它 + mark_interrupted 精确判据
# ---------------------------------------------------------------------------

def test_migration_0019_idempotent_and_persist_writes_updated_at(settings):
    """迁移幂等：列只加一次、重复 migrate 零副作用；`_persist` 写 updated_at。"""
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
        assert cols.count("updated_at") == 1, f"updated_at 列不存在或重复：{cols}"
        applied = store.migrate(settings, conn)
        assert "0019_jobs_updated_at.sql" not in applied, "迁移重复执行（不幂等）"
        n = conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=19").fetchone()[0]
        assert n == 1, f"schema_migrations 里 0019 有 {n} 条（不幂等）"
        cols2 = [r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
        assert cols2.count("updated_at") == 1
    finally:
        conn.close()

    jobs = _bind(settings)
    jid = jobs.submit("r50-updated-at", lambda: {"ok": 1})
    j = _wait(jobs, jid)
    assert j.get("status") == "done", j
    conn = _db(settings)
    try:
        row = conn.execute("SELECT created_at, updated_at, status FROM jobs WHERE job_id=?",
                           (jid,)).fetchone()
    finally:
        conn.close()
    assert row is not None, "终态没有落库"
    assert row["updated_at"], "_persist 没有写 updated_at（mark_interrupted 精确判据失效）"
    assert row["updated_at"] >= row["created_at"]
    # 行读回也带 updated_at（_row_to_job）
    from zjnote.api import jobs as _j
    from_db = _j._from_db(jid) or {}
    assert from_db.get("updated_at") == row["updated_at"]


def test_mark_interrupted_uses_updated_at_precisely(settings):
    """精确判据：`updated_at` 新鲜的旧任务**不许**被误标；真正没更新的才标。"""
    from zjnote.api import jobs
    _bind(settings)
    before_ts = _ts(-10)
    old = _ts(-600)
    fresh = _ts(0)
    _insert_job(settings, "r50-mi-old", "running", old, old, old)          # 该标
    _insert_job(settings, "r50-mi-alive", "running", old, old, fresh)      # 已跑 10min 但仍有更新→别动
    _insert_job(settings, "r50-mi-fresh-created", "running", fresh, fresh, fresh)  # 启动后→别动
    _insert_job(settings, "r50-mi-done", "done", old, old, old)            # 终态→别动

    t0 = time.time()
    n = jobs.mark_interrupted(before_ts=before_ts, stale_s=120)
    dt = time.time() - t0
    assert n == 1, f"精确判据标记了 {n} 条（应只标 1 条旧且未更新的）"
    assert dt < 0.3, f"有 updated_at 列时不该再跑 0.35 s 写探测：{dt:.2f}s"

    def _st(jid):
        conn = _db(settings)
        try:
            r = conn.execute("SELECT status FROM jobs WHERE job_id=?", (jid,)).fetchone()
            return r[0] if r else None
        finally:
            conn.close()

    assert _st("r50-mi-old") == "interrupted", "真正没跑完的旧任务没被标 interrupted"
    assert _st("r50-mi-alive") == "running", (
        "updated_at 新鲜的旧任务被误标 interrupted（MC11-H6 残余①仍在）")
    assert _st("r50-mi-fresh-created") == "running", "启动后新提交的任务被误标"
    assert _st("r50-mi-done") == "done", "终态任务被改写"

    # 无参旧调用（qa W7 判据）语义逐字不变：无条件标记当前 queued/running
    n2 = jobs.mark_interrupted()
    assert n2 >= 1, f"无参 mark_interrupted 不再标记（qa W7 判据被改了）：n={n2}"
    assert _st("r50-mi-alive") == "interrupted"


def test_mark_interrupted_legacy_db_without_updated_at(settings, monkeypatch):
    """未迁移的老库（没有 updated_at 列）自动退回 B1-04 的旧近似，不报 `no such column`。"""
    from zjnote.api import jobs
    _bind(settings)
    old = _ts(-600)
    _insert_job(settings, "r50-mi-legacy", "running", old, old, None)
    conn = _db(settings)
    try:
        assert "updated_at" in jobs._jobs_columns(conn)       # 本库已迁移
    finally:
        conn.close()
    # 模拟"列不存在的老库"：判据退回 COALESCE(started_at, created_at) + 写探测
    monkeypatch.setattr(jobs, "_jobs_columns", lambda conn: {"job_id", "status"})
    calls = {"n": 0}
    real_probe = jobs._db_written_by_others
    main_ident = threading.current_thread().ident

    def _probe(*a, **k):                                     # noqa: ANN002, ANN003
        # 只统计**本线程**的探测：别的测试留下的启动期 housekeeping 后台线程也可能调用
        # `mark_interrupted`（create_app 的延迟清理），不能让它的调用污染计数。
        # R52：本用例验的是"老库没有 updated_at 列时退回 B1-04 近似判据"，
        # 不是"外部实例正在写库要跳过"。全量套件里前面用例残留的 housekeeping 线程
        # 可能在这 0.35s 窗口里写当前库 → `data_version` 变化 → 探测为 True → 用例假红
        # （单文件运行时稳定通过）。故本线程探测固定返回 False，仍断言"探测确实被调用"。
        if threading.current_thread().ident == main_ident:
            calls["n"] += 1
            return False
        return real_probe(*a, **k)

    monkeypatch.setattr(jobs, "_db_written_by_others", _probe)
    jobs.mark_interrupted(before_ts=_ts(-10), stale_s=120)
    conn = _db(settings)
    try:
        st = conn.execute("SELECT status FROM jobs WHERE job_id='r50-mi-legacy'").fetchone()[0]
    finally:
        conn.close()
    assert calls["n"] >= 1, "老库路径没有跑 B1-04 的写探测（近似判据丢了）"
    assert st == "interrupted"


# ---------------------------------------------------------------------------
# F. Future 异常显式记录（不留幽灵 running）
# ---------------------------------------------------------------------------

def test_future_exception_is_recorded_not_silent(settings, capsys):
    """任务线程异常**逃逸** `_run` 的 try/except（BaseException）时，Future 回调必须记录并改终态。"""
    from zjnote.api import jobs
    _bind(settings)

    def _boom():
        raise KeyboardInterrupt("r50 模拟线程异常逃逸")

    jid = jobs.submit("r50-future-boom", _boom)
    t0 = time.time()
    while time.time() - t0 < 5.0 and not jobs._FUTURE_ERRORS:
        time.sleep(0.02)
    assert jobs._FUTURE_ERRORS, "Future 异常被静默吞掉（旧实现直接丢弃 future）"
    rec = [r for r in jobs._FUTURE_ERRORS if r.get("job_id") == jid]
    assert rec, jobs._FUTURE_ERRORS
    assert rec[0]["type"] == "KeyboardInterrupt"
    j = _wait(jobs, jid)
    assert j.get("status") == "error", f"线程异常逃逸后任务仍是 {j.get('status')}（幽灵 running）"
    assert "异常逃逸" in str(j.get("error") or "")
    out = capsys.readouterr().out
    assert "线程异常逃逸" in out, f"异常逃逸没有显式日志：\n{out[-500:]}"
