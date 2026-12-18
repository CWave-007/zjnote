"""`.work/` 过期 QA 产物回收（§8 自动回收落地，2026-11-05）。

## 为什么要有这个模块

无头 Chrome 的 `--user-data-dir` 每次启动都新建一个（`zjnote/qa/render.py::_prep_profile`、
`zjnote/qa/ui.py`、`scripts/cdp_shot.py`），单个目录约 **17 MB / 310 文件**；一轮十道门
就是上百个。2026-11-05 实测：6 天堆到 **4 588 个目录、约 77 GB**，E: 已用 167 GB，
手工清了一次才回到 16 GB。**这些目录没有任何代码读取，只被创建。**

## 第四十八轮（P1-8 / R-01、R-02）：从"唯一回收"退成"兜底回收"

根因已修：渲染 profile 改放进程级临时目录（`chromepath.profile_root()`），每次渲染
`finally` 即删（`QA_PROFILE_KEEP=1` 才保留）。所以本模块现在只负责：

1. **旧式残留**（升级前就堆在库根 `.work/` 的 `prof-*`）——必须继续扫，否则存量永远清不掉；
2. **兜底**：万一进程被硬杀（WSL 里 Chrome 是 Windows 进程，SIGKILL 收不干净），
   `ZJNOTE_CHROME_PROFILE_ROOT` 显式指定的根下 `zjchrome-*` 由这里按天数回收。

**扫描根与渲染同源**：两边都调 `chromepath.profile_scan_roots()`，不再各写一份路径。

## 规则（用户定的）

只清 **N 天前（默认 2 天）** 的 QA 残留：

| 类别 | 形态 | 由谁产生 |
|---|---|---|
| 探针 profile | `prof-*/`、`prof-probe-*/`、`cdp-prof-*/`、`zjchrome-*/` | `render.py::_prep_profile`、`ui.py`、`cdp_shot.py` |
| 一次性截图 | `_probe_tmp.png`、`test-shot.png` | `render.py::_tmp_png`、`shot.py` |

**永不触碰**：`.work/shots/`（门禁证据，报告会引用）、`.work/env.sh`、`notes/` 下的证据副本，
以及扫描根之外的任何路径（`_inside_any` 硬拦）。

## 安全约束

1. **只删 mtime 早于 N 天的**：正在跑的门禁其 profile 是刚建的，天然免疫；
2. **限流**：每次最多 `max_items` 个、最多花 `budget_s` 秒（默认 60）；删不完下次接着删；
3. **失败只记录不抛**：GC 绝不能把门禁搞红；
4. **节流**：`maybe_sweep()` 由 `.work/.last-gc` 记录上次时间，同进程/跨进程都是每 `every_s` 秒最多一次；
5. **原生删除**：Windows 侧走 `rd /s /q`（实测 1.5 目录/秒，是 WSL 侧 `shutil.rmtree` 的 12 倍），
   失败再回退 `shutil.rmtree`。

## 旋钮（环境变量）

- `ZJ_WORK_GC_DAYS`：保留天数，默认 `2`；`0` 关闭自动回收
- `ZJ_WORK_GC_MAX_ITEMS`：单次上限，默认 `400`
- `ZJ_WORK_GC_BUDGET_S`：单次时间预算（秒），默认 `60`
- `ZJNOTE_CHROME_PROFILE_ROOT`：profile 根（与 `render._prep_profile` 同源，见 `chromepath`）
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

from . import chromepath

# 只清这些「代码自己造、自己不看」的东西
DIR_PATTERNS = chromepath.LEGACY_DIR_PATTERNS
FILE_PATTERNS = chromepath.LEGACY_FILE_PATTERNS
# 无论多旧都不许删（证据与脚本配置）
KEEP_NAMES = frozenset({"shots", "env.sh", "note_gen_start.txt", ".last-gc"})

DEFAULT_DAYS = 2.0
DEFAULT_MAX_ITEMS = 400
DEFAULT_BUDGET_S = 60.0
STAMP_NAME = ".last-gc"


# ---------------------------------------------------------------------------
# 旋钮
# ---------------------------------------------------------------------------

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def days_from_env() -> float:
    return _env_float("ZJ_WORK_GC_DAYS", DEFAULT_DAYS)


def max_items_from_env() -> int:
    return int(_env_float("ZJ_WORK_GC_MAX_ITEMS", DEFAULT_MAX_ITEMS))


def budget_from_env() -> float:
    return _env_float("ZJ_WORK_GC_BUDGET_S", DEFAULT_BUDGET_S)


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------

def work_dir(root: Path) -> Path:
    return Path(root) / ".work"


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _inside_any(path: Path, roots) -> bool:
    """路径必须落在**某个允许的扫描根**之内：越界一律不碰（硬拦）。"""
    return any(_inside(path, r) for r in roots)


def _tree_size(path: Path) -> tuple[int, int]:
    total = files = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files


def _remove(path: Path) -> None:
    """优先 Windows 原生 `rd /s /q`，失败或残留再回退 `shutil.rmtree`。"""
    if path.is_dir():
        target = str(path)
        try:
            subprocess.run(["cmd.exe", "/c", "rd", "/s", "/q", target],
                           capture_output=True, timeout=300)
        except (OSError, subprocess.SubprocessError):
            pass
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------

def candidates(work: Path, *, days: float, now: float | None = None,
               roots: list[tuple[Path, tuple[str, ...]]] | None = None
               ) -> list[tuple[Path, str]]:
    """返回 [(路径, 'dir'|'file')]，只含 mtime 早于 `days` 天前的过期项。

    `roots` 缺省取 `chromepath.profile_scan_roots(库根)`——**与 render 同一个函数**。
    旧实现只扫 `<library_root>/.work`，而 render 把 profile 写死在 `X:\\Library\\.work`：
    库根一旦不是 `X:\\Library`（副本库 `ZJNOTE_HOME=/tmp/...`、别人机器），
    profile 就落在扫不到的目录里，泄漏无界且不可回收（R-02，2026-12 实测 923 个）。
    """
    scan = list(roots) if roots is not None else chromepath.profile_scan_roots(work.parent)
    cutoff = (now or time.time()) - days * 86400
    out: list[tuple[Path, str]] = []
    seen: dict[str, Path] = {}

    for root, pats in scan:
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue
        for pat in pats:
            for p in root.glob(pat):
                if p.is_dir() and p.name not in KEEP_NAMES:
                    seen[str(p)] = p
    for pat in FILE_PATTERNS:                # 一次性截图只在库根 `.work/` 下产生
        for p in work.glob(pat):
            if p.is_file() and p.name not in KEEP_NAMES:
                seen[str(p)] = p

    roots_paths = [r for r, _ in scan]
    for key in sorted(seen):
        p = seen[key]
        try:
            if p.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        if not _inside_any(p, roots_paths):       # 硬拦：越界一律不碰
            continue
        out.append((p, "dir" if p.is_dir() else "file"))
    return out


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def sweep(root: Path, *, days: float | None = None, dry_run: bool = False,
          max_items: int | None = None, budget_s: float | None = None) -> dict:
    """清掉 `.work/` 下 `days` 天前的 QA 残留。**不抛异常**。

    返回 `{days, scanned, deleted, kept, bytes, files, elapsed_s, errors, dry_run, capped}`。
    """
    days = days_from_env() if days is None else days
    max_items = max_items_from_env() if max_items is None else max_items
    budget_s = budget_from_env() if budget_s is None else budget_s
    work = work_dir(root)
    try:
        scan = chromepath.profile_scan_roots(root)
    except OSError:
        scan = [(work, DIR_PATTERNS)]
    rep = {"days": days, "scanned": 0, "deleted": 0, "kept": 0, "bytes": 0,
           "files": 0, "elapsed_s": 0.0, "errors": [], "dry_run": dry_run,
           "capped": False, "work": str(work),
           "roots": [str(r) for r, _ in scan]}
    t0 = time.time()
    try:
        todo = candidates(work, days=days, roots=scan)
    except OSError as e:
        rep["errors"].append(f"scan: {e}")
        return rep
    roots_paths = [r for r, _ in scan]
    rep["scanned"] = len(todo)
    if max_items and len(todo) > max_items:
        todo = todo[:max_items]
        rep["capped"] = True
    for p, kind in todo:
        if budget_s and time.time() - t0 > budget_s:
            rep["capped"] = True
            break
        if not _inside_any(p, roots_paths):   # 执行前再拦一次
            rep["kept"] += 1
            continue
        try:
            b, n = (0, 1) if kind == "file" else _tree_size(p)
            if not dry_run:
                _remove(p)
                if p.exists():
                    raise OSError("删除后仍存在")
            rep["deleted"] += 1
            rep["bytes"] += b
            rep["files"] += n
        except OSError as e:
            rep["errors"].append(f"{p.name}: {e}")
    rep["kept"] = rep["scanned"] - rep["deleted"]
    rep["elapsed_s"] = round(time.time() - t0, 2)
    if not dry_run:
        _stamp(work)
    return rep


def _stamp(work: Path) -> None:
    try:
        work.mkdir(parents=True, exist_ok=True)
        (work / STAMP_NAME).touch()
    except OSError:
        pass


def maybe_sweep(root: Path, *, every_s: float = 600.0, days: float | None = None,
                max_items: int | None = None, budget_s: float | None = None) -> dict | None:
    """节流版：距上次回收不足 `every_s` 秒就什么都不做。**不抛异常**。

    挂在 `chrome_slot()` 前——凡是要开无头 Chrome 的门禁都会顺手清一批，
    于是"越迭代越胀"变成"永远只留最近 N 天"。
    """
    days = days_from_env() if days is None else days
    if days <= 0:
        return None
    work = work_dir(root)
    stamp = work / STAMP_NAME
    try:
        if time.time() - stamp.stat().st_mtime < every_s:
            return None
    except OSError:
        pass
    try:
        return sweep(root, days=days, max_items=max_items, budget_s=budget_s)
    except Exception as e:                 # 兜底：GC 永远不许把主流程搞挂
        return {"error": str(e), "deleted": 0, "bytes": 0}
