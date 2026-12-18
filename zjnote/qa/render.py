"""真渲染量测（第六轮 V5/V6/V7）：无头 Chrome 打开页面，由页内探针把数字写进 `#__probe`。

为什么不用 CDP：本机 Chrome 的调试端口常被策略挡住，`--dump-dom` + 虚拟时间预算足够稳定，
且能等到异步加载完成（历史缺陷：探针在数据就绪前就跑，永远读不到数字）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import chromepath

# 第四十八轮（P1-8 / R-13）：Chrome 可执行文件**不再写死**。解析顺序见 `chromepath`：
# `ZJNOTE_CHROME`（兼容 `ZJ_CHROME`）→ WSL 宿主常见路径 → PATH → Playwright 缓存。
# 找不到时 `chrome_ok()` 为 False 且**显式告警**，由各门把 `skipped` 计数写进报告。
PAD = 40
# 无头 Chrome 是**重资源**：多个同时跑（几个 qa 门 + 截图脚本并行）会把 WSL 拖到 100%。
# 统一走这把进程锁：同一时刻只允许一个 headless Chrome，且超过 STALE 秒视为死锁自动接管。
LOCK = Path("/tmp/zjnote-chrome.lock")
STALE = 240
LAUNCH_LOG = Path("/tmp/zjnote-chrome-launches.jsonl")
BUDGET_DEFAULT = 18000          # 虚拟时间预算：18s 足够把异步加载跑完，越小越不容易空转
# 第四十四轮 A5d **回滚记录**：曾把它提到 60s 想给"图内文字首次铺热区（~15s）"留余量，
# 结果 `--virtual-time-budget` 变大后 reader 页在 V12 探针里被 dump 成"没有可见块"
# （7 页连红）——虚拟时间预算是**整页时钟**，不是"等待墙钟"。要加预算只能加在
# 图内文字那一段（`__figTextProbe(ms)` + app.js 调用点），不能动这里。          # 虚拟时间预算：18s 足够把异步加载跑完，越小越不容易空转
# 单次 Chrome 的墙钟上限（秒）。v1.13.0 实测：2609.30914 p5（大表 + 图 + 28 块）在
# probe=2 下要 100s+ 才把探针写完，90s 会被杀掉 → 探针「无输出」假红。抬到 150s。
LAUNCH_HARD_TIMEOUT = 150

# ===== v1.13.0（O5x）：**细水长流**式验收 =====
# 用户反馈：验收脚本把 Chrome 用得过于集中，CPU 顶不住。三道闸：
#   ① **全局节拍**：两次 Chrome 启动之间强制间隔 GAP 秒（跨进程生效，锁内计时）；
#   ② **复用 profile**：不再每次新建 user-data-dir（省掉配置初始化与首次运行开销）；
#   ③ **降级参数**：单渲染进程 / 关扩展与同步 / 静音，减少常驻子进程。
# 全部可用环境变量关掉或调参：ZJ_CHROME_GAP=0 关节拍，ZJ_CHROME_PROFILE= 关复用。
GAP = float(os.environ.get("ZJ_CHROME_GAP", "2.5"))
LAST = Path("/tmp/zjnote-chrome-last")
# 复用 profile 默认**关**：v1.13.0 首次实测（2026-11-02 10:09）共享 profile 下
# 综述/历史等重视图成片失败（探针无输出、截图未生成），退回"每次新 profile"。
SHARED_PROF = os.environ.get("ZJ_CHROME_PROFILE", "")
RPL = os.environ.get("ZJ_CHROME_RPL", "")


def work_gc_hook() -> None:
    """开浏览器前的节流回收钩子（v1.21.0，§8 自动回收）。

    单独抽成函数是为了可测：`chrome_slot()` 里还有杀僵尸/节拍等副作用，
    测试只需要验证"该调的调了、异常被吞掉"。**永不抛异常。**
    """
    try:
        from . import workgc
        workgc.maybe_sweep(Path(__file__).resolve().parents[2],
                           every_s=600.0, max_items=60, budget_s=20.0)
    except Exception:
        pass


@contextmanager
def chrome_slot(what: str = ""):
    """取"无头 Chrome 独占权"：拿不到就等，等到超时就放弃（不硬闯）。

    进门之前先做一次**节流回收**（v1.21.0，§8 自动回收）：旧实现每开一次浏览器就在
    `.work/` 下新建一个 `prof-*` 目录（~17 MB）且从不删除，不回收的话 6 天能堆到 70 GB
    （2026-11-05 实测）。**第四十八轮起 profile 改放系统临时目录且渲染结束即删**
    （`chromepath` + 本模块 `finally`），GC 只剩"兜底清旧式残留"的角色；
    回收在锁外、以 `.work/.last-gc` 节流，最多每 10 分钟清一批 2 天前的旧目录；
    失败一律吞掉——回收绝不能把门禁搞红。
    """
    work_gc_hook()
    waited = 0.0
    while True:
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {what}".encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                age = time.time() - LOCK.stat().st_mtime
            except FileNotFoundError:
                continue
            if age > STALE:              # 死锁（进程被杀/崩溃）→ 接管
                try:
                    LOCK.unlink()
                except FileNotFoundError:
                    pass
                continue
            # 等锁上限 300s：一次门禁里最重的一页（p5 大表页）单次要 150s，
            # 90s 会让排在后面的探针直接抛"另一个 headless Chrome 已占用"（实测 13:28 V7 假红）。
            if waited > 300:
                raise TimeoutError(f"另一个 headless Chrome 已占用 {int(age)}s（{LOCK}）")
            time.sleep(0.5)
            waited += 0.5
    try:
        prune_chrome()
        _pace()
        with LAUNCH_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.strftime("%H:%M:%S"), "what": what}) + "\n")
        yield
    finally:
        try:
            LOCK.unlink()
        except FileNotFoundError:
            pass


PRUNE_EVERY = 600.0              # 同进程内最多每 10 分钟扫一次僵尸 Chrome
_pruned_at = 0.0


def prune_chrome(*, force: bool = False) -> int:
    """杀掉**我们自己的**残留 headless Chrome。

    为什么必须做：WSL 里 `subprocess` 超时/被杀只收掉互操作外壳，Windows 侧的 chrome.exe
    和几十个 renderer 会活下来。v1.13.0 实测：一轮验收超时后累积 **413 个** Chrome 进程，
    之后每次开页都慢到 100s+（探针成片"无输出"），CPU 也一直高位——用户反馈的
    "Chrome 占用太高"有一半是这些僵尸。启动前扫一遍，超时后再扫一遍。

    只匹配**本项目归属**的两种 profile 前缀：旧式 `…Library…prof-*`（写在库根 `.work/`）
    与第四十八轮新式 `…zjchrome-*`（系统临时目录），不碰用户自己的浏览器。
    """
    global _pruned_at
    if not force and time.time() - _pruned_at < PRUNE_EVERY:
        return 0
    _pruned_at = time.time()
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
          "Where-Object { $_.CommandLine -like '*Library*prof-*' -or "
          "$_.CommandLine -like '*zjchrome-*' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=120)
        return 1 if r.returncode == 0 else 0
    except Exception:
        return 0


def _pace() -> None:
    """全局节拍：距离上一次 Chrome 启动不足 GAP 秒就等够再放行（跨进程、锁内计时）。"""
    if GAP <= 0:
        return
    try:
        last = LAST.stat().st_mtime
    except FileNotFoundError:
        last = 0.0
    wait = last + GAP - time.time()
    if wait > 0:
        time.sleep(wait)
    try:
        LAST.touch()
    except OSError:
        pass


_OWN_SWEPT = False


def _sweep_own_legacy_once() -> int:
    """兼容旧路径：本进程第一次开渲染前，先清掉**本进程 PID** 遗留的旧式 profile。

    旧实现在库根 `.work/` 下建 `prof-<pid>-*` 且不删；同 PID 不可能被存活进程占用，
    所以按 PID 收是安全的。每个进程最多扫一次（`_OWN_SWEPT`）。
    """
    global _OWN_SWEPT
    if _OWN_SWEPT:
        return 0
    _OWN_SWEPT = True
    try:
        return chromepath.cleanup_own_legacy(Path(__file__).resolve().parents[2])
    except Exception:                       # 清理绝不影响渲染主流程
        return 0


def _prep_profile(prof: str) -> str:
    """准备 `--user-data-dir`，返回**交给 Chrome 的路径**。

    `prof` 为空 ⇒ 本次渲染独占一个新 profile（默认，最稳）：
    根目录见 `chromepath.profile_root()`（默认系统临时目录，`ZJNOTE_CHROME_PROFILE_ROOT`
    可改），`mkdtemp(prefix="zjchrome-")` 建，**调用方必须在 finally 里
    `chromepath.release_profile()` 删掉**（`QA_PROFILE_KEEP=1` 调试时保留）。

    `prof` 非空 ⇒ 复用该目录并清掉单例锁（`ZJ_CHROME_PROFILE` 老开关，默认关；
    复用的目录**不归本进程所有**，不会被删）。

    第四十八轮 R-01/R-02 的修法要点：① 不再写死 `X:\\Library\\.work`；② 不再"只建不删"。
    历史：这两个问题让 `.work/prof-*` 堆到 923 个 / ≈12.8 GB（2026-12 实测）。
    """
    _sweep_own_legacy_once()
    if not prof:
        return chromepath.to_chrome_path(chromepath.new_profile())
    local = chromepath.to_local_path(prof)
    try:
        local.mkdir(parents=True, exist_ok=True)
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"):
            (local / name).unlink(missing_ok=True)
    except OSError:
        pass
    return chromepath.to_chrome_path(local)


def _finish_profile(prof: str) -> None:
    """渲染结束回收 profile（只删本进程新建的；复用目录与 `QA_PROFILE_KEEP=1` 都保留）。"""
    try:
        chromepath.release_profile(prof)
    except Exception:                       # 回收失败不影响渲染结果
        pass


def _base_args() -> list[str]:
    """Chrome 公共启动参数（探针与截图共用）。"""
    args = [chromepath.chrome_bin() or "chrome", "--headless=new", "--disable-gpu",
            "--hide-scrollbars", "--no-first-run",
            "--no-default-browser-check", "--disable-component-update",
            "--disable-dev-shm-usage", "--disable-background-networking",
            "--disable-extensions", "--disable-sync", "--mute-audio",
            "--force-device-scale-factor=1"]
    if RPL:                       # 默认不限渲染进程数（限 1 会压垮 PDF.js/综述这类重页）
        args.append(f"--renderer-process-limit={RPL}")
    return args


def chrome_ok() -> bool:
    """本机能否真渲染。False 时**显式告警**（门禁侧必须把 skipped 计数写进报告）。"""
    ok = chromepath.chrome_ok()
    if not ok:
        chromepath.warn_missing("qa render")
    return ok


def server_ok(port: int = 8788) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _tmp_png() -> str:
    """探针顺带丢弃的截图路径（Chrome 侧路径）。

    第四十八轮：原来算了个 `/tmp/...` 死变量却返回写死的 `X:\\Library\\.work\\_probe_tmp.png`；
    改为从库根派生再换算，换库根/换机器时不再指错盘。
    """
    root = Path(__file__).resolve().parents[2]
    return chromepath.to_chrome_path(root / ".work" / "_probe_tmp.png")


def shot(hash_url: str, *, port: int = 8788, width: int = 1600, height: int = 1200,
         shot_path: str, budget: int = 45000, tries: int = 2) -> dict:
    """**只截图、不量测**（O32 的解法）。

    为什么不能和探针同一次 Chrome 跑：探针里 V5/V6/V12 会跑几十轮同步量测 + 滚动，
    `--virtual-time-budget` 到点时合成器还停在首帧 → 截出来几乎空白（实测 ink 0.008，
    同页面无探针时 0.081）。所以视觉证据一律走这条"纯截图"路径。
    预算默认 45s：单栏论文 `2610.02240` 的 PDF 要 35s+ 才完成"取回 + 解析 + 画布绘制"，
    12s/30s 时左窗格是全白的（实测 left-ink 0.008 vs 40s 后 0.089）——这正是 O32 的第二层原因。
    """
    # Windows 路径 → 本地路径（Chrome 写 E:\Library\…，Python 这边要换成 <repo>/…）
    _root = Path(__file__).resolve().parents[2]
    p_ok = Path(str(shot_path).replace("X:\\Library", str(_root)).replace("\\", "/"))
    for _ in range(tries):
        try:
            p_ok.unlink(missing_ok=True)
        except OSError:
            pass
        prof = _prep_profile(SHARED_PROF)
        cmd = [*_base_args(), f"--user-data-dir={prof}",
               f"--window-size={width},{height}", f"--virtual-time-budget={budget}",
               f"--screenshot={shot_path}", f"http://127.0.0.1:{port}/{hash_url}"]
        try:
            with chrome_slot(what="shot:" + hash_url[:32]):
                subprocess.run(cmd, capture_output=True, text=True, timeout=LAUNCH_HARD_TIMEOUT)
        except TimeoutError as e:
            return {"error": str(e)}
        except subprocess.TimeoutExpired:
            prune_chrome(force=True)
            continue
        finally:
            _finish_profile(prof)       # R-01：渲染一结束就删 profile，不再等 2 天 GC
        if p_ok.exists() and p_ok.stat().st_size > 20_000:
            return {"png": str(p_ok), "bytes": p_ok.stat().st_size}
        time.sleep(0.8)
    return {"error": "截图未生成或过小", "png": str(p_ok)}


def probe(hash_url: str, *, port: int = 8788, budget: int = BUDGET_DEFAULT,
          tries: int = 2, width: int = 1600, height: int = 1200,
          shot_path: str | None = None) -> dict:
    """打开 `http://127.0.0.1:<port>/<hash_url>`，返回页内探针 JSON。

    所有 headless Chrome 调用都必须经过这里（内部持 `chrome_slot` 进程锁），
    避免多个门禁/截图脚本并发把机器拖死。
    """
    for _ in range(tries):
        prof = _prep_profile(SHARED_PROF)
        cmd = [*_base_args(), f"--user-data-dir={prof}",
               f"--window-size={width},{height}", f"--virtual-time-budget={budget}",
               # 关键：`--dump-dom` 单独用时 headless 会用 800×600 默认视口（--window-size 不生效），
               # 探针里的 getBoundingClientRect 全按 800 宽算 → 与真截图对不上（W3 曾因此整片误判）。
               # 同时给 --screenshot（丢弃产物）强制按 window-size 布局。
               f"--screenshot={shot_path or _tmp_png()}", "--dump-dom",
               f"http://127.0.0.1:{port}/{hash_url}"]
        try:
            with chrome_slot(what=hash_url[:40]):
                p = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=LAUNCH_HARD_TIMEOUT)
        except TimeoutError as e:
            return {"error": str(e)}
        except subprocess.TimeoutExpired:
            prune_chrome(force=True)
            time.sleep(1.5)
            continue
        finally:
            _finish_profile(prof)       # R-01：渲染一结束就删 profile，不再等 2 天 GC
        m = re.search(r'<div id="__probe"[^>]*>(.*?)</div>', p.stdout or "", re.S)
        if m and m.group(1).strip():
            try:
                out = json.loads(m.group(1).strip())
                out["_viewport"] = {"w": width, "h": height}
                return out
            except Exception:
                return {"error": "探针输出不是 JSON", "raw": m.group(1)[:200]}
        time.sleep(1.0)
    return {"error": "探针无输出（页面未就绪或脚本报错）"}


def reader(doc_id: str, page: int, *, port: int = 8788, budget: int = 24000,
           tries: int = 3) -> dict:
    """阅读器探针。

    v1.13.0：**预算 24s / 重试 3 次**（原来是 18s / 2 次）。重页面（表格 + 矢量图 +
    自动翻译）在冷启动时偶发"探针无输出"，qa reader 因此假红过两次（直接 dump DOM 却正常）。
    """
    q = doc_id.replace("/", "%2F")
    res = probe(f"#reader?doc={q}&page={page}&probe=2", port=port,
                budget=budget, tries=tries)
    res.setdefault("target", f"{doc_id} p{page}")
    return res


def survey(*, port: int = 8788) -> dict:
    res = probe("#survey?probe=2", port=port)
    res.setdefault("target", "survey")
    return res


def settings_view(*, port: int = 8788) -> dict:
    res = probe("#settings?probe=2", port=port)
    res.setdefault("target", "settings")
    return res
