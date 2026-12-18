"""进程内存与模块级缓存的内省（只读诊断，**不改任何业务行为**）。

为什么需要（v1.39.0，第三十九轮 P1）：
  用户反馈"用着用着就变卡"。实测常驻 7 h 15 m 的实例 RSS = **5.72 GB**（宿主仅 7.8 GB 内存、
  2 GB swap 已用 1.6 GB，`MemAvailable` 只剩 317 MB），于是 `/api/v1/papers` >90 s、
  `/api/v1/jobs` 40 s —— 这不是"某个接口写慢了"，而是**整机换页**。
  但没有归因就没法改：本项目里存在 6 处**无上限**的模块级缓存（历史注释里
  `figtruth._INK_CACHE` 已经因为"预热 1250 页 RSS 1.5 GB 且仍在涨"被加了上限，
  同文件的 `_ROWS_CACHE` 却被漏了）。所以需要一把**恒定的尺子**把每一处缓存量出来。

口径与边界：
  - 只读：不触发任何重算、不修改任何缓存（`_sample_bytes` 只做 `sys.getsizeof` 递归）；
  - 近似：`bytes_est` 是"抽样 3 条 × 条目数"的外推值，用于**排序**而非精确核算；
  - 只在显式调用时计算（`GET /api/v1/debug/mem`），不进任何热路径；
  - 缓存清单**显式登记**而不是自动扫描 `gc.get_objects()`：自动扫描会把解释器内部对象也算进来，
    噪声大且极易在报告里失真。
"""
from __future__ import annotations

import os
import sys
import threading

# F-19：登记表**下沉到各自模块**（每个模块文件里有 `CACHES = [(模块, 属性, 说明), …]`），
# 这里只按**固定顺序**拼接 —— 好处有两个：
#   ① 谁写缓存谁声明，改代码的人不用来改 core/meminfo（也不会忘记登记）；
#   ② 子仓单独安装时不会挂着一堆"别的仓的缓存路径"（旧版把 8 个跨仓路径硬编码在这里）。
# ⚠️ 顺序即报告顺序（S7c 快照逐条比对），所以这张表**按模块分组、顺序不许调**。
_REGISTRY_ORDER: list[str] = [
    "zjnote.reading.figtruth", "zjnote.reading.cropfit", "zjnote.reading.figures",
    "zjnote.reading.layout", "zjnote.reading.translate", "zjnote.reading.tables",
    "zjnote.reading.docterms", "zjnote.reading.domainterms",
    "zjnote.rag.retrieve", "zjnote.ingest.import_", "zjnote.survey.slices",
    "zjnote.core.memo", "zjnote.api.jobs", "zjnote.llm.client",
    "zjnote.core.cite", "zjnote.reading.figbind",
]
_extra_registry: list[tuple[str, str, str]] = []


def register_caches(entries) -> None:
    """允许第三方模块登记自己的缓存（默认空；不影响内置顺序）。"""
    for e in entries or []:
        t = tuple(e)
        if len(t) == 3 and t not in _extra_registry:
            _extra_registry.append(t)          # type: ignore[arg-type]


def registry() -> list[tuple[str, str, str]]:
    """拼出报告用的登记表（懒导入：避免 `import meminfo` 就把 reading/rag 全拖进来）。"""
    import importlib
    out: list[tuple[str, str, str]] = []
    for name in _REGISTRY_ORDER:
        try:
            mod = importlib.import_module(name)
        except Exception:                                        # noqa: BLE001
            continue                                             # 子仓单独安装时缺模块属正常
        for entry in getattr(mod, "CACHES", []) or []:
            t = tuple(entry)
            if len(t) == 3 and t not in out:
                out.append(t)                                    # type: ignore[arg-type]
    out.extend(x for x in _extra_registry if x not in out)
    return out


def REGISTRY() -> list[tuple[str, str, str]]:                     # 兼容旧名（函数形式）
    return registry()


_MAX_NODES = 200_000            # 单次 deep-size 的节点预算（防诊断本身吃 CPU）
_SAMPLES = 3                    # 每个缓存抽样条目数

_SIZE_CACHE: dict[int, int] = {}


def _sizeof(obj, budget: list[int]) -> int:
    """`sys.getsizeof` 的浅递归版本：容器展开一层，超过预算即停。

    为什么不用 pympler：本项目不引新依赖；这里的用途是**排序**（谁最大的量级），
    不是精确核算，误差 2–3 倍不影响结论。
    """
    try:
        n = sys.getsizeof(obj)
    except Exception:
        return 0
    budget[0] -= 1
    if budget[0] <= 0:
        return n
    if isinstance(obj, dict):
        for k, v in list(obj.items())[:64]:
            n += _sizeof(k, budget) + _sizeof(v, budget)
            if budget[0] <= 0:
                break
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for v in list(obj)[:64]:
            n += _sizeof(v, budget)
            if budget[0] <= 0:
                break
    return n


def _cache_size(obj) -> tuple[int, int]:
    """返回 (条目数, 估算字节数)。值可能是 dict / set / list / tuple(at, val)。"""
    if obj is None:
        return 0, 0
    try:
        n = len(obj)
    except Exception:
        return 0, 0
    if n == 0:
        return 0, 0
    # _META_ARXIV_CACHE 这类"单条 dict 包 map"的结构：把 map 摊平算
    if isinstance(obj, dict) and set(obj) >= {"at", "map"} and isinstance(obj.get("map"), dict):
        items = list(obj["map"].items())
        n = len(items)
    elif isinstance(obj, dict):
        items = list(obj.items())
    elif isinstance(obj, (list, set, frozenset)):
        items = list(obj)
    else:
        return n, 0
    if not items:
        return n, 0
    step = max(1, len(items) // _SAMPLES)
    picks = items[::step][:_SAMPLES]
    budget = [_MAX_NODES // max(1, len(picks))]
    tot = sum(_sizeof(p, budget) for p in picks)
    per = tot / max(1, len(picks))
    return n, int(per * n)


def _module(name: str):
    try:
        return sys.modules.get(name) or __import__(name, fromlist=["_"])
    except Exception:
        return None


def _rss_mb() -> int:
    try:
        with open(f"/proc/{os.getpid()}/status", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0


def hygiene() -> dict:
    """一次"内存卫生"：`gc.collect()` + MuPDF store 收缩 + `malloc_trim(0)`。

    v1.39.0（第三十九轮 P1）的实测依据链：
      1) 在全新进程里冷算 24 页版面 → RSS 79 → **577 MB**（每页约 20 MB）；
      2) `tracemalloc` 同期报告的 Python 堆只有 **23 MB 当前 / 113 MB 峰值**
         ⇒ 这 500 多 MB **不是 Python 对象**，是 PDF 解析/渲染的本地内存；
      3) 单跑 `malloc_trim(0)` 只退得回 55–134 MB；补上 `fitz.TOOLS.store_shrink(100)`
         （MuPDF 自己的内容流/字体缓存）后，**每处理完一篇做一次卫生**，
         36 页的驻留峰值从 **577 MB 压到 292 MB 且稳定不再涨**；
      4) 老化实例（连续 7 h 15 m）RSS 5.72 GB、宿主仅 7.8 GB、`MemAvailable` 只剩 317 MB，
         此时 `/api/v1/papers` >90 s、`/api/v1/jobs` 40 s —— 即"用着用着就变卡"的物理成因。

    安全性：三步都**只影响分配器/缓存状态**，不触碰任何业务对象内容；
    每一步都 try/except，缺库或非 glibc 平台静默跳过。
    """
    import gc
    before = _rss_mb()
    try:
        gc.collect()
    except Exception:
        pass
    # ⚠ **不许在这里 `import fitz`**（v1.39.0 自检发现）：
    # PyMuPDF 是 AGPL-3.0，本项目刻意让它保持**可选**（`reading/figtruth.py` 只在函数内
    # 局部 import，缺失即降级）。`hygiene()` 是任务收尾与常驻线程会调的路径，
    # 一旦这里 import fitz，AGPL 就从"可选"变成"事实必需"——`qa release` 门立刻抓到
    # （实测报 `zjnote/core/meminfo.py` 的 `import fitz`），这是**许可姿态的倒退**。
    # 正确做法：**只用"已经加载的" fitz**，绝不主动把它拉进进程。
    # 效果不打折：只要用户看过图卡/图内文字，fitz 就已经在 sys.modules 里了。
    shrank = False
    try:
        _fitz = sys.modules.get("fitz")
        if _fitz is not None:
            _fitz.TOOLS.store_shrink(100)
            shrank = True
    except Exception:
        shrank = False
    trimmed = False
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        trimmed = True
    except Exception:
        trimmed = False
    after = _rss_mb()
    return {"rss_before_mb": before, "rss_after_mb": after,
            "released_mb": max(0, before - after),
            "mupdf_shrink": shrank, "malloc_trim": trimmed}


def trim() -> dict:
    """把**已释放但没还给操作系统**的堆内存退回去（等价于 `hygiene()`，保留旧名）。"""
    return hygiene()


def report(*, deep: bool = True) -> dict:
    """当前进程的内存与画像。`deep=False` 只报条目数（更便宜）。"""
    caches: list[dict] = []
    total_est = 0
    for mod_name, attr, desc in registry():
        mod = _module(mod_name)
        label = f"{mod_name.split('.')[-1]}.{attr}"
        if mod is None or not hasattr(mod, attr):
            caches.append({"name": label, "desc": desc, "entries": None,
                           "bytes_est": None, "missing": True})
            continue
        obj = getattr(mod, attr)
        if deep:
            n, b = _cache_size(obj)
            total_est += b
        else:
            try:
                n, b = len(obj), 0
            except Exception:
                n, b = 0, 0
        caches.append({"name": label, "desc": desc, "entries": n,
                       "bytes_est": b, "mb_est": round(b / 1048576.0, 1)})
    caches.sort(key=lambda c: -(c.get("bytes_est") or 0))
    return {
        "pid": os.getpid(),
        "rss_mb": _rss_mb(),
        "threads": threading.active_count(),
        "cache_total_mb_est": round(total_est / 1048576.0, 1),
        "caches": caches,
    }


def scan_modules(*, min_entries: int = 200, top: int = 40) -> list[dict]:
    """扫描 `sys.modules` 里所有 `zjnote.*` 模块的**模块级容器**，报出条目数最多的若干个。

    为什么需要它（第三十九轮 P1 的教训）：登记表只能看见"我知道的缓存"。做归因时发现
    有些容器没登记（或后来新增的没人补登记），于是"内存涨了但表里看不见"。
    这个扫描是**兜底**：不看名字，只看"谁长了"，条目数 ≥ `min_entries` 才报，
    避免把常量表（如 `_PLACE_ZH`、`_SECTION_LABELS`）当噪声。
    只读、只在显式调用时跑（`GET /api/v1/debug/mem?scan=1`）。
    """
    out: list[dict] = []
    for name, mod in list(sys.modules.items()):
        if not name.startswith("zjnote") or mod is None:
            continue
        d = getattr(mod, "__dict__", None)
        if not isinstance(d, dict):
            continue
        for attr, val in list(d.items()):
            if attr.startswith("__"):
                continue
            if not isinstance(val, (dict, list, set, tuple)):
                continue
            try:
                n = len(val)
            except Exception:
                continue
            if n < min_entries:
                continue
            _n, b = _cache_size(val)
            out.append({"cache": f"{name.split('.')[-1]}.{attr}", "entries": n,
                        "mb_est": round(b / 1048576.0, 1), "bytes_est": b})
    out.sort(key=lambda x: -x["bytes_est"])
    return out[:top]

