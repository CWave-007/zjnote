"""进程内短期记忆（TTL 缓存）——专治"统计类"只读聚合反复扫大库。

为什么需要（v1.22.0 · R21-③）：
  设置页每次进入都要等 5–10 s。实测根因**不是**前端等待，而是三条只读聚合在
  1.3 GB 的 `data/index.sqlite`（放在 `/mnt/e` 的 9p 挂载上）里做全表扫描：
    - `cache.stats()`   全表扫 `llm_cache`（3.2 万行）→ 9–11 s
    - `budget.report()` 扫 `llm_calls` 近 30 天（27 万行）→ 5–30 s（随 IO 争用剧烈抖动）
    - `budget.check()`  今日/本月 token 用量 → 1.5–2.2 s
  这三样都是**给人看的统计数字**，几十秒的滞后完全可以接受；不该让页面为它阻塞。

约定：
  - 只缓存**只读聚合**结果（数字/字典），不缓存业务对象；
  - 写路径（缓存清除、模型调用记录）显式 `invalidate(prefix)`，不靠 TTL 猜；
  - 线程安全（FastAPI 同步端点跑在线程池里，必须加锁）。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

_LOCK = threading.Lock()
_STORE: dict[str, tuple[float, Any]] = {}      # key -> (expire_at, value)
# **必须有上限**（v1.39.0 第三十九轮 P6）：`_STORE` 原先无界。它存的都是小聚合（几十字节），
# 但键空间是**开集**（例如 `/usage?days=N` 会生成 `usage:report:{N}`，N 由调用方给）。
# 上限 256；超限时先清已过期，仍超则丢掉最早到期的一条（等价于"提前过期"，语义安全）。
_STORE_MAX = 256


# F-19：本模块的**模块级缓存**就地登记（谁写缓存谁声明），
# `core.meminfo` 按固定顺序把它们拼成报告用的 REGISTRY（输出与旧版逐字一致）。
CACHES: list[tuple[str, str, str]] = [
    ("zjnote.core.memo", "_STORE", "进程内 TTL 记忆"),
    ("zjnote.core.memo", "_COMPUTING", "并发去重占位"),
]


def _put(key: str, expire_at: float, val: Any) -> None:
    """唯一写入口：写缓存并维持上限（所有写入点都必须走这里）。"""
    _STORE[key] = (expire_at, val)
    if len(_STORE) <= _STORE_MAX:
        return
    now = time.time()
    for k in [k for k, (exp, _v) in _STORE.items() if exp <= now]:
        _STORE.pop(k, None)
    while len(_STORE) > _STORE_MAX:
        try:
            oldest = min(_STORE.items(), key=lambda kv: kv[1][0])[0]
        except ValueError:
            break
        _STORE.pop(oldest, None)


def get(key: str, ttl: float, fn: Callable[[], Any]) -> Any:
    """命中则返回旧值；否则执行 fn 并记住 ttl 秒。fn 抛错不写缓存。"""
    now = time.time()
    with _LOCK:
        hit = _STORE.get(key)
        if hit and hit[0] > now:
            return hit[1]
    val = fn()                                  # 锁外执行：慢查询不能挡住别的请求
    with _LOCK:
        _put(key, now + ttl, val)
    return val


# ---- 过期不阻塞：stale-while-revalidate -------------------------------------
# 场景：数字类统计（token 报表/缓存体积）算一次要 5–10 s。若"过期就同步重算"，
# 用户每隔 TTL 就会又撞上一次卡顿。做法：**先用旧值立刻返回**，后台线程悄悄重算；
# 只有"从来没有过值"的第一次才同步算。
_REFRESHING: set[str] = set()


def _bg_refresh(key: str, ttl: float, fn: Callable[[], Any]) -> None:
    with _LOCK:
        if key in _REFRESHING:
            return
        _REFRESHING.add(key)
    def _run():
        try:
            val = fn()
            with _LOCK:
                _put(key, time.time() + ttl, val)
        except Exception:
            pass                      # 后台刷新失败：保留旧值，等下次机会
        finally:
            with _LOCK:
                _REFRESHING.discard(key)
    threading.Thread(target=_run, name=f"memo-refresh:{key}", daemon=True).start()


_COMPUTING: dict[str, threading.Event] = {}


def get_swr(key: str, ttl: float, fn: Callable[[], Any]) -> Any:
    """带 stale-while-revalidate 的读取。fn 必须**自带连接**（会在后台线程执行）。

    v1.29.0（P14）：**并发去重**。旧实现在"还没有值"时让每个请求各算一遍（实测 40 s 的
    聚合在启动瞬间被三四个端点同时触发 → 4 倍冷读），现在第一个请求负责算，其余等它的结果
    （最多等 `min(ttl, 120)` 秒；期间算完了就直接返回）。
    """
    now = time.time()
    with _LOCK:
        hit = _STORE.get(key)
    if hit and hit[0] > now:
        return hit[1]
    if hit:                            # 过期但有旧值 → 先给旧的，后台刷新
        _bg_refresh(key, ttl, fn)
        return hit[1]
    # 一次都没有：第一个请求算，其余排队等（避免并发重复扫大表）
    with _LOCK:
        ev = _COMPUTING.get(key)
        owner = ev is None
        if owner:
            ev = threading.Event()
            _COMPUTING[key] = ev
    if not owner:
        ev.wait(timeout=min(120.0, max(5.0, ttl)))       # 等别人算完
        with _LOCK:
            hit2 = _STORE.get(key)
        if hit2 is not None:
            return hit2[1]
        # 等待超时/对方失败：自己算（不能永远返回空）
    try:
        val = fn()
        with _LOCK:
            _put(key, time.time() + ttl, val)
        return val
    finally:
        if owner:
            with _LOCK:
                _COMPUTING.pop(key, None)
            ev.set()


def seed(key: str, value: Any, ttl: float = 0.0) -> None:
    """把**上一次进程算出来的旧值**塞进缓存（v1.29.0 / P14，跨重启复用）。

    `expire_at` 设为 0（立刻过期但**有值**）——和 `get_swr` 配合就是：
    第一次请求立刻拿到旧值、后台线程去重算并覆盖。这样"服务刚起来、统计还没算完"
    那段时间用户不用干等（实测真实冷启动：`/usage` 41.9 s、`/cache` 44.1 s）。
    """
    with _LOCK:
        _put(key, time.time() + max(0.0, ttl), value)


def peek(key: str) -> Any:
    """读缓存里的值（不触发重算、不看 TTL）；没有返回 None。"""
    with _LOCK:
        hit = _STORE.get(key)
    return None if hit is None else hit[1]


def invalidate(prefix: str = "") -> int:
    """按前缀清空（空串 = 全清）。返回清掉的条数。"""
    with _LOCK:
        if not prefix:
            n = len(_STORE)
            _STORE.clear()
            return n
        keys = [k for k in _STORE if k.startswith(prefix)]
        for k in keys:
            _STORE.pop(k, None)
        return len(keys)


def info() -> dict:
    """调试用：当前缓存键与剩余 TTL。"""
    now = time.time()
    with _LOCK:
        return {k: round(max(0.0, exp - now), 1) for k, (exp, _v) in _STORE.items()}
