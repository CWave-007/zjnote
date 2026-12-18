"""后台任务：长任务（推荐/综述/提问）不该阻塞 HTTP 请求，也不该因为切页/重启而丢。

v1.9.0 起**落 sqlite**（`jobs` 表）：内存注册表仍是热路径，但每次状态变化都写库，
进程重启后 `get()/list_jobs()` 仍能读到已完成结果；旧库没有该表时自动降级为纯内存。
为什么不用 Celery/Redis：本地单用户场景，一个进程内线程池足够，客户端打包也少一层依赖。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="zjnote-job")
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()
MAX_KEEP = 50
_STORE: dict[str, Any] = {"settings": None}
# v1.28.0（R27-⑤）：任务线程的"当前 jid"上下文。作用：任务函数内部可以直接
# `jobs.note(msg="正在…")` 上报阶段，不必改所有任务的签名（旧调用 `note(jid, msg)` 仍然有效）。
_TLS = threading.local()
_PERSIST_WARNED = False          # v1.30.0（P4）：落库失败只喊一次
# v1.47.0（第四十九轮 B1-02）：`_persist` **不再在调用线程里写库**。
# 旧实现 `_persist` 在 `_LOCK` 内 `store.connect(timeout=30)` + INSERT：只要别处（导入
# 建索引）在持写锁，`jobs.submit/progress` 就把**请求线程**挡住，实测导入中
# `POST /api/v1/import` 等 9.9 s、DB 锁满 30 s 时直接 `database is locked`（真库 2 次）。
# 现在：调用侧只做"入队"（微秒级），后台 flusher 线程用短超时写库、失败退避重试；
# 内存态永远是权威（`jobs 表写失败不丢内存态进度`）。
# 终态（done/error/cancelled/timeout）仍然**先落库、后公开到内存**（最多等
# `PERSIST_FINAL_WAIT_S`）：否则"内存已 done、库里还是 running"（W7 竞态）与
# W73/W74 门禁的"内存/瘦身视图/数据库三处一致"断言会偶发失败。
PERSIST_TIMEOUT_S = 1.5      # flusher 单次写库的 busy timeout（旧：30 s，请求线程直接吃满）
PERSIST_MIN_INTERVAL_S = 0.2  # 同一个任务的落库节流（验收要求 ≥200 ms）
PERSIST_FINAL_WAIT_S = 2.0   # 终态"等落库"上限；超时则留后台重试，不阻塞更久
PENDING_MAX = 512            # 待落库任务数上限（有界队列；超出丢最旧的并告警一次）
_PEND: dict[str, tuple[int, dict, bool]] = {}   # jid -> (seq, snapshot, force)
_SEQ: dict[str, int] = {}                        # jid -> 最后一次入队的序号
_FLUSHED: dict[str, int] = {}                    # jid -> 已落库的序号
_LAST_WRITE: dict[str, float] = {}               # jid -> 上次落库时刻（节流用）
_PEND_LOCK = threading.Condition()               # 只保护上面 4 个 map；**绝不在持它时取 _LOCK**
_FLUSHER: dict[str, Any] = {"thread": None, "warned_drop": False, "warned_err": False}

# v1.48.0（第四十九轮 R50-B1-10 / MC01-H2 / MC11-H6）：**终态保留**。
# 旧实现任务被 `_trim()` 淘汰后 `_JOBS` 里就没了，迟到访问（前端轮询慢一拍、
# `GET /api/v1/jobs/{id}`、门禁 `_wait` 之后再读、`future.result`）落到库里；
# 库里若还没写完/已被 prune 删掉 → 直接"任务不存在"或永远 running（W7 反复红的口径）。
# 现在终态任务在内存里**留 N 分钟**（有界 LRU），迟到访问拿到的是**终态快照**，
# 而不是 KeyError / 幽灵 running。
TERMINAL_KEEP_S = 300.0        # 终态在内存保留多久（5 min）
TERMINAL_KEEP_MAX = 64         # 终态 LRU 上限（有界，防内存无界增长）
BIND_FALLBACK_TTL_S = 900.0    # 无 jid 时"最近绑定任务"回退的最大时效
READ_TIMEOUT_S = 1.5           # 读连接短超时（列表/迟到访问不许被长写事务卡住）
HEARTBEAT_S = 60.0             # 运行中任务的 updated_at 心跳（精确判"还没死"）
_TERMINAL = ("done", "error", "interrupted", "cancelled", "timeout")
_PAUSED = "paused"


class JobPaused(Exception):
    """任务在安全边界主动让出线程（协作式暂停）。"""

    def __init__(self, message: str = "任务已暂停"):
        super().__init__(message)
        self.message = message


class JobCancelled(Exception):
    """任务在安全边界收到撤销请求。"""

    def __init__(self, message: str = "任务已撤销"):
        super().__init__(message)
        self.message = message


# v1.49.x：进程内任务配方（暂停/继续/重试用）。不跨进程持久化：
# 重启后没有配方 -> resume 返回明确 409，由用户重新发起（不伪造恢复）。
_RECIPES: dict[str, dict] = {}
# v1.50.0：跨进程恢复白名单 factory（retry_spec.kind → builder(spec)）。
# builder 必须返回 {"run": callable, "fn": ..., "args":..., "kwargs":..., "name":...,
#                    "deadline":..., "job_key":..., "retry_spec":...}
#
# **安全边界**：`retry_spec` 来自 sqlite（等价于不可信输入）。builder 只能读白名单字段、
# 自己重建参数，**不接受**任意 callable / 任意路径 / 任意模块名；本模块再做一层
# 尺寸/类型归一（`_norm_recipe`），factory 抛 `FactoryError` 的文案会直接给用户看。
_FACTORIES: dict[str, Callable[[dict], dict]] = {}
_MAX_RETRY_SPEC_BYTES = 262144      # retry_spec 上限 256 KB（防库里被塞进大 payload / base64）
# v1.50.0：resume 的"重建→认领→提交"串行化。**必须独立于 `_LOCK`**：factory 重建可能
# 碰 DB/文件系统（慢），而 `_LOCK` 是所有任务状态的热锁，绝不能在它里面做重活。
# 但"认领"这一段仍要在锁内二次确认 paused —— 并发/双击 resume 只能有一个执行闭包。
_RESUME_LOCK = threading.Lock()
_NO_RECIPE_MSG = "该任务无持久化配方，请从原页面重新发起"


class FactoryError(Exception):
    """factory 无法从 retry_spec 重建任务（参数不可信 / 输入文件已缺失）。

    与普通异常的区别：文案是**给用户看的可操作提示**，不会被吞成"任务上下文不可用"。
    """


def register_factory(kind: str, builder: Callable[[dict], dict]) -> None:
    if kind and callable(builder):
        _FACTORIES[str(kind)] = builder


def _spec_size_ok(spec: dict) -> str:
    """retry_spec 尺寸/可序列化校验（空串 = 通过）。"""
    try:
        raw = json.dumps(spec, ensure_ascii=False)
    except Exception as e:                                       # noqa: BLE001
        return f"持久化配方不可序列化：{type(e).__name__}: {e}"
    if len(raw.encode("utf-8")) > _MAX_RETRY_SPEC_BYTES:
        return f"持久化配方过大（>{_MAX_RETRY_SPEC_BYTES // 1024} KB），拒绝重建"
    return ""


def _norm_recipe(rec: Any, kind: str, spec: dict) -> dict:
    """把 builder 返回值归一成任务配方（类型/上限兜底）。不可用则抛 `FactoryError`。"""
    if not isinstance(rec, dict):
        raise FactoryError("factory 返回的配方不是对象")
    run = rec.get("run")
    if not callable(run):
        raise FactoryError("factory 配方缺少可执行入口")
    fn = rec.get("fn") if callable(rec.get("fn")) else run
    args = rec.get("args") or ()
    if isinstance(args, list):
        args = tuple(args)
    if not isinstance(args, tuple):
        args = ()
    kwargs = rec.get("kwargs") if isinstance(rec.get("kwargs"), dict) else {}
    name = str(rec.get("name") or f"factory:{kind}")[:80]
    deadline = rec.get("deadline")
    try:
        deadline = float(deadline) if deadline else None
    except (TypeError, ValueError):
        deadline = None
    if deadline is not None and not (0 < deadline <= 86400):
        deadline = None
    job_key = str(rec.get("job_key") or "")[:120]
    rspec = rec.get("retry_spec")
    rspec = dict(rspec) if isinstance(rspec, dict) else dict(spec)
    rspec.setdefault("kind", kind)
    if _spec_size_ok(rspec):
        rspec = {"kind": kind}          # 兜底：不可落库的配方降级成"种类可识别"，绝不写脏 JSON
    return {"fn": fn, "args": args, "kwargs": kwargs, "run": run, "name": name,
            "deadline": deadline, "job_key": job_key, "retry_spec": rspec}


def _factory_recipe_ex(spec: Any) -> tuple[dict | None, str, str]:
    """返回 `(recipe, 错误文案, code)`。

    code 语义（调用方据此给出明确 HTTP 状态）：
      · `""`            → 重建成功；
      · `"no_recipe"`   → 没有该 kind 的 factory（**legacy 任务**，只能重新发起）；
      · `"factory_error"` → factory 明确拒绝（参数不可信 / 缺输入文件），文案可操作。
    """
    if not isinstance(spec, dict) or not spec:
        return None, "", "no_recipe"
    kind = str(spec.get("kind") or "").strip()
    if not kind:
        return None, "", "no_recipe"
    builder = _FACTORIES.get(kind)
    if not builder:
        return None, "", "no_recipe"
    clean = dict(spec)
    why = _spec_size_ok(clean)
    if why:
        return None, why, "factory_error"
    try:
        return _norm_recipe(builder(clean), kind, clean), "", ""
    except FactoryError as e:
        return None, str(e) or "该任务的参数不可信，无法重建", "factory_error"
    except Exception as e:                                       # noqa: BLE001
        # factory 自己的 bug 不许静默：文案带上类型，便于用户/日志定位
        return None, f"重建任务失败：{type(e).__name__}: {str(e)[:200]}", "factory_error"


def _factory_recipe(spec: dict) -> dict | None:
    """（兼容旧调用）只取配方，不区分失败原因。"""
    return _factory_recipe_ex(spec)[0]


def _no_recipe_error(err: str = "", code: str = "no_recipe") -> dict:
    """无配方/配方不可信时的统一响应（`code` 供 API 映射 409，文案必须可操作）。"""
    if code == "factory_error" and err:
        return {"ok": False, "code": "factory_error",
                "error": f"{err}（如需继续，请从原页面重新发起）"}
    return {"ok": False, "code": "no_recipe", "error": _NO_RECIPE_MSG}
_RETIRED: dict[str, dict] = {}          # jid -> 终态快照（_LOCK 保护）
_RETIRED_AT: dict[str, float] = {}      # jid -> 退休时刻（TTL 用）
_LAST_BOUND: dict[str, Any] = {"jid": "", "at": 0.0}   # 最近一次任务绑定（非任务线程回退）
_NOJID: dict[str, Any] = {"fallback": 0, "dropped": 0, "warned": False}
_FUTURE_ERRORS: list[dict] = []          # 任务线程异常逃逸（显式记录，不静默）
_DEDUP_LOCK = threading.Lock()           # 幂等指纹表（submit_dedup 用；锁序 _DEDUP_LOCK → _LOCK）
_RETRY_LOCK = threading.Lock()           # v1.50.0：双击 retry 的串行化（同一 operation 只建一个活动 attempt）
_DEDUP: dict[str, dict] = {}             # key -> {"jid","at","ttl_s"}（有界）


# F-19：本模块的**模块级缓存**就地登记（谁写缓存谁声明），
# `core.meminfo` 按固定顺序把它们拼成报告用的 REGISTRY（输出与旧版逐字一致）。
CACHES: list[tuple[str, str, str]] = [
    ("zjnote.api.jobs", "_JOBS", "后台任务内存表"),
]


def bind(settings) -> None:
    """由 API 启动时调用：绑定库，任务状态才会落盘。

    v1.47.0（B1-02）：换了库（测试/多实例）时把上一个库的待落库条目丢掉——它们写给新库
    只会污染新库。同库重绑（服务内多次 create_app）保留待写条目。
    """
    old = _STORE["settings"]
    _STORE["settings"] = settings
    if old is not None:
        old_db = str(getattr(old, "db_path", "") or "")
        new_db = str(getattr(settings, "db_path", "") or "")
        if old_db and new_db and old_db != new_db:
            with _PEND_LOCK:
                dropped = len(_PEND)
                _PEND.clear()
                _SEQ.clear()
                _FLUSHED.clear()
                _LAST_WRITE.clear()
                _PEND_LOCK.notify_all()
            if dropped:
                print(f"[jobs] 换库：丢弃 {dropped} 条属于旧库的待落库任务状态"
                      f"（{old_db} → {new_db}）", flush=True)
    _ensure_flusher()
    # v1.49.x：把任务上下文实现注入 core 桥，产品模块无需 import api 层。
    try:
        from zjnote.core import job_context as _jc
        _jc.configure(checkpoint=checkpoint, progress=progress,
                      resume_context=resume_context, save_checkpoint=save_checkpoint)
    except Exception:                                            # noqa: BLE001
        pass


def _conn():
    st = _STORE["settings"]
    if st is None:
        return None
    try:
        from zjnote.core import store as _store
        return _store.connect(st)
    except Exception:
        return None


def _conn_write():
    """写连接（短 busy timeout）。v1.47.0（B1-02）：请求线程里的"写"不再吃 30 s 等待。"""
    st = _STORE["settings"]
    if st is None:
        return None
    try:
        from zjnote.core import store as _store
        return _store.connect(st, timeout=PERSIST_TIMEOUT_S)
    except Exception:
        return None


def _conn_read():
    """**只读**连接（短超时）。v1.48.0（R50-B1-10）：任务列表/迟到访问的 DB 读不许被
    长写事务卡住（旧 `list_jobs` 实测被拖 29.56 s，任务条一起僵住）。

    用 `mode=ro`：读路径完全不参与写锁排队，拿不到就快速失败、调用方退化为"只读内存态"。
    """
    st = _STORE["settings"]
    if st is None:
        return None
    try:
        from zjnote.core import store as _store
        return _store.connect(st, readonly=True, timeout=READ_TIMEOUT_S)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 任务生命周期：终态保留（迟到访问） / jid 上下文回退（progress 不静默丢）
# ---------------------------------------------------------------------------

def _bind_thread(jid: str) -> None:
    """把 jid 绑到**当前线程**（任务线程 / 提交线程），并记下"最近绑定任务"。

    v1.48.0（R50-B1-10）：`progress()`/`note()` 在**非任务线程**（任务里 spawn 的翻译
    worker、回调线程）调用时没有 `_TLS.jid`，旧实现直接 `return` —— 进度被静默丢弃
    （MC01-H2）。现在：先认线程上下文，其次回退到最近绑定任务（且该任务仍在跑），
    **无论如何告警一次**。
    """
    now = time.time()
    _TLS.jid = str(jid)
    _TLS.bound_at = now
    _LAST_BOUND["jid"] = str(jid)
    _LAST_BOUND["at"] = now


def _warn_nojid(where: str, jid: str) -> None:
    """无 jid 上下文：计数 + 告警**一次**（不刷屏，但绝不静默）。

    计数每次都加（可观测），进程内只打印一次（避免长任务刷屏）。
    """
    if jid:
        _NOJID["fallback"] += 1
    else:
        _NOJID["dropped"] += 1
    if _NOJID["warned"]:
        return
    _NOJID["warned"] = True
    if jid:
        print(f"[jobs] {where}() 调用方没有任务上下文（非任务线程），"
              f"已回退绑定到最近任务 {jid}（仅告警一次）", flush=True)
    else:
        print(f"[jobs] {where}() 调用缺任务上下文且没有可回退的在跑任务 → "
              f"这条进度被丢弃（旧实现静默丢；此处显式告警一次）", flush=True)


def _resolve_jid(jid: str, *, where: str) -> str:
    """解析"这条进度属于哪个任务"。绝不静默返回空串而不告警。"""
    jid = str(jid or "")
    if jid:
        return jid
    cur = str(getattr(_TLS, "jid", "") or "")
    if cur:
        return cur
    cand = str(_LAST_BOUND.get("jid") or "")
    age = time.time() - float(_LAST_BOUND.get("at") or 0.0)
    if cand and age <= BIND_FALLBACK_TTL_S:
        with _LOCK:
            j = _JOBS.get(cand)
            active = bool(j) and j.get("status") in ("queued", "running")
        if active:
            _warn_nojid(where, cand)
            return cand
    _warn_nojid(where, "")
    return ""


def _retire_locked(j: dict) -> None:
    """把一个终态快照放进有界 LRU（**调用方必须持 `_LOCK`**），并清过期/超量条目。"""
    jid = str((j or {}).get("job_id") or "")
    if not jid or (j or {}).get("status") not in _TERMINAL:
        return
    now = time.time()
    _RETIRED.pop(jid, None)                  # 重新插入 → 刷新 LRU 顺序
    _RETIRED[jid] = dict(j)
    _RETIRED_AT[jid] = now
    for k, t in list(_RETIRED_AT.items()):
        if now - t > TERMINAL_KEEP_S:
            _RETIRED.pop(k, None)
            _RETIRED_AT.pop(k, None)
    while len(_RETIRED) > TERMINAL_KEEP_MAX:
        oldest = next(iter(_RETIRED))
        _RETIRED.pop(oldest, None)
        _RETIRED_AT.pop(oldest, None)


def _retired_get(jid: str) -> dict | None:
    """取终态保留快照（过期即清）；没有则 None。"""
    with _LOCK:
        t = _RETIRED_AT.get(jid)
        if t is None:
            return None
        if time.time() - t > TERMINAL_KEEP_S:
            _RETIRED.pop(jid, None)
            _RETIRED_AT.pop(jid, None)
            return None
        j = _RETIRED.get(jid)
        return dict(j) if j else None


_EVICT_NOISE: dict[str, Any] = {"warned": False}


def _job_state(jid: str) -> dict | None:
    """取任务当前状态：内存 → 终态保留 LRU → 库（迟到访问的统一入口）。"""
    with _LOCK:
        j = _JOBS.get(jid)
        if j is not None:
            return dict(j)
    ret = _retired_get(jid)
    if ret is not None:
        return ret
    return _from_db(jid)


def _finalize(jid: str, upd: dict, *, name: str = "") -> None:
    """把任务推到终态并落库 —— **容忍任务在运行期间被淘汰/外部清掉**（绝不再 KeyError）。

    v1.48.0（R50-B1-10 / MC01-H2）：旧实现终态写内存是 `_JOBS[jid].update(...)`；只要任务
    在运行期间被 `_trim()` 淘汰、被 prune 删掉、被门禁 `_JOBS.pop`（qa W7 就直接 pop 它
    模拟的"卡住任务"），收尾时就抛 `KeyError: jid`，Future 把它静默吞掉 → 库里永远 running。
    语义（顺序保持 B1-02 的"先落库、后公开内存"，W7/W73/W74 三处一致断言依赖它）：
      · 内存还有 → 先 `_persist(final)` 再改内存；
      · 内存没有但已有**终态**（interrupted/cancelled/…）→ **保留那个终态**，不复活、不覆盖；
      · 完全找不到 → 用最小上下文重建一条终态快照（宁可多一条终态，也不留幽灵 running）。
    """
    with _LOCK:
        j = _JOBS.get(jid)
        snap = dict(j) if j is not None else None
    if snap is not None:
        snap.update(upd)
        _persist(snap, final=True)
        with _LOCK:
            jj = _JOBS.get(jid)
            if jj is not None:
                jj.update(upd)
        return
    prev = _retired_get(jid) or _from_db(jid)
    if prev is not None and prev.get("status") in _TERMINAL:
        if not _EVICT_NOISE["warned"]:
            _EVICT_NOISE["warned"] = True
            print(f"[jobs] 任务 {jid} 收尾时已不在内存（被淘汰/外部清理），"
                  f"保留库里的终态 {prev.get('status')}，不覆盖为 {upd.get('status')}"
                  f"（仅告警一次）", flush=True)
        return
    base = dict(prev) if prev else {
        "job_id": jid, "name": name or "后台任务",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "started_at": None, "progress": [], "progress_done": 0, "progress_total": 0,
        "progress_msg": "", "progress_unit": "篇", "job_key": "", "cancel_requested": 0,
        "result": None, "error": None,
    }
    base.update(upd)
    _persist(base, final=True)
    with _LOCK:
        _retire_locked(base)


# ---------------------------------------------------------------------------
# 终态判据（v1.50.0）：**首提与跨进程恢复共用同一套**，不许出现"第二套判据"
# ---------------------------------------------------------------------------

def _upd_paused() -> dict:
    return {"status": _PAUSED, "pause_requested": 0, "paused_at": _now(),
            "finished_at": _now(), "error": None,
            "result": {"paused": True, "message": "已暂停；点「继续」从检查点恢复"}}


def _upd_cancelled(reason: str = "已撤销（保留已完成部分）") -> dict:
    return {"status": "cancelled", "finished_at": _now(), "error": reason}


def _upd_exception(e: BaseException) -> dict:
    return {"status": "error", "error": f"{type(e).__name__}: {e}",
            "traceback": traceback.format_exc()[-2000:], "finished_at": _now()}


def _outcome(jid: str, res: Any) -> dict:
    """把任务函数返回值归类成终态更新（done / error / cancelled）。

    v1.50.0：从 `submit()._run` 里抽出来，`resume()` 的 factory 重建路径复用它 ——
    旧实现只有首提路径会写终态，resume 直接 submit `recipe["run"]` 后任务永远停在
    running（终态丢失）。同一判据只此一处。
    """
    with _LOCK:
        cur = _JOBS.get(jid) or {}
        cancelled = bool(cur.get("cancel_requested")) or (
            isinstance(res, dict) and bool(res.get("cancelled")))
    err = ""
    if isinstance(res, dict) and (res.get("ok") is False or res.get("error")):
        err = str(res.get("error") or res.get("reason") or "任务返回失败")
    return {"status": ("cancelled" if cancelled else ("error" if err else "done")),
            "result": _safe(res), "error": err or None, "finished_at": _now()}


def _finalizing_runner(jid: str, recipe: dict) -> Callable[[], Any] | None:
    """把配方包成**带终态收尾**的零参执行闭包（resume 专用）。

    v1.50.0（V50-104/106）：`resume()` 直接把这个闭包交给线程池；首提路径的 `_run`
    自带收尾，factory 配方没有 —— 不包一层就会"恢复后永远 running"。收尾口径与
    `_run` 完全一致（`_outcome` / `_upd_*`），并绑定线程上下文（进度/撤销可用）。

    直接调 `fn(*args, **kwargs)`（而不是 `recipe["run"]`）：进程内配方的 `run` 是首提
    的 `_run`，它带**代次守卫**（resume 之后会被判成 stale），不能拿来当恢复入口；
    factory 配方在 `_norm_recipe()` 里已把 `fn` 兜底成 run，调用方式等价。
    """
    fn = recipe.get("fn") if callable(recipe.get("fn")) else recipe.get("run")
    if not callable(fn):
        return None
    args = tuple(recipe.get("args") or ())
    kwargs = dict(recipe.get("kwargs") or {})
    name = str(recipe.get("name") or "后台任务")

    def _wrapped() -> Any:
        _TLS.jid = jid
        _bind_thread(jid)
        try:
            res = fn(*args, **kwargs)
        except JobPaused:
            _finalize(jid, _upd_paused(), name=name)
            return None
        except JobCancelled:
            _finalize(jid, _upd_cancelled(), name=name)
            return None
        except Exception as e:                                   # noqa: BLE001
            _finalize(jid, _upd_exception(e), name=name)
            return None
        finally:
            _TLS.jid = ""
            try:
                from zjnote.core import meminfo as _mi
                _mi.hygiene()
            except Exception:                                    # noqa: BLE001
                pass
        _finalize(jid, _outcome(jid, res), name=name)
        return res

    return _wrapped


# ---------------------------------------------------------------------------
# 非阻塞落库（v1.47.0 B1-02）：入队 → 后台 flusher 短超时写库 → 失败退避重试
# ---------------------------------------------------------------------------

def _ensure_flusher() -> None:
    """惰性起后台 flusher（daemon，一进程一条）。"""
    if _FLUSHER["thread"] is not None:
        return
    with _PEND_LOCK:
        if _FLUSHER["thread"] is not None:
            return
        th = threading.Thread(target=_flusher_loop, name="zj-jobs-persist", daemon=True)
        _FLUSHER["thread"] = th
        th.start()
        try:                                   # 正常退出前把待落库刷完（尽力而为）
            import atexit
            atexit.register(_flush_at_exit)
        except Exception:                      # noqa: BLE001
            pass


def _enqueue(j: dict, *, force: bool = False) -> int:
    """把一条任务快照放进待落库队列（微秒级，绝不做 I/O）。返回该快照的序号。"""
    jid = str(j.get("job_id") or "")
    if not jid:
        return 0
    _ensure_flusher()
    with _PEND_LOCK:
        seq = _SEQ.get(jid, 0) + 1
        _SEQ[jid] = seq
        _PEND[jid] = (seq, j, bool(force))
        if len(_PEND) > PENDING_MAX:
            # 有界：丢最旧的（同一个 jid 只留最新快照，所以这里丢的是"别的任务"）
            for old_jid in list(_PEND)[: len(_PEND) - PENDING_MAX]:
                if old_jid != jid:
                    _PEND.pop(old_jid, None)
            if not _FLUSHER["warned_drop"]:
                _FLUSHER["warned_drop"] = True
                print(f"[jobs] 待落库队列超过 {PENDING_MAX} 条，开始丢弃最旧的任务状态"
                      f"（内存态仍完整，重启后这些任务可能查不到）", flush=True)
        _PEND_LOCK.notify_all()
    return seq


def _warn_persist_error(e: BaseException) -> None:
    """落库失败**只喊一次**（v1.30.0 P4 的口径保留：结构性错误不许静默）。"""
    global _PERSIST_WARNED
    if not _PERSIST_WARNED:
        _PERSIST_WARNED = True
        print(f"[jobs] 进度落库失败（任务仍会跑，但重启后看不到）：{type(e).__name__}: {e}",
              flush=True)


def _write_row(j: dict, *, timeout: float = PERSIST_TIMEOUT_S) -> None:
    """真正写一行任务状态（只在 flusher 线程 / 终态同步路径里调用）。

    v1.48.0（R50-B1-10）：多写一列 `updated_at` —— "这条状态最后一次变更是几点"。
    它是 `mark_interrupted` 的**精确判据**（旧实现只能拿 started_at/created_at +
    0.35 s 写探测近似，另一实例的任务跑久了会被误标；见 MC11-H6）。
    """
    from zjnote.core import store as _store
    st = _STORE["settings"]
    if st is None:
        return
    conn = _store.connect(st, timeout=timeout)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO jobs(job_id,name,status,progress,result_json,error,"
            "created_at,started_at,finished_at,progress_done,progress_total,progress_msg,"
            "job_key,cancel_requested,progress_unit,updated_at,"
            "pause_requested,paused_at,retry_spec_json,ack_failed,last_progress_at,checkpoint_json,"
            "retry_of,operation_key,attempt_key)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (j["job_id"], j["name"], j["status"],
             json.dumps(j.get("progress") or [], ensure_ascii=False),
             json.dumps(j["result"], ensure_ascii=False) if j.get("result") is not None else None,
             j.get("error"), j["created_at"], j.get("started_at"), j.get("finished_at"),
             j.get("progress_done"), j.get("progress_total"), j.get("progress_msg"),
             j.get("job_key") or None, int(j.get("cancel_requested") or 0),
             j.get("progress_unit") or "篇",
             j.get("updated_at") or time.strftime("%Y-%m-%dT%H:%M:%S"),
             int(j.get("pause_requested") or 0), j.get("paused_at"),
             json.dumps(j.get("retry_spec") or {}, ensure_ascii=False) if j.get("retry_spec") else None,
             int(j.get("ack_failed") or 0), j.get("last_progress_at"),
             json.dumps(j.get("checkpoint") or {}, ensure_ascii=False) if j.get("checkpoint") else None,
             j.get("retry_of"), j.get("operation_key"), j.get("attempt_key")))
        conn.commit()
    finally:
        conn.close()


def _is_lock_error(e: BaseException) -> bool:
    """写锁等待超时（可退避重试） vs 结构性错误（重试也没用）。"""
    msg = str(e).lower()
    return isinstance(e, sqlite3.OperationalError) and ("locked" in msg or "busy" in msg)


_HEARTBEAT: dict[str, Any] = {"at": 0.0}


def _heartbeat_tick() -> None:
    """运行中任务每 `HEARTBEAT_S` 刷一次 `updated_at`（证明"这个任务还有人管"）。

    v1.48.0（R50-B1-10）：`mark_interrupted` 的精确判据是
    `updated_at < now - stale_s`。若某个任务连续 >stale_s 没有任何状态变化
    （综述编译实测 200 s 不上报进度），另一个实例启动时仍会把它误标成 interrupted
    —— B1-04 残余①。心跳让 updated_at 始终新鲜：存活性不再靠 started_at + 0.35 s
    写探测"猜"，而是库里有确切时间戳。只入队（微秒级），由本线程随后的循环写库。
    """
    now = time.time()
    if now - float(_HEARTBEAT.get("at") or 0.0) < HEARTBEAT_S:
        return
    _HEARTBEAT["at"] = now
    with _LOCK:
        snaps = [dict(j) for j in _JOBS.values() if j.get("status") in ("queued", "running")]
    for snap in snaps:
        snap["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _enqueue(snap, force=False)


def _flusher_loop() -> None:
    """后台落库循环：每个任务最多每 `PERSIST_MIN_INTERVAL_S` 写一次；锁冲突退避重试。

    写库时**不持 `_PEND_LOCK`**，也不碰 `_LOCK`（锁序：`_LOCK` → `_PEND_LOCK`，永不反向）。
    空闲时顺带做运行中任务的心跳（见 `_heartbeat_tick`）。
    """
    backoff = 0.0
    while True:
        try:
            ready: list[tuple[str, int, dict]] = []
            with _PEND_LOCK:
                if not _PEND:
                    _PEND_LOCK.wait(timeout=1.0)
                else:
                    now = time.time()
                    for jid, (seq, snap, force) in list(_PEND.items()):
                        if force or (now - _LAST_WRITE.get(jid, 0.0)) >= PERSIST_MIN_INTERVAL_S:
                            ready.append((jid, seq, snap))
                    if not ready:
                        _PEND_LOCK.wait(timeout=PERSIST_MIN_INTERVAL_S)
            if not ready:
                _heartbeat_tick()
                continue
            locked = False
            for jid, seq, snap in ready:
                try:
                    _write_row(snap)
                except Exception as e:                             # noqa: BLE001
                    if _is_lock_error(e):
                        locked = True
                        break
                    # 结构性错误（缺表/缺列）：喊一次然后丢掉这条，别死循环重试
                    _warn_persist_error(e)
                    with _PEND_LOCK:
                        _PEND.pop(jid, None)
                        _FLUSHED[jid] = max(_FLUSHED.get(jid, -1), seq)
                        _PEND_LOCK.notify_all()
                    continue
                with _PEND_LOCK:
                    _FLUSHED[jid] = max(_FLUSHED.get(jid, -1), seq)
                    _LAST_WRITE[jid] = time.time()
                    cur = _PEND.get(jid)
                    if cur is not None and cur[0] == seq:
                        _PEND.pop(jid, None)
                    _PEND_LOCK.notify_all()
            if locked:
                backoff = min(2.0, backoff * 2 if backoff else 0.2)
                with _PEND_LOCK:
                    _PEND_LOCK.wait(timeout=backoff)
            else:
                backoff = 0.0
        except Exception as e:                                     # noqa: BLE001
            # flusher 自己绝不把异常抛给业务线程
            _warn_persist_error(e)
            time.sleep(0.5)


def _persist(j: dict, *, final: bool = False) -> None:
    """任务状态落库（v1.47.0：**非阻塞**）。`final=True` 用于终态。

    非终态：只入队，调用线程（可能是 HTTP 请求线程）微秒级返回；
    终态：入队后**最多等 `PERSIST_FINAL_WAIT_S` 让它真落库**（仍不持 `_LOCK`）——
    这样"内存里看到 done"时库里也已是 done（W7 竞态 / W73+W74 门禁三处一致）。

    v1.48.0（R50-B1-10）：入队前给快照盖上 `updated_at`（状态变更时刻）。它随快照走，
    所以 flusher 即使晚几秒写库，库里记的仍是"状态实际变化的时刻"，`mark_interrupted`
    的 `updated_at < now-stale_s` 判据才精确。
    """
    if _STORE["settings"] is None:
        return
    snap = dict(j)
    snap["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    seq = _enqueue(snap, force=final)
    if not final or not seq:
        return
    jid = str(j.get("job_id") or "")
    deadline = time.time() + PERSIST_FINAL_WAIT_S
    with _PEND_LOCK:
        while _FLUSHED.get(jid, -1) < seq:
            left = deadline - time.time()
            if left <= 0:
                # 锁被占太久：留着后台重试（内存态仍是权威），不阻塞更久
                break
            _PEND_LOCK.wait(timeout=min(left, 0.05))


def flush(timeout: float = 5.0) -> bool:
    """把所有待落库快照立刻写完并等待（测试收尾 / 进程退出 / 需要读库对账时用）。

    返回 True = 队列已清空且成功落库；False = 超时（仍有待写/DB 锁未释放）。
    """
    if _STORE["settings"] is None:
        return True
    _ensure_flusher()
    with _PEND_LOCK:
        for jid, (seq, snap, _force) in list(_PEND.items()):
            _PEND[jid] = (seq, snap, True)
        _PEND_LOCK.notify_all()
    deadline = time.time() + max(0.0, timeout)
    with _PEND_LOCK:
        while _PEND:
            left = deadline - time.time()
            if left <= 0:
                return False
            _PEND_LOCK.wait(timeout=min(left, 0.05))
    return True


def _flush_at_exit() -> None:
    try:
        flush(timeout=1.0)
    except Exception:                                     # noqa: BLE001
        pass


def _forget(jid: str, *, drop_pending: bool = False) -> None:
    """任务被内存表淘汰/清理时同步清掉它的落库簿记（防 map 无界增长）。

    `drop_pending=False`（默认）：**不丢**还没落库的快照（它是一次真实的状态变更，
    丢了会在库里留下"永远 running"的幽灵行）；只清序号/节流簿记。
    `drop_pending=True`：调用方已明确要删这条任务（prune 删库行），待写条目一并丢掉。
    """
    _RECIPES.pop(jid, None)
    with _PEND_LOCK:
        if drop_pending:
            _PEND.pop(jid, None)
        _SEQ.pop(jid, None)
        _FLUSHED.pop(jid, None)
        _LAST_WRITE.pop(jid, None)



def _row_to_job(d: dict) -> dict:
    return {"job_id": d["job_id"], "name": d["name"], "status": d["status"],
            "progress": json.loads(d.get("progress") or "[]"),
            "progress_done": d.get("progress_done"), "progress_total": d.get("progress_total"),
            "progress_msg": d.get("progress_msg") or "",
            "progress_unit": d.get("progress_unit") or "篇",
            "job_key": d.get("job_key") or "",
            "cancel_requested": int(d.get("cancel_requested") or 0),
            "result": json.loads(d["result_json"]) if d.get("result_json") else None,
            "error": d.get("error"), "created_at": d.get("created_at"),
            "started_at": d.get("started_at"), "finished_at": d.get("finished_at"),
            # v1.48.0（R50-B1-10）：最后一次状态变更时刻（mark_interrupted 精确判据）
            "updated_at": d.get("updated_at"),
            "pause_requested": int(d.get("pause_requested") or 0),
            "paused_at": d.get("paused_at"),
            "retry_spec": json.loads(d.get("retry_spec_json") or "{}") if d.get("retry_spec_json") else {},
            "ack_failed": int(d.get("ack_failed") or 0),
            "last_progress_at": d.get("last_progress_at"),
            "checkpoint": json.loads(d.get("checkpoint_json") or "{}") if d.get("checkpoint_json") else {},
            "retry_of": d.get("retry_of"), "operation_key": d.get("operation_key"),
            "attempt_key": d.get("attempt_key"),
            "from_db": True}


# ---------------------------------------------------------------- 显示名（v1.37.0·T）
# 用户 2026-11-16：*"列表中的任务尽量用自然语言表述，当前列表中很多表述更像是代码层"*。
# 库里真实出现过的名字：`compile:tax__computer_science`、`outline:col--v40`、
# `batch_translate_probe`、`recommend`、`w42-sleep`、`gate-w7`… 全是开发者视角。
# 这一层只做**显示**映射：数据库里的 `name` 保持不动（门禁/脚本/幂等键都依赖它）。
_TASK_PHRASES = {
    "batch_translate": "批量翻译",
    "batch_translate_probe": "批量翻译（自检）",
    "recommend": "每日文献推荐",
    "ask": "问答",
    "advice": "投稿与期刊建议",
    "notes_gen": "生成精读笔记",
    "import": "导入文献",
    "survey_compile": "综述成文",
    "outline": "生成写作大纲",
    "propose": "更新综述增量提案",
    "apply": "采纳增量提案",
}
_TASK_PREFIX = {
    "outline": "生成写作大纲",
    "compile": "按大纲成文",
    "propose": "更新综述增量提案",
    "apply": "采纳增量提案",
    "recommend": "每日文献推荐",
}


def human_name(name: str, slug_titles: dict[str, str] | None = None) -> str:
    """把内部任务名翻成给用户看的中文短语（v1.37.0·T1）。

    规则（按顺序）：
      1. 已经是中文的名字（`批量精读·TL;DR`、`导入 3 篇`）原样返回，只把 `N 篇` 加上括号；
      2. `kind:arg` 形式 → 取 `_TASK_PREFIX[kind]`，arg 若是切片 slug 且有中文标题，
         拼成「生成写作大纲 · 计算机科学」；
      3. 精确表命中 → `_TASK_PHRASES`；
      4. 兜底：去掉开发痕迹（`probe`/`gate-`/`w数字-`/下划线/冒号），前面加「后台任务 · 」，
         保证**永远不会**把 `compile:tax__cs` 这种原样透给用户。
    """
    raw = str(name or "").strip()
    if not raw:
        return "后台任务"
    titles = slug_titles or {}
    if ":" in raw:
        kind, _, arg = raw.partition(":")
        head = _TASK_PREFIX.get(kind.strip())
        if head:
            arg = arg.strip()
            tail = titles.get(arg) or titles.get(arg.replace("tax__", "")) or ""
            if not tail and arg.startswith("tax__"):
                tail = arg[5:].replace("_", " ")
            return f"{head} · {tail}" if tail else head
    if raw in _TASK_PHRASES:
        return _TASK_PHRASES[raw]
    # `导入 3 篇` / `批量精读·TL;DR` / `批量精读·完整`：已经是中文
    if re.search(r"[\u4e00-\u9fff]", raw):
        m = re.match(r"^导入\s*(\d+)\s*篇$", raw)
        if m:
            return f"导入文献（{m.group(1)} 篇）"
        return raw
    cleaned = re.sub(r"(?i)(_probe|probe|gate-|^w\d+-|^t-|_)", " ", raw).strip()
    cleaned = cleaned.replace(":", " ").strip()
    return f"后台任务 · {cleaned}" if cleaned else "后台任务"


# ---------------------------------------------------------------------------
# 幂等提交（v1.48.0 / R50-B1-10）：同 question+settings 指纹在 TTL 内复用同一任务
# ---------------------------------------------------------------------------

def dedupe_key(*parts: Any) -> str:
    """把"同一个请求"的要素做成**稳定指纹**（question + 设置 + 页面上下文…）。

    v1.48.0（R50-B1-10 / MC03-H3）：ask 端点旧实现完全不去重 —— 用户双击/双标签页
    /前端重试时同一问题并发提交两次，就建 2 个 thread、4 条 message，模型调用翻倍。
    指纹必须"同请求同值、不同请求不同值"：调用方把 question、limit、domains、
    thread_id、source 等**有序**传入即可（内部按 JSON 规范化）。
    """
    try:
        raw = json.dumps(list(parts), ensure_ascii=False, sort_keys=True, default=str)
    except Exception:                                          # noqa: BLE001
        raw = repr(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _dedup_still_valid(rec: dict, ttl_s: float) -> bool:
    """指纹表里的记录是否仍然"活着/刚完成"（调用方持 `_DEDUP_LOCK`，可再取 `_LOCK`）。"""
    jid = str((rec or {}).get("jid") or "")
    age = time.time() - float((rec or {}).get("at") or 0.0)
    if not jid or age > ttl_s:
        return False
    with _LOCK:
        if jid in _JOBS:
            return True            # 进行中，或刚结束还在终态保留 LRU 里
    return bool(_from_db(jid))     # 进程重启/被淘汰后仍从库里认


def submit_dedup(name: str, fn: Callable[..., Any], *args, dedup_key: str = "",
                 dedup_ttl_s: float = 60.0, deadline: float | None = None,
                 job_key: str = "", **kwargs) -> tuple[str, bool]:
    """幂等提交：返回 `(job_id, deduped)`。

    同一 `dedup_key` 在 `dedup_ttl_s`（默认 60 s）内已有**进行中 / 刚完成**的任务时，
    **不再新建**，直接复用它的 job_id 并返回 `deduped=True`；否则正常 `submit` 并登记指纹。
    整个"查→建→登记"在 `_DEDUP_LOCK` 下是原子的 —— 并发进来的第二个请求只会排队后
    命中第一个刚登记的任务（MC03-H3 的 2 thread/4 msg 就是缺少这一步）。
    """
    key = str(dedup_key or "")
    if not key:
        return submit(name, fn, *args, deadline=deadline, job_key=job_key, **kwargs), False
    with _DEDUP_LOCK:
        # 有界：顺手清过期/超量（极端情况下 task 指纹很多，不能无界增长）
        if len(_DEDUP) > 256:
            now = time.time()
            for k in [k for k, v in _DEDUP.items()
                      if now - float((v or {}).get("at") or 0.0) > 600.0]:
                _DEDUP.pop(k, None)
            while len(_DEDUP) > 256:
                _DEDUP.pop(next(iter(_DEDUP)), None)
        rec = _DEDUP.get(key)
        if rec is not None and _dedup_still_valid(rec, float(dedup_ttl_s)):
            return str(rec.get("jid") or ""), True
        jid = submit(name, fn, *args, deadline=deadline, job_key=job_key, **kwargs)
        _DEDUP[key] = {"jid": jid, "at": time.time()}
        return jid, False


def _on_future_done(fut, jid: str) -> None:
    """`ThreadPoolExecutor` 的 Future 异常必须显式记录（旧实现直接丢弃 future）。

    v1.48.0（R50-B1-10）：`_run` 内部虽然 try/except 兜了任务异常，但**兜底之外的**
    代码（清理、内存卫生、终态落库本身）一旦抛异常，线程池只会把它存进 Future，
    谁都不读 → 任务永远停在 running、库里也是 running（MC01-H2 的"静默 KeyError /
    幽灵 running"）。这里在回调里显式记录 + 兜底改终态。
    """
    try:
        exc = fut.exception()
    except BaseException as e:                                   # noqa: BLE001
        exc = e
    if exc is None:
        return
    try:
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-2000:]
    except Exception:                                            # noqa: BLE001
        tb = ""
    rec = {"job_id": jid, "type": type(exc).__name__, "error": str(exc), "traceback": tb,
           "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _FUTURE_ERRORS.append(rec)
    if len(_FUTURE_ERRORS) > 20:
        del _FUTURE_ERRORS[:-20]
    print(f"[jobs] 任务 {jid} 的线程异常逃逸（Future 已记录，兜底改 error）："
          f"{rec['type']}: {rec['error']}", flush=True)
    prev = _job_state(jid)
    if prev is not None and prev.get("status") in _TERMINAL:
        return                       # 已经正常收尾（或已被进程级清理标终态）→ 不覆盖
    _finalize(jid, {"status": "error",
                    "error": f"任务线程异常逃逸：{rec['type']}: {rec['error']}",
                    "traceback": tb,
                    "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")})


def submit(name: str, fn: Callable[..., Any], *args, deadline: float | None = None,
           job_key: str = "", retry_spec: dict | None = None,
           retry_of: str = "", operation_key: str = "", attempt_key: str = "",
           initial_checkpoint: dict | None = None, **kwargs) -> str:
    """提交后台任务。`deadline`（秒）到点仍未结束 → 状态置 `timeout`，任务条立刻消失。

    为什么要任务级截止（v1.17.0，R16-④）：单个 LLM 调用有 180s 超时，但 ask 流水线有
    改写/重排/生成/逐条核验**多次调用**；供应商挂住时用户只能看到"任务条一直挂着"（实测 >10 分钟仍在 running）。
    """
    jid = uuid.uuid4().hex[:12]
    # v1.50.0：执行代次。resume 会 +1 —— 排队中被暂停、随后又被 resume 的任务，
    # 它**原来那个排队闭包**轮到时必须认账退出（否则同一 job 会跑两个执行闭包）。
    _epoch = 1
    with _LOCK:
        _JOBS[jid] = {"job_id": jid, "name": name, "status": "queued",
                      "run_epoch": _epoch,
                      "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                      "started_at": None, "finished_at": None, "result": None,
                      "error": None, "progress": [],
                      # v1.30.0（P4）：结构化进度（X/XX 篇）——任务条直接读这两个数
                      "progress_done": 0, "progress_total": 0, "progress_msg": "",
                      "progress_unit": "篇",
                      # v1.31.0（第 30 轮）：导入幂等键 + 撤销标记
                      "job_key": str(job_key or ""), "cancel_requested": 0,
                      # v1.49.x：任务控制面
                      "pause_requested": 0, "paused_at": None,
                      "retry_spec": dict(retry_spec or {}), "ack_failed": 0,
                      "last_progress_at": None,
                      "checkpoint": dict(initial_checkpoint or {}),
                      "retry_of": retry_of, "operation_key": operation_key,
                      "attempt_key": attempt_key}
        snap = dict(_JOBS[jid])
        _trim()
        # v1.48.0（R50-B1-10）：提交线程也绑定这个 jid —— 有些任务在**请求线程**
        # 里继续上报（如导入前端回调、`jobs.progress` 由调用方轮询上报），旧实现只绑
        # 任务线程，导致这些调用被静默丢弃（MC01-H2）。
        _bind_thread(jid)
        # v1.47.0（B1-02）：锁内只"入队"（微秒级）。旧实现锁内直接 connect+INSERT，
        # 导入建索引持写锁时把请求线程挡住 9.9 s（真库撞满 30 s → database is locked）。
        _persist(snap)

    def _run():
        # v1.50.0（V50-104）：**代次守卫** —— 本闭包提交后被 resume 取代时（`run_epoch`
        # 已经变了），轮到时直接退出，绝不与恢复出来的执行闭包同时跑。
        with _LOCK:
            _ep_cur = _JOBS.get(jid)
            _stale = bool(_ep_cur) and int(_ep_cur.get("run_epoch") or 0) != _epoch
        if _stale:
            return
        # v1.31.0：**排队期间被撤销的任务，轮到时直接跳过**（绝不执行 fn）。
        with _LOCK:
            cur = _JOBS.get(jid)
            queued_cancelled = bool(cur) and cur.get("status") == "cancelled"
        if queued_cancelled:
            _finalize(jid, {"finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, name=name)
            return
        with _LOCK:
            cur = _JOBS.get(jid)
            if cur is None:
                snap = None
            elif cur.get("status") == _PAUSED or cur.get("pause_requested"):
                # 排队期间被暂停：不要开跑（否则会覆盖 paused 状态）
                cur.update(status=_PAUSED, pause_requested=0,
                           paused_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                           finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
                _persist(dict(cur))
                return
            else:
                cur.update(status="running", started_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
                snap = dict(cur)
        if snap is None:
            # v1.48.0（R50-B1-10）：任务在排队期间被外部清掉（门禁/进程级清理）。
            # 旧实现这里 `_JOBS[jid].update(...)` 直接 KeyError → "幽灵 running"。
            # 若库里已是终态（interrupted/cancelled）就安静跳过，否则**重建**再跑
            # （不能把已提交的任务凭空丢掉）。
            prev = _job_state(jid)
            if prev is not None and prev.get("status") in _TERMINAL:
                return
            snap = {"job_id": jid, "name": name, "status": "running",
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "finished_at": None, "result": None, "error": None, "progress": [],
                    "progress_done": 0, "progress_total": 0, "progress_msg": "",
                    "progress_unit": "篇", "job_key": str(job_key or ""),
                    "cancel_requested": 0}
            with _LOCK:
                _JOBS[jid] = dict(snap)
        _persist(snap)
        try:
            # v1.28.0（R27-⑤）：把 jid 放进任务线程上下文，任务函数内部可直接
            # `jobs.note(msg="正在…")` 上报阶段。旧实现只有 ask 会上报进度；
            # 综述/大纲全程 0 条进度 → 用户只看到"1 个后台任务"挂 3 分钟，
            # 分不清是在跑还是卡死（实测 outline 202 s 无任何反馈）。
            _TLS.jid = jid
            _bind_thread(jid)
            res = fn(*args, **kwargs)
            # v1.47.0（B1-02）：终态**先落库（最多等 2 s，且不在 _LOCK 内）再公开到内存**。
            # 旧实现"锁内 update 内存 + 锁内同步落库"，两个问题：请求/任务条会被 DB 写锁卡住；
            # 而异步落库又会打破 W7"内存 done 必伴库 done"的竞态口径（W73/W74 门禁按它断言）。
            # v1.48.0（R50-B1-10）：走 `_finalize` —— 任务若在运行期间被淘汰/清掉，
            # 这里**不抛 KeyError**（旧实现就是它让 Future 静默吞异常、库里永远 running）。
            # v1.50.0：判据抽到 `_outcome()`，与 resume 的 factory 重建路径共用同一处实现。
            _finalize(jid, _outcome(jid, res), name=name)
        except JobPaused:
            _finalize(jid, _upd_paused(), name=name)
        except JobCancelled:
            _finalize(jid, _upd_cancelled(), name=name)
        except Exception as e:
            _finalize(jid, _upd_exception(e), name=name)
        finally:
            # 线程是复用的（ThreadPoolExecutor）→ 必须清掉，否则下一个任务会串味。
            _TLS.jid = ""
            # v1.39.0（第三十九轮 P1）：**任务边界做一次内存卫生**。
            # 依据见 `core/meminfo.py:hygiene()` 的实测链：冷算一页版面会留下约 20 MB
            # 本地内存（MuPDF 内容流缓存 + glibc arena），Python 堆只有 ~1 MB；
            # 不做卫生时 24 页就涨到 577 MB。这里在"批量翻译 / 导入 / 整库预热"这类
            # 长任务的收尾点统一回收一次，代价是几十毫秒，换来 RSS 不随任务数累积。
            try:
                from zjnote.core import meminfo as _mi
                _mi.hygiene()
            except Exception:
                pass

    _RECIPES[jid] = {"fn": fn, "args": args, "kwargs": kwargs, "run": _run,
                     "name": name, "deadline": deadline, "job_key": job_key,
                     "retry_spec": dict(retry_spec or {})}
    fut = _EXECUTOR.submit(_run)
    # v1.48.0（R50-B1-10）：Future 不再丢掉 —— 线程异常逃逸要有显式记录与终态兜底。
    fut.add_done_callback(lambda f: _on_future_done(f, jid))
    if deadline and deadline > 0:
        _start_watchdog(jid, float(deadline))
    return jid


def _start_watchdog(jid: str, seconds: float) -> None:
    """到点把仍在跑的任务标成 `timeout`（只改状态与落库，不强杀线程）。"""
    def _watch() -> None:
        time.sleep(max(1.0, seconds))
        with _LOCK:
            j = _JOBS.get(jid)
            if not j or j.get("status") not in ("queued", "running"):
                return
            _upd = {"status": "timeout",
                    "error": f"超过任务时限 {int(seconds)}s 未完成（供应商可能挂住）",
                    "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "timed_out": True}
        # v1.47.0（B1-02）：终态先落库（≤2 s，不持 _LOCK）再公开内存，同 W7 口径。
        # v1.48.0（R50-B1-10）：走 `_finalize`，任务若已被淘汰也不 KeyError。
        _finalize(jid, _upd)
    threading.Thread(target=_watch, name=f"zj-watch-{jid[:6]}", daemon=True).start()


def note(jid: str = "", msg: str = "") -> None:
    """任务内汇报阶段进度（前端可显示"正在…"）。

    v1.28.0（R27-⑤）：`jid` 可省略——省略时取当前任务线程的上下文（见 `_TLS`）。
    这样综述/大纲这类长任务不必为了上报进度去改函数签名。
    v1.48.0（R50-B1-10）：非任务线程（任务里 spawn 的 worker）省略 jid 时回退到
    **最近绑定任务**；连回退都没有则**显式告警一次**（旧实现静默 `return`，MC01-H2）。
    """
    jid = _resolve_jid(jid, where="note")
    if not jid:
        return
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        j.setdefault("progress", []).append({"ts": time.strftime("%H:%M:%S"), "msg": str(msg)[:200]})
        j["last_progress_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        snap = dict(j)
    _persist(snap)


def progress(done: int, total: int, msg: str = "", jid: str = "",
             unit: str = "") -> None:
    """结构化进度：`done/total` + 一行文案（v1.30.0 / P4）。

    与 `note()` 的区别：`note()` 只追加一行阶段日志（列表可能很长），
    这里写的是**任务条要显示的计数**（"批量翻译中 12/63 篇"），同时也会往日志里追一行。
    `jid` 省略时取当前任务线程上下文（同 `note()`）。

    v1.35.0（第 34 轮·P1）：新增 `unit`。**单位必须由发起方给**（批量翻译 = `页`，
    其余 = `篇`）；前端只照读，不许自己拼 —— 旧实现前端硬编码"篇"，于是 39 页的重翻
    被显示成"15/39 篇"（用户 2026-11-15 报的正是这条）。

    v1.48.0（R50-B1-10）：无 jid 上下文时回退到最近绑定任务 / 显式告警一次（同 `note`）。
    """
    jid = _resolve_jid(jid, where="progress")
    if not jid:
        return
    try:
        done_i, total_i = int(done), int(total)
    except Exception:
        return
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        j["progress_done"] = max(0, done_i)
        j["progress_total"] = max(0, total_i)
        if unit:
            j["progress_unit"] = str(unit)[:8]
        if msg:
            j["progress_msg"] = str(msg)[:200]
            j.setdefault("progress", []).append({"ts": time.strftime("%H:%M:%S"),
                                                 "msg": str(msg)[:200]})
        j["last_progress_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        snap = dict(j)
    _persist(snap)


def checkpoint(msg: str = "", done: int | None = None, total: int | None = None,
               *, jid: str = "") -> None:
    """安全边界协作式检查点（v1.49.x）。

    任务在每一步/每一篇/每一页边界调用：
      · 撤销请求 -> 抛 `JobCancelled`（任务自己收尾，保留已完成部分）；
      · 暂停请求 -> 抛 `JobPaused`（释放线程，任务落 `paused`，可继续）；
      · 否则写阶段/进度并落库（`last_progress_at` 用于卡住检测）。
    """
    jid = _resolve_jid(jid, where="checkpoint")
    if not jid:
        return
    if done is not None or total is not None:
        progress(int(done or 0), int(total or 0), msg or "", jid=jid)
    elif msg:
        note(msg, jid=jid)
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        if j.get("cancel_requested"):
            raise JobCancelled()
        if j.get("pause_requested"):
            raise JobPaused()
        j["last_progress_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        snap = dict(j)
    _persist(snap)


def resume_context(jid: str = "") -> dict:
    """当前任务可用的检查点（暂停/重试时由上层透传；无则空 dict）。"""
    jid = str(jid or getattr(_TLS, "jid", "") or "")
    if not jid:
        return {}
    with _LOCK:
        j = _JOBS.get(jid) or {}
        cp = j.get("checkpoint") or {}
    return dict(cp) if isinstance(cp, dict) else {}


def save_checkpoint(data: dict, *, jid: str = "") -> None:
    """保存可恢复的检查点（只存 JSON 可序列化的小对象，不存大结果）。"""
    jid = str(jid or getattr(_TLS, "jid", "") or "")
    if not jid:
        return
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            return
        # v1.50.0：同一任务检查点串行化，旧 seq 不得覆盖新快照。
        old = j.get("checkpoint") or {}
        try:
            if int((data or {}).get("seq") or 0) < int(old.get("seq") or 0):
                return
        except Exception:
            pass
        j["checkpoint"] = dict(data or {})
        j["last_progress_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        snap = dict(j)
    _persist(snap)


def find_recent(job_key: str, *, within_s: float = 120.0) -> str:
    """同键任务**最近刚结束**（`within_s` 内）也返回它的 job_id（v1.31.0）。

    为什么需要：用户"连点"时两次提交可能隔着一次入库的时间（实测 2 篇 7 s，
    25 篇就是几十分钟）——只匹配 queued/running 的话，第二次点击会在第一次
    **刚结束**时又建一个任务。所以把"刚刚完成"的也算同一批；真要重导，
    请求里带 `force: true` 即可绕过。
    """
    key = str(job_key or "")
    if not key:
        return ""
    import datetime as _dt
    cutoff = _dt.datetime.now() - _dt.timedelta(seconds=within_s)
    # v1.47.0（B1-02）：落库改成异步后，刚结束的任务可能"内存有、库里还没写"，
    # 只查库会让"连点去重"在这条亚秒级窗口里漏判 → 先查内存（口径与库里那条一致）。
    with _LOCK:
        mem_hits = [dict(j) for j in _JOBS.values() if j.get("job_key") == key]
    for j in sorted(mem_hits, key=lambda x: str(x.get("created_at") or ""), reverse=True):
        ts = str(j.get("finished_at") or j.get("created_at") or "")
        if not ts:
            continue
        try:
            when = _dt.datetime.fromisoformat(ts.replace("Z", ""))
        except Exception:
            return str(j.get("job_id") or "")
        if when >= cutoff:
            return str(j.get("job_id") or "")
    conn = _conn_read()
    if conn is None:
        return ""
    try:
        row = conn.execute(
            "SELECT job_id, finished_at, created_at FROM jobs WHERE job_key=?"
            " ORDER BY created_at DESC LIMIT 1", (key,)).fetchone()
        if not row:
            return ""
        ts = str(row[1] or row[2] or "")
        try:
            when = _dt.datetime.fromisoformat(ts.replace("Z", ""))
        except Exception:
            return str(row[0]) if ts else ""
        return str(row[0]) if when >= cutoff else ""
    except Exception:
        return ""
    finally:
        conn.close()


def find_active(job_key: str) -> str:
    """按幂等键找**还活着**的任务（queued/running）。命中返回 job_id，否则空串。

    为什么需要（v1.31.0 / 第 30 轮）：用户连点 6 次"开始导入"，服务端就建了 6 个任务，
    150 次重复导入排队 3 小时。前端锁只防"同一页面的手滑"，防不住双标签页/脚本，
    所以幂等必须落在服务端。
    """
    key = str(job_key or "")
    if not key:
        return ""
    with _LOCK:
        for j in _JOBS.values():
            if j.get("job_key") == key and j.get("status") in ("queued", "running"):
                return str(j.get("job_id"))
    conn = _conn_read()
    if conn is None:
        return ""
    try:
        row = conn.execute(
            "SELECT job_id FROM jobs WHERE job_key=? AND status IN ('queued','running')"
            " ORDER BY created_at DESC LIMIT 1", (key,)).fetchone()
        return str(row[0]) if row else ""
    except Exception:
        return ""
    finally:
        conn.close()


def request_cancel(jid: str) -> dict:
    """请求撤销一个任务。

    - `queued`：**立刻**置 `cancelled`（还没开跑，没必要等）；
    - `running`：只打 `cancel_requested`，由任务自己在**步骤/页边界**停下
      （不强杀线程 —— 强杀会留下半篇脏文档 / 半页脏译文）。
    """
    with _LOCK:
        j = _JOBS.get(jid)
        if j:
            if j.get("status") in ("done", "error", "interrupted", "timeout", "cancelled"):
                return {"ok": False, "status": j.get("status"), "error": "任务已结束"}
            if j.get("status") == "queued":
                j.update(status="cancelled", cancel_requested=1,
                         error="已撤销（排队中取消）",
                         finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
                _persist(dict(j))
                return {"ok": True, "status": "cancelled", "queued": True}
            if j.get("status") == _PAUSED:
                # v1.54.0：已暂停任务没有运行线程去观察 cancel_requested → 旧实现只打标记，
                # 状态永远停在 paused（用户实测：暂停后点「撤销」→ 仍显示已暂停）。暂停态可安全立即撤销。
                j.update(status="cancelled", cancel_requested=1,
                         error="已撤销（暂停中取消，已完成部分保留）",
                         finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
                _persist(dict(j))
                return {"ok": True, "status": "cancelled", "queued": False}
            j["cancel_requested"] = 1
            _persist(dict(j))
            return {"ok": True, "status": j.get("status"), "queued": False}
    conn = _conn_write()
    if conn is None:
        return {"ok": False, "error": "任务不存在"}
    try:
        cur = conn.execute("SELECT status FROM jobs WHERE job_id=?", (jid,)).fetchone()
        if not cur:
            return {"ok": False, "error": "任务不存在"}
        st = str(cur[0] or "")
        if st == "paused":
            conn.execute("UPDATE jobs SET status='cancelled', cancel_requested=1,"
                         " error=?, finished_at=? WHERE job_id=?",
                         ("已撤销（暂停中取消，已完成部分保留）",
                          time.strftime("%Y-%m-%dT%H:%M:%S"), jid))
            conn.commit()
            return {"ok": True, "status": "cancelled", "queued": False}
        if st not in ("queued", "running"):
            return {"ok": False, "status": st, "error": "任务已结束"}
        conn.execute("UPDATE jobs SET cancel_requested=1 WHERE job_id=?", (jid,))
        conn.commit()
        return {"ok": True, "status": st, "queued": False, "note": "进程内无该任务，已写撤销请求"}
    except sqlite3.OperationalError as e:
        # v1.47.0（B1-02）：短 timeout 下"库忙"会真的抛出来。不把它变成 500，
        # 按"没撤到"返回并说明（撤销是尽力而为，任务条下次轮询能看到真实状态）。
        return {"ok": False, "error": f"库忙，撤销未写入：{type(e).__name__}: {e}"}
    finally:
        conn.close()


def request_pause(jid: str) -> dict:
    """请求暂停：queued 立即 paused；running 打 pause_requested，任务在 checkpoint 让出线程。"""
    with _LOCK:
        j = _JOBS.get(jid)
        if j:
            st = str(j.get("status") or "")
            if st in _TERMINAL:
                return {"ok": False, "status": st, "error": "任务已结束"}
            if st == _PAUSED:
                return {"ok": True, "status": _PAUSED}
            if st == "queued":
                j.update(status=_PAUSED, pause_requested=1,
                         paused_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                         finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
                _persist(dict(j))
                return {"ok": True, "status": _PAUSED, "queued": True}
            j["pause_requested"] = 1
            _persist(dict(j))
            return {"ok": True, "status": "pausing", "queued": False,
                    "note": "将在当前步骤结束后暂停"}
    conn = _conn_write()
    if conn is None:
        return {"ok": False, "error": "任务不存在"}
    try:
        row = conn.execute("SELECT status FROM jobs WHERE job_id=?", (jid,)).fetchone()
        if not row:
            return {"ok": False, "error": "任务不存在"}
        st = str(row[0] or "")
        if st in _TERMINAL:
            return {"ok": False, "status": st, "error": "任务已结束"}
        if st == _PAUSED:
            return {"ok": True, "status": _PAUSED}
        if st == "queued":
            conn.execute("UPDATE jobs SET status=?, pause_requested=1, paused_at=?, "
                         "finished_at=? WHERE job_id=?", (_PAUSED, _now(), _now(), jid))
            conn.commit()
            return {"ok": True, "status": _PAUSED, "queued": True}
        conn.execute("UPDATE jobs SET pause_requested=1 WHERE job_id=?", (jid,))
        conn.commit()
        return {"ok": True, "status": "pausing", "queued": False}
    finally:
        conn.close()


def resume(jid: str) -> dict:
    """继续一个 **paused** 任务：优先用进程内配方；重启后用白名单 factory 从 retry_spec 重建。

    v1.50.0（V50-104/106）语义收口：
      · 只接受 `paused`；其余状态返回 `code="not_paused"` + 当前状态（API 映射 409），
        不再出现"点了继续却悄悄又开一个执行闭包"；
      · 无内存配方 → factory 重建（**在 `_LOCK` 之外**做，慢 factory 不许卡住任务热锁），
        legacy 无配方任务返回 `code="no_recipe"` + “该任务无持久化配方，请从原页面重新发起”；
      · `_RESUME_LOCK` 内二次确认 + 认领：双击/并发 resume 只有一个能拿到执行权；
      · 提交后重装 Future callback 与 watchdog（与首提同一套保护），并套
        `_finalizing_runner` 保证恢复后照样写终态（旧实现 resume 后永远 running）。
    """
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            prev = _retired_get(jid) or _from_db(jid)
            if prev is not None:
                has_factory = str((prev.get("retry_spec") or {}).get("kind") or "") in _FACTORIES
                return {"ok": False, "code": "not_in_memory", "status": prev.get("status"),
                        "error": ("任务已不在内存（服务重启过）：点「重试」可用持久化配方重建"
                                  if has_factory else
                                  f"任务已不在内存（服务重启过）且{_NO_RECIPE_MSG}")}
            return {"ok": False, "code": "not_found", "error": "任务不存在"}
        st = str(j.get("status") or "")
        if st != _PAUSED:
            return {"ok": False, "code": "not_paused", "status": st,
                    "error": f"只有已暂停任务可继续（当前状态：{st}）"}
        recipe = _RECIPES.get(jid)
        spec = dict(j.get("retry_spec") or {})
    rebuilt, rebuild_err, rebuild_code = False, "", ""
    if not recipe:
        recipe, rebuild_err, rebuild_code = _factory_recipe_ex(spec)
        if not recipe:
            return _no_recipe_error(rebuild_err, rebuild_code)
        rebuilt = True
    with _RESUME_LOCK:
        with _LOCK:
            j = _JOBS.get(jid)
            if not j:
                return {"ok": False, "code": "not_found", "error": "任务不存在"}
            st = str(j.get("status") or "")
            if st != _PAUSED:
                # 并发/双击：另一个 resume 已经认领（或任务已结束）→ 明确告知，不重复起跑
                return {"ok": False, "code": "not_paused", "status": st,
                        "error": f"只有已暂停任务可继续（当前状态：{st}；可能已被另一次操作恢复）"}
            recipe = _RECIPES.get(jid) or recipe
            _RECIPES[jid] = recipe
            j.update(status="running", pause_requested=0, paused_at=None, finished_at=None,
                     error=None, last_progress_at=_now())
            # 代次 +1：原来排队中的执行闭包轮到时必须认账退出（同一 job 只允许一个执行闭包）
            j["run_epoch"] = int(j.get("run_epoch") or 1) + 1
            _persist(dict(j))
        run = _finalizing_runner(jid, recipe)
        if not callable(run):
            return {"ok": False, "code": "factory_error", "error": "任务配方不可执行，请重新发起"}
        fut = _EXECUTOR.submit(run)
        fut.add_done_callback(lambda f: _on_future_done(f, jid))
        _dl = recipe.get("deadline")
        if _dl:
            try:
                if float(_dl) > 0:
                    _start_watchdog(jid, float(_dl))
            except (TypeError, ValueError):
                pass
    return {"ok": True, "status": "running", "rebuilt": rebuilt}


def retry(jid: str) -> dict:
    """重试：用同一任务配方创建**新任务**（失败/暂停/中断/超时均可）。

    v1.50.0（V50-104/106）：
      · 配方优先取进程内；没有就按 `retry_spec.kind` 找白名单 factory 重建，
        重建失败给出明确 `code`（legacy = `no_recipe`，参数不可信/缺文件 = `factory_error`）；
      · 新任务带 `retry_of` / 稳定 `operation_key` / 新 `attempt_key`，并继承旧检查点
        （已完成的项不重做）；
      · 双击由 `_RETRY_LOCK` + `operation_key` 活动尝试检查兜住 → 同一操作同时最多一个活动 attempt。
    """
    with _LOCK:
        j = _JOBS.get(jid)
        if not j:
            return {"ok": False, "code": "not_found", "error": "任务不存在"}
        recipe = _RECIPES.get(jid)
        spec = dict(j.get("retry_spec") or {})
        st = str(j.get("status") or "")
    if st in ("queued", "running", "pausing"):
        return {"ok": False, "code": "busy", "status": st,
                "error": "任务还在运行，请先暂停或撤销"}
    if not recipe:
        recipe, rebuild_err, rebuild_code = _factory_recipe_ex(spec)
        if not recipe:
            return _no_recipe_error(rebuild_err, rebuild_code)
    fn = recipe.get("fn") if callable(recipe.get("fn")) else recipe.get("run")
    args = tuple(recipe.get("args") or ())
    kwargs = dict(recipe.get("kwargs") or {})
    name = str(recipe.get("name") or j.get("name") or "后台任务")
    # 优先沿用**旧任务已持久化**的 retry_spec（可跨进程再次恢复），factory 的配方只作兜底
    spec = spec or dict(recipe.get("retry_spec") or {})
    deadline = recipe.get("deadline")
    job_key = str(recipe.get("job_key") or j.get("job_key") or "")
    old_cp = dict(j.get("checkpoint") or {})
    operation_key = (str(j.get("operation_key") or "") or str(job_key or "") or str(jid))
    attempt_key = uuid.uuid4().hex[:12]
    with _RETRY_LOCK:
        with _LOCK:
            for _o in _JOBS.values():
                if (_o.get("operation_key") == operation_key
                        and _o.get("status") in ("queued", "running", "pausing")
                        and _o.get("job_id") != jid):
                    return {"ok": False, "code": "active_attempt", "status": _o.get("status"),
                            "error": "同一操作已有活动尝试，请等它结束或先撤销"}
        try:
            new_jid = submit(name, fn, *args, deadline=deadline, job_key=job_key,
                             retry_spec=spec, retry_of=jid, operation_key=operation_key,
                             attempt_key=attempt_key, initial_checkpoint=old_cp, **kwargs)
        except Exception as e:                                 # noqa: BLE001
            return {"ok": False, "code": "submit_failed",
                    "error": f"重试提交失败：{type(e).__name__}: {e}"}
    return {"ok": True, "job_id": new_jid, "status": "queued", "retry_of": jid}


def ack_failed(jid: str) -> dict:
    """确认失败：健康徽标不再统计该任务。"""
    with _LOCK:
        j = _JOBS.get(jid)
        if j:
            j["ack_failed"] = 1
            _persist(dict(j))
            return {"ok": True, "status": j.get("status"), "ack_failed": 1}
    conn = _conn_write()
    if conn is None:
        return {"ok": False, "error": "任务不存在"}
    try:
        row = conn.execute("SELECT status FROM jobs WHERE job_id=?", (jid,)).fetchone()
        if not row:
            return {"ok": False, "error": "任务不存在"}
        conn.execute("UPDATE jobs SET ack_failed=1 WHERE job_id=?", (jid,))
        conn.commit()
        return {"ok": True, "status": row[0], "ack_failed": 1}
    finally:
        conn.close()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def should_stop(jid: str = "") -> bool:
    """任务内部自查：现在该不该停？（只该在**步骤/页边界**调用）"""
    jid = jid or str(getattr(_TLS, "jid", "") or "")
    if not jid:
        return False
    with _LOCK:
        j = _JOBS.get(jid) or {}
        return bool(j.get("cancel_requested")) or j.get("status") == "cancelled"


def _safe(res):
    if isinstance(res, (dict, list, str, int, float, bool)) or res is None:
        return res
    if hasattr(res, "as_dict"):
        return res.as_dict()
    return str(res)


def get(jid: str) -> dict | None:
    """读一条任务。**迟到访问绝不抛 KeyError / 返回 None 式的"任务不存在"**。

    v1.48.0（R50-B1-10）：读取顺序 = 内存活任务 → **终态保留 LRU** → 库兜底。
    中间那层就是"任务刚被 `_trim()` 淘汰、库里又还没写完/已被 prune"的窗口：
    旧实现直接落库读，库忙/没行时返回 None，前端把正在收尾的任务当成"不存在"，
    门禁（W7）则看到幽灵 running。现在返回的是**终态快照**（带 `from_retired: True`）。
    """
    with _LOCK:
        if jid in _JOBS:
            return dict(_JOBS[jid])
    ret = _retired_get(jid)
    if ret is not None:
        ret["from_retired"] = True
        return ret
    return _from_db(jid)


def _from_db(jid: str) -> dict | None:
    conn = _conn_read()
    if conn is None:
        return None
    try:
        r = conn.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone()
        return _row_to_job(dict(r)) if r else None
    except Exception:
        return None
    finally:
        conn.close()


def _slim(j: dict) -> dict:
    """列表用的**瘦身**视图：不带 `result`。

    为什么必须瘦身：一条 ask 的结果 JSON 实测 30–60 KB（含 claim/证据/引用原文），
    `/api/v1/jobs` 每次返回 30 条 → 前端每 4s 拉一次接近 1–2 MB；
    请求一超时，前端旧实现的 `catch { return; }` 会**永久停掉轮询**，任务条就永远挂在那里。
    """
    return {"job_id": j.get("job_id"), "name": j.get("name"), "status": j.get("status"),
            # `progress_n` 是**日志条数**（历史字段，别拿它当计数用）；
            # 下面是 v1.30.0（P4）的结构化计数：`progress_done/progress_total/progress_msg`。
            "progress_n": len(j.get("progress") or []),
            "progress_done": j.get("progress_done"),
            "progress_total": j.get("progress_total"),
            "progress_msg": j.get("progress_msg") or "",
            "progress_unit": j.get("progress_unit") or "篇",
            "cancel_requested": int(j.get("cancel_requested") or 0),
            "pause_requested": int(j.get("pause_requested") or 0),
            "paused_at": j.get("paused_at"),
            "ack_failed": int(j.get("ack_failed") or 0),
            "last_progress_at": j.get("last_progress_at"),
            "retry_of": j.get("retry_of"), "operation_key": j.get("operation_key"),
            "attempt_key": j.get("attempt_key"),
            "created_at": j.get("created_at"), "started_at": j.get("started_at"),
            "finished_at": j.get("finished_at"), "error": j.get("error"),
            "stale": bool(j.get("stale"))}


# v1.15.0（R13-④）：**超时无进展 = stale**。前端任务条早已按 `j.stale` 过滤，但服务端从来
# 没人置过这个位（典型的"半截功能"）：一个把线程卡死的任务会永远显示"1 个后台任务"。
STALE_AFTER_S = 900        # 15 分钟没有任何进度更新 → 认为僵死


def _parse_ts(sv: str) -> float:
    try:
        return time.mktime(time.strptime(str(sv), "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0.0


def _last_activity(j: dict) -> float:
    """最后一次"活着"的证据：最近一条进度的时间，其次 started_at，再退 created_at。"""
    best = _parse_ts(j.get("started_at") or j.get("created_at") or "")
    for p in (j.get("progress") or [])[-3:]:
        ts = str((p or {}).get("ts") or "")
        if len(ts) == 8:                      # "HH:MM:SS" → 拼今天
            try:
                today = time.strftime("%Y-%m-%d")
                best = max(best, time.mktime(time.strptime(today + " " + ts, "%Y-%m-%d %H:%M:%S")))
            except Exception:
                pass
    return best


def _mark_stale(j: dict, now: float | None = None) -> None:
    if j.get("status") in ("queued", "running"):
        last = _last_activity(j)
        j["stale"] = bool(last and ((now or time.time()) - last) > STALE_AFTER_S)
    else:
        j["stale"] = False


def list_jobs(limit: int = 30, *, slim: bool = True) -> list[dict]:
    """任务列表。**绝不持 `_LOCK` 做 I/O**（v1.48.0 / R50-B1-10）。

    病灶（MC11-H6 证据 `mc-d-jobs.txt`）：旧实现虽然只在锁内取内存快照，但 `_persist`
    会长时间持 `_LOCK`，`GET /api/v1/jobs` 实测被卡 **29.56 s**，任务条一起僵住。
    现在三道分界：
      ① 锁内只做内存快照（微秒级，锁下 <100 ms 有测试钉住）；
      ② DB 读走**独立只读连接 + 1.5 s 短超时**，且**一次**查询同时做"补历史行"与
         "库终态覆盖内存态"（旧实现两次全表排序）；
      ③ 库不可用/忙 → 只返回内存态（任务条不会因为库忙而消失）。
    """
    with _LOCK:
        mem = [dict(v) for v in _JOBS.values()]
        # v1.48.0（R50-B1-10）：内存表里已被淘汰的终态（有界 LRU）也要出现在任务条上，
        # 否则"任务刚跑完就被列表抹掉"（用户视角=结果丢了）。过期/超量由 `_retire_locked` 管。
        have_mem = {m.get("job_id") for m in mem}
        mem.extend(dict(v) for v in _RETIRED.values()
                   if v.get("job_id") not in have_mem)
    rows: list[dict] = []
    conn = _conn_read()
    if conn is not None:
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                (max(int(limit), 50),)).fetchall()]
        except Exception:                                      # noqa: BLE001
            rows = []
        finally:
            conn.close()
    if rows:
        have = {m.get("job_id") for m in mem}
        for r in rows:
            if r.get("job_id") in have:
                continue
            try:
                mem.append(_row_to_job(r))
            except Exception:                                  # noqa: BLE001
                pass
        # v1.15.0（R13-4）：**DB 终态覆盖内存态**。进程内 `_JOBS` 可能停在 running
        # （线程异常/被回收），而库里已经是 done —— 不覆盖就会永远显示"N 个后台任务"。
        by_id = {r.get("job_id"): r for r in rows}
        for j in mem:
            d = by_id.get(j.get("job_id"))
            if d and d.get("status") in ("done", "error", "interrupted") \
                    and j.get("status") != d["status"]:
                j["status"] = d["status"]
                j["finished_at"] = d.get("finished_at") or j.get("finished_at")
                j["_from_db_override"] = True
    for j in mem:
        _mark_stale(j)
    out = sorted(mem, key=lambda x: (x.get("created_at") or ""), reverse=True)[:limit]
    return [_slim(j) for j in out] if slim else out


def prune(*, keep_done: int = 120, keep_days: int = 14) -> dict:
    """清理**已结束**的任务记录（v1.18.0，R17-⑤）。

    为什么需要（用户原话："我不要再看到历史原因留下的各种尾巴"）：
    `jobs` 表只写不删，实测堆了 **253 条**已结束记录（done 154 / interrupted 99），
    任务接口每次都要在整表里排序取前 N；用户看到的"任务历史"也越来越像噪声。
    策略：终态记录**按数量 + 时间**双保留（各保留最近 200 条 / 14 天），运行中的一律不动。

    v1.48.0（R50-B1-04）：改用**短超时**写连接（`_conn_write`，1.5 s）。调用方已从
    `create_app` 启动路径挪到后台线程；短超时让它撞上长写事务时**快速失败**（由调用方
    告警一次、下次启动重来），而不是在后台线程里干等 30 s。
    """
    conn = _conn_write()
    if conn is None:
        return {"ok": False, "error": "库不可用"}
    try:
        terms = ("done", "error", "timeout", "interrupted", "cancelled")
        marks = ",".join("?" * len(terms))
        before = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN ({marks})",
                              terms).fetchone()[0]
        # ① 数量保留：按 created_at 倒序，超出 keep_done 的终态记录删除
        keep_ids = [r[0] for r in conn.execute(
            f"SELECT job_id FROM jobs WHERE status IN ({marks})"
            " ORDER BY COALESCE(finished_at, created_at) DESC LIMIT ?", (*terms, keep_done))]
        # ② 时间保留：超过 keep_days 的终态记录一律删
        old_ids = [r[0] for r in conn.execute(
            f"SELECT job_id FROM jobs WHERE status IN ({marks})"
            " AND COALESCE(finished_at, created_at) < datetime('now', ?)",
            (*terms, f"-{int(keep_days)} days"))]
        drop = set(old_ids)
        if keep_ids:
            marks2 = ",".join("?" * len(keep_ids))
            drop |= {r[0] for r in conn.execute(
                f"SELECT job_id FROM jobs WHERE status IN ({marks}) AND job_id NOT IN ({marks2})",
                (*terms, *keep_ids))}
        for jid in drop:
            conn.execute("DELETE FROM jobs WHERE job_id=?", (jid,))
        conn.commit()
        after = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN ({marks})",
                             terms).fetchone()[0]
        with _LOCK:                     # 内存里同终态的也一并清掉，避免"刚删又冒出来"
            for jid in list(_JOBS):
                if jid in drop:
                    _JOBS.pop(jid, None)
                    _forget(jid, drop_pending=True)
            for jid in drop:            # v1.48.0：终态保留 LRU 同步清（库里已删，不许复活）
                _RETIRED.pop(jid, None)
                _RETIRED_AT.pop(jid, None)
        return {"ok": True, "before": int(before), "after": int(after),
                "removed": len(drop), "by_age": len(old_ids)}
    finally:
        conn.close()


def _db_written_by_others(window_s: float = 0.35) -> bool:
    """探一下"库里现在有没有**别的连接**在提交写"（v1.48.0，MC11-H6 用）。

    为什么需要：两个实例共用同一个库时（实验/双开），新起的进程若无条件把
    `queued/running` 全标成 interrupted，就会把**另一个实例正在跑的任务**误标
    （实测 server1 正在导入、server2 一起来历史条目就变 interrupted）。
    `PRAGMA data_version` 在**别的连接**提交后才会变（本连接自己的写不变），
    所以"窗口内有没有变化"= "现在有没有别人在写库" = 大概率还有一个活着的实例。

    只用于启动期的一次性判断：探到外部写就**先不动**（调用方稍后重试），
    宁可晚一点清理，也不误标用户正在跑的任务。库不可用时返回 False（按"没有别人"处理）。
    """
    try:
        conn = _conn_write()
    except Exception:                                              # noqa: BLE001
        return False
    if conn is None:
        return False
    try:
        try:
            v1 = int(conn.execute("PRAGMA data_version").fetchone()[0])
        except Exception:                                          # noqa: BLE001
            return False
        time.sleep(max(0.05, min(float(window_s), 1.0)))
        try:
            v2 = int(conn.execute("PRAGMA data_version").fetchone()[0])
        except Exception:                                          # noqa: BLE001
            return False
        return v1 != v2
    finally:
        try:
            conn.close()
        except Exception:                                          # noqa: BLE001
            pass


def _jobs_columns(conn) -> set[str]:
    try:
        return {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    except Exception:                                          # noqa: BLE001
        return set()


def mark_interrupted(*, before_ts: str | None = None, stale_s: float = 0.0) -> int:
    """进程启动时把上次没跑完的任务标成 interrupted（否则永远显示 running）。

    返回值：`>0` 标记条数；`0` 没有要标的；`-1` 库不可用/写失败；
    `-2` 探到**外部连接正在写库**（旧库没有 updated_at 时的保守判断）⇒ 本次先不动。

    **不传参数时（旧调用方式，如 qa W7 门禁）行为与旧实现逐字一致**：无条件标记
    `queued/running` —— 这条语义是 W7 判据，绝不改。

    传 `before_ts`（本进程启动时刻，本地 `%Y-%m-%dT%H:%M:%S`）+ `stale_s` 时：
      · 只动 `created_at <= before_ts` 的行（启动前就存在；启动后新提交的不许误标）；
      · 且 `updated_at <= now - stale_s`（**超过阈值没有任何状态变更**才算没跑完）。

    v1.48.0（R50-B1-10 / MC11-H6 残余①）：旧实现（B1-04）只能拿
    `COALESCE(started_at, created_at)` + 0.35 s `PRAGMA data_version` 写探测近似——
    另一实例的任务已经跑了 >120 s、探测窗口又恰好没有写时仍会被误标。现在 `_persist`
    写 `updated_at`（且有 60 s 心跳），判据变成**库里有确切时间戳**的精确比较；
    也正因为判据精确，`updated_at` 列存在时不再需要那个近似探测（探测会把本进程
    flusher 的合法写入误当成"别的实例在写"→ 该清理的清理不掉）。
    未迁移的老库（没有 updated_at 列）保留旧近似：列判据 + 写探测。
    """
    # v1.48.0（R50-B1-10）：先把**还没落库的状态变更**刷进库，再做 UPDATE。
    # 为什么必须：B1-02 起落库是异步的（flusher 有 200 ms 节流），`mark_interrupted`
    # 若抢在"刚提交的任务那一行还在队列里"时 UPDATE，随后那条 queued/running 快照
    # 落库会把 interrupted 冲掉 —— qa W7 的"卡住旧任务必须被标 interrupted"因此**偶发红**
    # （实测 3 次跑 2 次红：`stale_status=running`）。刷完再 UPDATE，顺序就是确定的。
    if _STORE["settings"] is not None and _PEND:
        try:
            flush(timeout=1.0)
        except Exception:                                      # noqa: BLE001
            pass
    conn = _conn_write()
    if conn is None:
        return -1
    try:
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        where = "status IN ('queued','running')"
        args: tuple = (now,)
        if before_ts:
            cols = _jobs_columns(conn)
            precise = "updated_at" in cols
            if not precise and _db_written_by_others():
                return -2                          # 老库：没有时间戳，只能保守不动
            try:
                cutoff = time.strftime(
                    "%Y-%m-%dT%H:%M:%S",
                    time.localtime(time.time() - max(0.0, float(stale_s))))
            except Exception:                                      # noqa: BLE001
                cutoff = before_ts
            anchor = "COALESCE(updated_at, started_at, created_at)" if precise \
                else "COALESCE(started_at, created_at)"
            where += f" AND created_at <= ? AND {anchor} <= ?"
            args = (now, before_ts, cutoff)
        cur = conn.execute(
            f"UPDATE jobs SET status='interrupted', finished_at=? WHERE {where}", args)
        conn.commit()
        return cur.rowcount or 0
    except Exception:
        return -1
    finally:
        conn.close()


def _trim() -> None:
    """内存任务表的容量治理。

    v1.39.0（第三十九轮 P7）：**把 `cancelled` / `timeout` 也纳入淘汰**。
    老实现只淘汰 `done/error/interrupted` —— 于是一条被撤销或被看门狗判超时的任务
    会**永远留在 `_JOBS` 里**（`_trim` 只在 `submit` 时触发，且对这两种终态无计可施）。
    用户越是"点取消/等超时"，内存表就越长；`/api/v1/jobs` 每次还要把它们序列化一遍。
    """
    if len(_JOBS) <= MAX_KEEP:
        return
    done = [j for j in _JOBS.values() if j["status"] in _TERMINAL]
    for j in sorted(done, key=lambda x: x.get("finished_at") or ""):
        snap = dict(j)
        _JOBS.pop(j["job_id"], None)
        # v1.48.0（R50-B1-10）：**淘汰 ≠ 消失** —— 终态快照进有界 LRU 留 N 分钟，
        # 迟到访问（前端轮询慢一拍 / GET /jobs/{id}）拿到终态而不是 KeyError/幽灵 running。
        _retire_locked(snap)
        _forget(j["job_id"])
        if len(_JOBS) <= MAX_KEEP:
            break
