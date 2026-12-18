"""Chrome 可执行文件 / profile 目录的**唯一解析处**（第四十八轮 P1-8，R-01/R-02/R-13）。

## 为什么单独一个模块

修 R-01/R-02 之前，两件事各写一份、互不知情：

* `zjnote/qa/render.py::_prep_profile` 把 profile 写死成 `X:\\Library\\.work\\prof-...`；
* `zjnote/qa/workgc.py::candidates` 只扫 `<library_root>/.work`。

于是换库根（副本库 `ZJNOTE_HOME=/tmp/...`、别人机器）时，profile 落在 GC 扫不到的地方，
**泄漏无界且不可回收**（2026-12 实测 923 个 / ≈12.8 GB）。根治办法不是"再写一次路径"，
而是让**写与扫取同一个函数**：渲染从这里取 profile 根，GC 从这里取扫描根。

## 规则

1. **profile 默认放进程级临时目录**（`tempfile.gettempdir()`，每个渲染 `mkdtemp(prefix="zjchrome-")`），
   由调用方在 `finally` 里删；`ZJNOTE_CHROME_PROFILE_ROOT` 可指定别的根（例如希望被 GC 兜底时）；
2. **旧 profile（`prof-*` / `prof-probe-*` / `cdp-prof-*`）只在库根 `.work/` 下**，GC 必须继续扫，
   否则升级前排队的存量再也清不掉（兼容性要求）；
3. **Chrome 可执行路径**：`ZJNOTE_CHROME`（兼容旧提案的 `ZJ_CHROME`）→ 常见路径（WSL 宿主 Chrome/Edge、
   `PATH` 里的 chromium/google-chrome/microsoft-edge）→ Playwright 缓存。找不到时**一次性显式告警**
   （`chrome_ok()` 为 False 的门必须把 `skipped` 计数打进报告，不许静默通过）；
4. **Windows 侧 Chrome 只能吃 Windows 路径**：WSL 里 `/tmp/zjchrome-xxx` 要转成
   `\\\\wsl.localhost\\<distro>\\tmp\\zjchrome-xxx`（实测可用），`/mnt/<drive>/...` 转成 `<DRIVE>:\\...`。
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

# 本次渲染新建的 profile 前缀（`tempfile.mkdtemp(prefix=...)`）
PROFILE_PREFIX = "zjchrome-"
# 旧实现写在库根 `.work/` 下的三种目录名（GC 兼容扫描用）
LEGACY_DIR_PATTERNS = ("prof-*", "prof-probe-*", "cdp-prof-*")
# 旧实现留在 `.work/` 的一次性截图
LEGACY_FILE_PATTERNS = ("_probe_tmp.png", "test-shot.png")

PROFILE_ROOT_ENV = "ZJNOTE_CHROME_PROFILE_ROOT"
PROFILE_KEEP_ENV = "QA_PROFILE_KEEP"
CHROME_ENV = ("ZJNOTE_CHROME", "ZJ_CHROME")

# 有 `.exe` 的候选只按"存在"判断；`PATH` 里的候选由 `shutil.which` 判断，这里统一用 `is_file`
_WIN_COMMON = (
    "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
    "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe",
)
_PATH_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
               "microsoft-edge", "microsoft-edge-stable", "chrome")

_LOCK = threading.Lock()
_OWNED: dict[str, Path] = {}          # chrome 路径 → 本地路径（本进程创建的 profile）
_MISSING_WARNED = False
_LAST_REASON = ""


# ---------------------------------------------------------------------------
# Chrome 可执行文件
# ---------------------------------------------------------------------------

def _playwright_bins() -> list[str]:
    """Playwright 缓存里的 Chromium（没有系统 Chrome 的机器上也能真渲染）。"""
    roots: list[Path] = []
    v = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if v:
        roots.append(Path(v))
    roots.append(Path.home() / ".cache" / "ms-playwright")
    roots.append(Path(__file__).resolve().parents[2] / ".pw-browsers")
    out: list[str] = []
    for root in roots:
        try:
            for d in sorted(root.glob("chromium-*")):
                for rel in ("chrome-linux/chrome", "chrome-linux64/chrome", "chrome-win/chrome.exe"):
                    p = d / rel
                    if p.is_file():
                        out.append(str(p))
        except OSError:
            continue
    return out


def search_paths() -> list[str]:
    """按优先级列出所有候选（去重、保序）；供告警与排障显示。"""
    out: list[str] = []
    for name in CHROME_ENV:
        v = os.environ.get(name, "").strip()
        if v:
            out.append(v)
    out.extend(_WIN_COMMON)
    for name in _PATH_NAMES:
        p = shutil.which(name)
        if p:
            out.append(p)
    out.extend(_playwright_bins())
    seen: set[str] = set()
    uniq = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def chrome_bin() -> str | None:
    """返回第一个**存在**的 Chrome/Chromium 可执行文件；没有则 None。

    不缓存：环境变量在进程内改动（测试、门禁切机器）要能立刻生效，代价只是几次 `is_file`。
    """
    global _LAST_REASON
    for p in search_paths():
        if Path(p).is_file():
            _LAST_REASON = ""
            return p
    _LAST_REASON = _build_missing_reason()
    return None


def _build_missing_reason() -> str:
    tried = search_paths()
    shown = "\n  - ".join(tried[:12])
    more = "" if len(tried) <= 12 else f"\n  …（共 {len(tried)} 个候选）"
    return (f"未找到可用的 Chrome/Chromium 可执行文件。已按顺序搜索：\n  - {shown}{more}\n"
            f"修法：export {CHROME_ENV[0]}=<chrome 可执行文件绝对路径>"
            f"（旧名 {CHROME_ENV[1]} 仍兼容）")


def chrome_ok() -> bool:
    return chrome_bin() is not None


def missing_reason() -> str:
    return _LAST_REASON or _build_missing_reason()


def warn_missing(what: str = "") -> None:
    """**一次性**显式告警：不允许"没有 Chrome 就静默绿"。

    门禁侧仍由各门自己决定 `skipped` 怎么计数（例如 `reader_gate` 默认判红、
    `--allow-skip-render` 才放行），这里只负责让原因出现在 stderr 上。
    """
    global _MISSING_WARNED
    if _MISSING_WARNED:
        return
    _MISSING_WARNED = True
    tag = f"[chrome] ⚠ {what}：" if what else "[chrome] ⚠ "
    print(f"{tag}真渲染门将记为 skipped（不是 pass）。\n{missing_reason()}", file=sys.stderr, flush=True)


def _chrome_is_windows() -> bool:
    """当前解析到的 Chrome 是不是 Windows 侧可执行文件（WSL 里的 `/mnt/c/...`）。"""
    b = chrome_bin() or ""
    return b.startswith("/mnt/") or b.lower().endswith(".exe")


# ---------------------------------------------------------------------------
# 路径换算（WSL ↔ Windows）
# ---------------------------------------------------------------------------

def to_chrome_path(local) -> str:
    """本地路径 → 交给 Chrome 的路径（Windows 侧 Chrome 在 WSL 里需要换算）。"""
    s = str(local)
    if not _chrome_is_windows():
        return s
    m = re.match(r"^/mnt/([A-Za-z])/(.*)$", s)
    if m:
        return f"{m.group(1).upper()}:\\{m.group(2).replace('/', chr(92))}"
    try:
        r = subprocess.run(["wslpath", "-w", s], capture_output=True, text=True, timeout=15)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return s


def to_local_path(p) -> Path:
    """Chrome 路径 → WSL 本地路径（`X:\\Library\\x`、`\\\\wsl.localhost\\Ubuntu\\tmp\\x` 都认）。"""
    s = str(p)
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", s)
    if m:
        return Path(f"/mnt/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}")
    m = re.match(r"^\\\\wsl(?:\.localhost|\$)\\[^\\]+\\(.*)$", s)
    if m:
        return Path("/" + m.group(1).replace("\\", "/"))
    return Path(s)


# ---------------------------------------------------------------------------
# profile 目录
# ---------------------------------------------------------------------------

def profile_root() -> Path:
    """profile 根目录。

    `ZJNOTE_CHROME_PROFILE_ROOT` 优先；否则用进程级临时目录（**不再写死 `X:\\Library\\.work`**）。
    """
    v = os.environ.get(PROFILE_ROOT_ENV, "").strip()
    if v:
        return Path(v)
    return Path(tempfile.gettempdir())


def _is_explicit_root() -> bool:
    return bool(os.environ.get(PROFILE_ROOT_ENV, "").strip())


def profile_keep() -> bool:
    """`QA_PROFILE_KEEP=1`：调试时保留 profile（打印路径），退出后手动删。"""
    return os.environ.get(PROFILE_KEEP_ENV, "").strip() not in ("", "0", "false", "False")


def new_profile() -> Path:
    """新建一个本次渲染独占的 profile 目录（本地路径），登记为"本进程拥有"。"""
    root = profile_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    p = Path(tempfile.mkdtemp(prefix=PROFILE_PREFIX, dir=str(root)))
    with _LOCK:
        _OWNED[to_chrome_path(p)] = p
    return p


def release_profile(chrome_path) -> bool:
    """删掉本进程创建、且不再使用的 profile（`QA_PROFILE_KEEP=1` 时保留并打印路径）。

    只删**本进程登记过**的目录：别人/别的进程的 profile 一律不碰。
    返回是否真的删了。
    """
    key = str(chrome_path)
    with _LOCK:
        local = _OWNED.pop(key, None)
    if local is None:
        return False
    if profile_keep():
        print(f"[chrome] {PROFILE_KEEP_ENV}=1：保留 profile {local}", file=sys.stderr, flush=True)
        return False
    shutil.rmtree(local, ignore_errors=True)
    return True


def _release_all() -> None:
    with _LOCK:
        keys = list(_OWNED)
    for k in keys:
        release_profile(k)


atexit.register(_release_all)


def cleanup_own_legacy(root) -> int:
    """清掉**本进程 PID 归属**的旧式 profile（`<root>/.work/prof-<pid>-*`）。

    旧实现把 profile 写进库根 `.work/`，进程崩溃/被杀时来不及删；同 PID 不可能被别的
    存活进程占用（PID 唯一），所以只按自己的 PID 收，绝不碰别人的目录。
    """
    n = 0
    legacy = Path(root) / ".work"
    try:
        for p in legacy.glob(f"prof-{os.getpid()}-*"):
            shutil.rmtree(p, ignore_errors=True)
            n += 1
    except OSError:
        pass
    return n


def profile_scan_roots(root) -> list[tuple[Path, tuple[str, ...]]]:
    """GC 该去哪扫 profile：`[(扫描根, 目录名模式)]`。

    * 库根 `.work/`：**旧式** `prof-*` 等 + 万一有人把新根指到这里产生的 `zjchrome-*`；
    * 显式指定的 `ZJNOTE_CHROME_PROFILE_ROOT`：只扫 `zjchrome-*`（新式，进程被杀时的兜底）。
      默认的系统临时目录**不扫**——那会把无关的临时目录卷进来，而且新式 profile 由渲染
      `finally` + `atexit` 自清，漏的只会留到系统 tmp 清理。
    """
    root = Path(root)
    legacy = root / ".work"
    out: list[tuple[Path, tuple[str, ...]]] = [
        (legacy, LEGACY_DIR_PATTERNS + (PROFILE_PREFIX + "*",)),
    ]
    pr = profile_root()
    try:
        same = pr.resolve() == legacy.resolve()
    except OSError:
        same = False
    if not same and _is_explicit_root():
        out.append((pr, (PROFILE_PREFIX + "*",)))
    return out
