"""r50 / B1-04：**启动期写库后台化 + 最小健康路由**的回归测试。

背景（第四十九轮 §2.1 / MC11）：`create_app()` 过去把三条**写**同步排在 uvicorn import
阶段 —— `store.migrate`（新迁移/补列时才写）、`jobs.mark_interrupted`（UPDATE 全部
queued/running）、`jobs.prune`（DELETE）。只要别处压着 SQLite 写锁（导入建索引 = 长写
事务 / 另一进程 BEGIN IMMEDIATE），启动就等满 30 s busy timeout：合成实验实测
`create_app` **30.35 s**、端到端就绪 **34.69 s**（空闲 0.07 s / 6.39 s）。

v1.48.0 落地后本文件钉四件事：
  ① 合成"外部写锁 40 s"+ 有待跑迁移：`create_app` ≤5 s 返回，health 报
     `migrations: pending` 且**启动不被迁移成败决定**；
  ② 锁释放后后台重试把迁移真落地：health 回 `migrations: ok`、表/迁移记录真实存在，
     且失败/成功都有**显式日志**（旧实现 `except: pass` 静默吞掉）；
  ③ `mark_interrupted` 只动"启动前就存在、且超过阈值未更新"的行（MC11-H6）：
     老任务→interrupted、新鲜旧行/启动后新任务→不动；**无参旧调用（qa W7 判据）不变**；
  ④ 空闲启动 ≤3 s；health 是最小健康路由：只增字段、不解析 providers（不做慢 I/O）。

真实库零接触：全部用 `settings` fixture 的临时库；锁是外部 sqlite3 连接在临时库上
`BEGIN IMMEDIATE`（与 MC11 注入方式一致）。
"""
from __future__ import annotations

import sqlite3
import threading
import time


# ---------------------------------------------------------------------------
# 工具：外部写锁 / 造待跑迁移 / 造 job 行
# ---------------------------------------------------------------------------

def _hold_write_lock(settings, *, max_hold_s: float = 40.0) -> dict:
    """外部连接拿 SQLite 写锁（= 导入长事务 / 另一进程 BEGIN IMMEDIATE）。

    `max_hold_s` 是**最长**持有时间（验收口径"写锁 40 s"）；测试可以在断言完成后
    调 `holder["release"]()` 提前释放，免得干等。返回的 dict 带 `released` 事件。
    """
    conn = sqlite3.connect(str(settings.db_path), timeout=5.0, check_same_thread=False)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('r50-b1-04-lock','1')")
    released = threading.Event()
    holder: dict = {"conn": conn, "released": released}

    def _release() -> None:
        if released.is_set():
            return
        try:
            conn.rollback()
        except Exception:                                          # noqa: BLE001
            pass
        finally:
            try:
                conn.close()
            except Exception:                                  # noqa: BLE001
                pass
            released.set()

    timer = threading.Timer(max_hold_s, _release)
    timer.daemon = True
    timer.start()
    holder["release"] = lambda: (timer.cancel(), _release())
    return holder


def _force_pending_migration(tmp_path, monkeypatch) -> str:
    """造一条"还没应用"的迁移（9999），让启动期 migrate 真的需要写库。

    为什么这么造：真实库升级后全部迁移都已应用，`migrate` 只剩只读检查 —— 那样测不出
    "写锁下迁移阻塞"的路径。把 `store.MIGRATIONS_DIR` 换到只含 9999 的临时目录，
    `schema_migrations` 里没有 9999 ⇒ 必然 `executescript` 写库（被外部锁挡住）。
    """
    from zjnote.core import store

    mig = tmp_path / "migrations"
    mig.mkdir(exist_ok=True)
    name = "9999_r50_startup_probe.sql"
    (mig / name).write_text(
        "CREATE TABLE IF NOT EXISTS r50_startup_probe(k TEXT PRIMARY KEY, v TEXT);\n",
        encoding="utf-8")
    monkeypatch.setattr(store, "MIGRATIONS_DIR", mig)
    return name


def _insert_job(settings, jid: str, status: str, created_at: str, started_at: str | None,
                *, timeout: float = 5.0) -> None:
    conn = sqlite3.connect(str(settings.db_path), timeout=timeout)
    try:
        conn.execute("INSERT OR REPLACE INTO jobs(job_id,name,status,created_at,started_at)"
                     " VALUES(?,?,?,?,?)", (jid, jid, status, created_at, started_at))
        conn.commit()
    finally:
        conn.close()


def _job_status(settings, jid: str) -> str:
    conn = sqlite3.connect(str(settings.db_path), timeout=5.0)
    try:
        row = conn.execute("SELECT status FROM jobs WHERE job_id=?", (jid,)).fetchone()
        return str(row[0]) if row else ""
    finally:
        conn.close()


def _wait_migrations(apx, want: str, timeout_s: float = 25.0) -> dict:
    """轮询 health 直到 `migrations == want`，返回最后一次 health JSON。"""
    from fastapi.testclient import TestClient

    j: dict = {}
    deadline = time.time() + timeout_s
    with TestClient(apx) as cli:
        while time.time() < deadline:
            j = cli.get("/api/v1/health").json()
            if j.get("migrations") == want:
                return j
            time.sleep(0.1)
    return j


# ---------------------------------------------------------------------------
# ① / ②：写锁 40 s 下启动 ≤5 s + health pending → 重试后 ok
# ---------------------------------------------------------------------------

def test_boot_ready_under_40s_write_lock_then_migration_retry_ok(
        settings, tmp_path, monkeypatch, capsys):
    """合成"DB 写锁 40 s"且有待跑迁移：启动 ≤5 s、health=pending、解锁后重试 ok。"""
    from zjnote.api.app import create_app

    mig_name = _force_pending_migration(tmp_path, monkeypatch)
    monkeypatch.setenv("ZJNOTE_BOOT_MIGRATE_BUSY_S", "2.5")   # 验收口径 ≤3 s
    monkeypatch.setenv("ZJNOTE_BOOT_JOBS_DELAY_S", "0.2")     # 测试提速（默认 1.5 s）

    holder = _hold_write_lock(settings, max_hold_s=40.0)
    try:
        # ---- ① 启动就绪：锁被占着也必须 ≤5 s 返回（迁移短超时 + 后台重试）
        t0 = time.time()
        apx = create_app(settings)
        booted_s = time.time() - t0
        assert booted_s <= 5.0, (
            f"库被写锁占着时 create_app 用了 {booted_s:.2f}s（要求 ≤5 s；修复前 30.35 s）")

        # health 立刻可答：先到最先可用的状态（迁移 pending），首调也要快
        j = _wait_migrations(apx, "pending", timeout_s=15.0)
        assert j.get("ok") is True and j.get("version"), j
        assert j.get("migrations") == "pending", f"写锁未放时就该报 pending：{j}"
        # 旧字段只增不改（前端/门禁按老字段读）
        for k in ("llm_key", "ok", "version", "build", "library", "data_dir", "stats", "budget"):
            assert k in j, f"health 丢了旧字段 {k}"
        assert "providers" not in j, "最小 health 不该带 providers 全量探测结果"

        # 锁还在时，重试跑过一轮也必须仍是 pending（不能假装 ok，也不该立刻 failed）
        time.sleep(1.4)
        assert _wait_migrations(apx, "pending", timeout_s=10.0)["migrations"] == "pending"
    finally:
        holder["release"]()
        holder["released"].wait(timeout=10)

    # ---- ② 锁释放 → 后台重试把迁移真正落地（最终必成功）
    j = _wait_migrations(apx, "ok", timeout_s=30.0)
    assert j.get("migrations") == "ok", f"锁释放后迁移没重试成功：{j}"
    assert int(j.get("migrations_attempts") or 0) >= 2, "没看到后台重试的尝试计数"

    conn = sqlite3.connect(str(settings.db_path), timeout=10)
    try:
        have_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='r50_startup_probe'"
        ).fetchone()
        ver = conn.execute("SELECT 1 FROM schema_migrations WHERE name=?", (mig_name,)).fetchone()
    finally:
        conn.close()
    assert have_tbl, "重试报 ok 但那张迁移表不存在（假成功）"
    assert ver, "重试报 ok 但 schema_migrations 里没有 9999（迁移没真落地）"

    # 失败与成功都必须有显式日志（旧实现 `except: pass` 让这事完全不可见）
    out = capsys.readouterr().out
    assert "迁移未完成" in out, f"启动时写锁挡迁移没有任何显式日志：{out[-800:]}"
    assert "迁移完成" in out, f"重试成功后没有成功日志：{out[-800:]}"


# ---------------------------------------------------------------------------
# ③：MC11-H6 —— mark_interrupted 只动"启动前存在且超阈值未更新"的行
# ---------------------------------------------------------------------------

def test_mark_interrupted_only_touches_old_pre_boot_rows(settings, monkeypatch, capsys):
    """启动期 mark_interrupted：老任务→interrupted；新鲜旧行 / 启动后新任务→不动。"""
    from zjnote.api import jobs
    from zjnote.api.app import create_app

    monkeypatch.setenv("ZJNOTE_BOOT_JOBS_DELAY_S", "0.3")
    monkeypatch.setenv("ZJNOTE_INTERRUPT_STALE_S", "120")

    now = time.time()
    old_ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 600))   # 10 分钟前
    now_ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
    _insert_job(settings, "r50-old", "running", old_ts, old_ts)      # 崩溃遗留：该被标
    _insert_job(settings, "r50-fresh", "running", now_ts, now_ts)    # 另一个实例刚起的：别动

    create_app(settings)                                             # 记下启动时刻

    # 启动**之后**才提交的任务（例如启动侧车修复任务）：哪怕它是 running 也不许被误标
    _insert_job(settings, "r50-after-boot", "running",
                time.strftime("%Y-%m-%dT%H:%M:%S"), time.strftime("%Y-%m-%dT%H:%M:%S"))
    time.sleep(1.6)                                                   # 等后台 housekeeping

    assert _job_status(settings, "r50-old") == "interrupted", "崩溃遗留的老任务没被标 interrupted"
    assert _job_status(settings, "r50-fresh") == "running", (
        "启动前刚起、未超过阈值未更新的任务被误标 interrupted（MC11-H6 仍在）")
    assert _job_status(settings, "r50-after-boot") == "running", (
        "启动之后才提交的任务被误标 interrupted（旧实现无条件 UPDATE 的真伤）")

    # 旧调用方式（qa W7 门禁判据）逐字保留：无参调用立刻标记当前 queued/running
    n = jobs.mark_interrupted()
    assert n >= 1, f"无参 mark_interrupted 不再标记（qa W7 判据被改了）：n={n}"
    assert _job_status(settings, "r50-fresh") == "interrupted"


# ---------------------------------------------------------------------------
# ④：空闲启动预算 + 最小 health
# ---------------------------------------------------------------------------

def test_idle_boot_budget_and_minimal_health(settings, monkeypatch):
    """空闲启动 ≤3 s（不退化）；health 只增字段、不触发 providers 解析/慢 I/O。"""
    from zjnote.llm import providers
    from zjnote.api.app import create_app

    monkeypatch.setenv("ZJNOTE_BOOT_JOBS_DELAY_S", "0.2")
    probe_calls: list[int] = []

    def _no_probe(*a, **k):                                       # noqa: ANN002, ANN003
        probe_calls.append(1)
        raise AssertionError("health/启动路径不许做 providers 全量探测（慢 I/O）")

    monkeypatch.setattr(providers, "list_profiles", _no_probe)

    t0 = time.time()
    apx = create_app(settings)
    booted_s = time.time() - t0
    assert booted_s <= 3.0, f"空闲 create_app 用了 {booted_s:.2f}s（要求 ≤3 s，不退化）"

    j = _wait_migrations(apx, "ok", timeout_s=10.0)
    assert j.get("migrations") == "ok", j
    assert int(j.get("migrations_attempts") or 0) == 1, "空闲启动第一次迁移就该成功"
    assert probe_calls == [], "health 路径调用了 providers.list_profiles"

    from fastapi.testclient import TestClient
    with TestClient(apx) as cli:
        t0 = time.time()
        h = cli.get("/api/v1/health").json()
        first_ms = (time.time() - t0) * 1000
    assert first_ms <= 3000, f"health 首调 {first_ms:.0f}ms（要求 ≤3 s：启动首屏路由）"
    assert h.get("migrations") == "ok"
    assert "providers" not in h
