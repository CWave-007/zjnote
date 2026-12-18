"""r50 / B1-02：`jobs` 落库非阻塞的回归测试。

背景（第四十九轮 §2.1）：旧 `_persist` 在 `_LOCK` 内 `store.connect(timeout=30)` + INSERT，
只要别处（导入建索引）持着 SQLite 写锁，`jobs.submit/progress` 就把**请求线程**挡住
（实测导入中 `POST /api/v1/import` = 9.90 s；真库撞满 30 s → `database is locked` 2 次）。

v1.47.0：调用侧只入队（微秒级），后台 flusher 用 1.5 s 短超时写库、失败退避重试，
内存态是权威；终态（done/error/…）先落库、后公开到内存（最多等 2 s）。

本文件钉四件事：
  ① DB 被外部写锁持 5 s 时，`submit/progress/note` 每个调用 <50 ms；
  ② 锁释放后"稍后落库"，且**不丢任务**（库里有行、状态/计数正确）；
  ③ 锁期间内存态进度不丢（`jobs.get` 立刻能读到 3/7）；
  ④ 落库失败只告警一次（不刷屏），且不影响任务本身跑完。
"""
from __future__ import annotations

import sqlite3
import threading
import time


def _bind(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    return jobs


def _row(settings, jid: str):
    conn = sqlite3.connect(str(settings.db_path), timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT status, progress_done, progress_total, progress_unit"
                         " FROM jobs WHERE job_id=?", (jid,)).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def _hold_write_lock(settings, seconds: float):
    """外部连接拿 SQLite 写锁，`seconds` 后由旁路线程释放。返回 (released_event, blocker)。"""
    conn = sqlite3.connect(str(settings.db_path), timeout=1.0, check_same_thread=False)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('r50-b1-02-hold','1')")
    released = threading.Event()

    def _release() -> None:
        time.sleep(seconds)
        try:
            conn.rollback()
            conn.close()
        finally:
            released.set()

    threading.Thread(target=_release, name="r50-release-lock", daemon=True).start()
    return released, conn


def test_jobs_ops_nonblocking_under_write_lock(settings):
    """外部写锁 5 s：submit/progress/note 都必须 <50 ms 返回，锁释放后落库且不丢任务。"""
    jobs = _bind(settings)
    released, blocker = _hold_write_lock(settings, 5.0)
    try:
        t0 = time.time()
        jid = jobs.submit("r50-nonblock", lambda: time.sleep(0.4) or "ok")
        submit_s = time.time() - t0

        t0 = time.time()
        jobs.progress(3, 7, "批量翻译 3/7 页", jid=jid, unit="页")
        progress_s = time.time() - t0

        t0 = time.time()
        jobs.note(jid=jid, msg="阶段 2")
        note_s = time.time() - t0

        # ③ 内存态立刻可读（写库失败不丢内存态进度）
        mem = jobs.get(jid) or {}
        assert mem.get("progress_done") == 3 and mem.get("progress_total") == 7
        assert mem.get("progress_unit") == "页"

        assert submit_s < 0.05, f"DB 持锁时 jobs.submit 阻塞了 {submit_s * 1000:.0f}ms"
        assert progress_s < 0.05, f"DB 持锁时 jobs.progress 阻塞了 {progress_s * 1000:.0f}ms"
        assert note_s < 0.05, f"DB 持锁时 jobs.note 阻塞了 {note_s * 1000:.0f}ms"
    finally:
        released.wait(timeout=15)
        try:
            blocker.close()
        except Exception:                                          # noqa: BLE001
            pass

    # ② 稍后落库 + 无丢任务
    assert jobs.flush(timeout=10.0) is True, "锁释放后待落库队列没有清空"
    row = None
    for _ in range(100):
        row = _row(settings, jid)
        if row and row["status"] == "done":
            break
        time.sleep(0.05)
    assert row is not None, "任务只在内存、库里查不到（丢任务）"
    assert row["status"] == "done", f"终态没有落库：{row}"
    assert row["progress_done"] == 3 and row["progress_total"] == 7
    assert row["progress_unit"] == "页"


def test_persist_failure_warns_once_and_job_still_runs(settings, capsys):
    """jobs 表写不进去时：只告警一次、不刷屏，任务本身照跑（内存态为准）。"""
    jobs = _bind(settings)
    jobs._PERSIST_WARNED = False          # 本模块是进程级单例：先复位"只喊一次"的闸
    # 先确保表存在（迁移已在 settings fixture 里跑过）
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.execute("ALTER TABLE jobs RENAME TO jobs_r50_broken")
        conn.commit()
    finally:
        conn.close()
    try:
        for _ in range(3):
            jid = jobs.submit("r50-broken", lambda: "ok")
            assert jobs.flush(timeout=3.0) in (True, False)
            for _ in range(60):
                if (jobs.get(jid) or {}).get("status") == "done":
                    break
                time.sleep(0.05)
            assert (jobs.get(jid) or {}).get("status") == "done", "落库失败把任务本身也弄挂了"
        out = capsys.readouterr().out
        assert "进度落库失败" in out
        assert out.count("进度落库失败") == 1, f"落库失败告警刷屏了：{out.count('进度落库失败')} 次"
    finally:
        conn = sqlite3.connect(str(settings.db_path))
        try:
            conn.execute("ALTER TABLE jobs_r50_broken RENAME TO jobs")
            conn.commit()
        finally:
            conn.close()


def test_stale_pending_is_not_lost_on_rebind_same_db(settings):
    """同库重绑（服务内多次 create_app）不许把待落库条目丢掉。"""
    jobs = _bind(settings)
    released, blocker = _hold_write_lock(settings, 2.0)
    try:
        jid = jobs.submit("r50-rebind", lambda: "ok")
        jobs.bind(settings)                      # 同库重绑
    finally:
        released.wait(timeout=10)
        try:
            blocker.close()
        except Exception:                                          # noqa: BLE001
            pass
    assert jobs.flush(timeout=10.0) is True
    row = _row(settings, jid)
    assert row is not None, "同库重绑把待落库任务丢了"
