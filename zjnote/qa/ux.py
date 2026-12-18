"""G-UX 门（R50-B1-07）：**用户可感知等待预算**，三档 pass / fail / skip（skip 必须点名）。

为什么单开一门：B1-03 把导入从"等响应再关窗"改成"点击即关窗"，但这个承诺只在
**服务端忙时**才有价值 —— 旧实现等 `POST /api/v1/import` 响应，写锁一占就是 9–60 s。
本门用真浏览器在"请求在途挂住"的条件下量"点击 → `#import-mask` 隐藏"的真实毫秒数；
再用 `r50_startup_evidence.py` 的同口径（`create_app()` 启动段耗时）量启动预算。

判据（预算写死在常量里，只许更严、不许放宽）：

  A. 忙时提交：注入 6000 ms 在途延迟（等价服务端持写锁/慢任务：请求挂住不回）时，
     点「开始导入」→ `#import-mask` 隐藏 **≤1000 ms**；且
       · 点击后确实有 `/api/v1/import*` 请求发出（否则"没等响应"不可证）；
       · 每个请求发起瞬间 mask 都已隐藏；
       · 关窗瞬间仍有在途请求（证明没等响应）。
  B. 启动预算（/tmp 临时库，绝不碰真库）：空闲时 `create_app()` 启动段 **≤3 s**；
     另一进程持 SQLite 写锁（= 导入长事务在跑）时 **≤5 s**。

三档：全部 check 通过 = pass；任一 check 失败 = fail（rc=1）；缺 Chrome/Playwright 或
服务不可达/版本不符 = skip（rc=3，`skip_reason` 逐项点名，且**不写 pass 证据**）。
启动预算不依赖浏览器/服务，skip 时也会跑并把结果放进 `checks` 作信息证据（不算通过）。

自测入口（不影响 `qa accept`）：
  python3 -m zjnote.qa.ux                     # 跑一遍，stdout 是纯 JSON
  ZJNOTE_SERVICE_BASE=http://127.0.0.1:8890 python3 -m zjnote.qa.ux
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
PYLIBS = ROOT / ".pylibs"
BASE_DEFAULT = os.environ.get("ZJNOTE_SERVICE_BASE", "http://127.0.0.1:8788")

# ---- 预算（任务书钉死）----
BUSY_CLOSE_BUDGET_MS = 1000.0        # 忙时：点击 → 关窗 ≤1 s
IDLE_READY_BUDGET_S = 3.0            # 空闲启动段 ≤3 s（r50_startup_evidence 同口径）
BUSY_READY_BUDGET_S = 5.0            # 写锁（导入长事务）下启动段 ≤5 s
# 注入的"忙"：6000 ms 在途延迟，远大于 1 s 预算 —— 只要实现还在等响应，close_ms 必 >1 s。
BUSY_INJECT_LATENCY_MS = 6000
IDLE_RUNS = 3                        # 空闲启动跑 3 次取中位（抗抖动，仍比"取最小值"严）
FAKE_ARXIV = "2505.99999"            # 只读预检用的假号（不在库）

# ---- 启动预算测量子进程：r50_startup_evidence.py 的同口径（create_app 启动段耗时）----
_STARTUP_CODE = r"""
import json, os, sys, time
from pathlib import Path
lib = Path(sys.argv[1]); lib.mkdir(parents=True, exist_ok=True)
cfg = lib / "zjnote.json"
if not cfg.is_file():
    cfg.write_text('{"providers": {}, "routes": {}}', encoding="utf-8")
os.environ["ZJNOTE_HOME"] = str(lib)
os.environ["ZJNOTE_DATA_DIR"] = str(lib / "data")
from zjnote.config import load_settings
from zjnote.core import store
s = load_settings(lib)
conn = store.connect(s)
store.migrate(s, conn)
conn.close()
mode = sys.argv[2]
lock = None
if mode == "busy":
    import sqlite3
    # 另一进程/连接持写锁 = 导入长事务正在写库（与 r50_startup_evidence::_hold_write_lock 同法）
    lock = sqlite3.connect(str(s.db_path), timeout=5.0, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    lock.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('r50-ux-lock','1')")
out = {"mode": mode}
from zjnote.api.app import create_app
t0 = time.time()
try:
    app = create_app(s)
    out["create_app_s"] = round(time.time() - t0, 3)
    try:
        from fastapi.testclient import TestClient
        t1 = time.time()
        with TestClient(app) as cli:
            r = cli.get("/api/v1/health")
            out["health_ok"] = r.status_code == 200
        out["health_first_ms"] = round((time.time() - t1) * 1000, 1)
    except Exception as e:                                     # noqa: BLE001
        out["health_error"] = "%s: %s" % (type(e).__name__, e)
finally:
    if lock is not None:
        try:
            lock.execute("ROLLBACK")
            lock.close()
        except Exception:                                      # noqa: BLE001
            pass
out["load1"] = open("/proc/loadavg").read().split()[0]
print("RESULT " + json.dumps(out, ensure_ascii=False))
sys.exit(0)
"""

# ---- 浏览器内探针：关窗时刻 + 每个请求发起瞬间 mask 是否已隐藏 ----
_INSTALL_JS = r"""() => {
  window.__ux = {calls: [], hiddenAt: null, clickAt: null, pending: 0};
  const orig = window.fetch;
  window.fetch = function(...a) {
    const url = typeof a[0] === "string" ? a[0] : ((a[0] && a[0].url) || "");
    const m = document.querySelector("#import-mask");
    window.__ux.calls.push({url: String(url), at: performance.now(),
                            maskHidden: m ? !!m.hidden : null});
    window.__ux.pending += 1;
    return orig.apply(this, a).finally(() => { window.__ux.pending -= 1; });
  };
  const m = document.querySelector("#import-mask");
  let proto = m && Object.getPrototypeOf(m), desc = null;
  while (proto && !(desc = Object.getOwnPropertyDescriptor(proto, "hidden"))) {
    proto = Object.getPrototypeOf(proto);
  }
  if (!m || !desc) throw new Error("G-UX 探针：#import-mask 或其 hidden 属性不可用");
  Object.defineProperty(m, "hidden", {
    configurable: true,
    get() { return desc.get.call(m); },
    set(v) { if (v) window.__ux.hiddenAt = performance.now(); desc.set.call(m, v); },
  });
  return true;
}"""

_OPEN_JS = r"""() => {
  const b = document.querySelector("#p-import");
  if (!b) return false;
  b.click();
  const m = document.querySelector("#import-mask");
  return !!(m && !m.hidden);
}"""

_FILL_JS = r"""(ax) => {
  const i = document.querySelector("#imp-arxiv");
  if (!i) throw new Error("#imp-arxiv 不存在");
  i.value = ax;
  i.dispatchEvent(new Event("input", {bubbles: true}));
  return true;
}"""

_CLICK_JS = r"""() => {
  const b = document.querySelector("#import-mask [data-x=ok]");
  if (!b) throw new Error("#import-mask [data-x=ok] 不存在");
  const st = window.__ux;
  st.clickAt = performance.now();
  b.click();
  const m = document.querySelector("#import-mask");
  return {hidden: !!(m && m.hidden), clickAt: st.clickAt, hiddenAt: st.hiddenAt,
          pendingAtSync: st.pending,
          toast: (document.getElementById("toast") || {}).textContent || ""};
}"""

_STATE_JS = r"""() => {
  const st = window.__ux;
  const m = document.querySelector("#import-mask");
  return {hidden: !!(m && m.hidden), clickAt: st.clickAt, hiddenAt: st.hiddenAt,
          calls: st.calls.map(c => ({url: c.url, at: c.at, maskHidden: c.maskHidden})),
          pending: st.pending,
          toast: (document.getElementById("toast") || {}).textContent || ""};
}"""


# ---------------------------------------------------------------------------
# 纯判定函数（单测直接覆盖；测量代码只负责喂数据）
# ---------------------------------------------------------------------------

def judge_startup(idle: list[dict], busy: dict) -> list[dict]:
    """启动预算判定：空闲中位 ≤3 s、写锁下 ≤5 s（口径 = `create_app()` 启动段耗时）。"""
    checks: list[dict] = []
    vals = [r.get("create_app_s") for r in idle if r.get("ok") and r.get("create_app_s") is not None]
    bad = [r for r in idle if not r.get("ok")]
    if len(vals) < IDLE_RUNS:
        checks.append({
            "name": "idle_startup_budget", "ok": False,
            "detail": (f"空闲启动只成功 {len(vals)}/{IDLE_RUNS} 次（失败："
                       f"{[str(r.get('error'))[:120] for r in bad][:2]}）——量不到就不许判绿")})
    else:
        med = round(float(statistics.median(vals)), 3)
        health_ok = all(bool(r.get("health_ok")) for r in idle if r.get("ok"))
        ok = med <= IDLE_READY_BUDGET_S and health_ok
        checks.append({
            "name": "idle_startup_budget", "ok": bool(ok),
            "detail": (f"空闲启动就绪（create_app 启动段）中位 {med}s（预算 ≤{IDLE_READY_BUDGET_S:g}s；"
                       f"3 次={[round(float(v), 3) for v in vals]}；health_ok={health_ok}）")})
    ready = busy.get("create_app_s") if busy.get("ok") else None
    if not busy.get("ok"):
        checks.append({"name": "busy_startup_budget", "ok": False,
                       "detail": f"写锁下启动测量失败：{str(busy.get('error'))[:200]}"})
    else:
        ok = ready is not None and float(ready) <= BUSY_READY_BUDGET_S and bool(busy.get("health_ok"))
        checks.append({
            "name": "busy_startup_budget", "ok": bool(ok),
            "detail": (f"写锁（导入长事务在跑）下启动就绪 {ready}s"
                       f"（预算 ≤{BUSY_READY_BUDGET_S:g}s；health_ok={busy.get('health_ok')}；"
                       f"load1={busy.get('load1')}）")})
    return checks


def judge_busy_close(m: dict) -> list[dict]:
    """忙时提交判定：关窗 ≤1 s，且"没等响应"必须可证（不是"没发请求"）。"""
    checks: list[dict] = []
    close = m.get("close_ms")
    checks.append({
        "name": "close_within_1s", "ok": close is not None and float(close) <= BUSY_CLOSE_BUDGET_MS,
        "detail": (f"忙时点击「开始导入」→ #import-mask 隐藏 {close} ms"
                   f"（预算 ≤{BUSY_CLOSE_BUDGET_MS:g} ms；注入在途延迟 {m.get('injected_latency_ms')} ms，"
                   f"忙时模式={m.get('busy_mode')}）")})
    n = int(m.get("requests_after_click") or 0)
    checks.append({
        "name": "request_issued_after_click", "ok": n >= 1,
        "detail": (f"点击后发出 {n} 个 /api/v1/import* 请求（≥1 才有意义："
                   f"旧实现在这里等响应，新实现关窗后后台发）")})
    vis = m.get("requests_with_mask_visible")
    checks.append({
        "name": "mask_hidden_before_every_request", "ok": (vis == 0 and n >= 1),
        "detail": f"mask 仍可见时发起的请求数 {vis}（必须 0）"})
    closed_soon = m.get("hidden_after_300ms")
    checks.append({
        "name": "mask_hidden_after_300ms", "ok": bool(closed_soon),
        "detail": (f"关窗后 300 ms 复查 #import-mask.hidden={closed_soon}"
                   f"（必须 true：窗口要在预算窗口内真的消失，不是'永远不关'）")})
    pend = m.get("pending_at_sync")
    checks.append({
        "name": "closed_with_request_inflight", "ok": pend is not None and int(pend) >= 1,
        "detail": f"关窗瞬间在途请求 {pend} 个（≥1 才证明关窗发生在响应之前）"})
    checks.append({
        "name": "did_not_wait_for_response", "ok": bool(m.get("not_waiting_for_response")),
        "detail": str(m.get("not_waiting_detail") or "")})
    return checks


# ---------------------------------------------------------------------------
# 测量
# ---------------------------------------------------------------------------

def _clean_env() -> dict:
    """子进程环境：清掉一切 ZJNOTE_*（免得把宿主真库带进去），带 PYTHONPATH 兜底。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ZJNOTE_")}
    env["PYTHONPATH"] = f"{PYLIBS}{os.pathsep}{ROOT}"
    env["ZJNOTE_NO_BROWSER"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def startup_budget(*, timeout_s: float = 180.0) -> tuple[list[dict], dict]:
    """量启动预算：空闲 3 次 + 写锁 1 次（全部 /tmp 临时库，绝不碰真库）。"""
    idle: list[dict] = []
    for i in range(IDLE_RUNS):
        idle.append(_startup_child("idle", timeout_s=timeout_s, label=f"idle{i + 1}"))
    busy = _startup_child("busy", timeout_s=timeout_s, label="busy")
    return idle, busy


def _startup_child(mode: str, *, timeout_s: float, label: str) -> dict:
    home = Path(tempfile.mkdtemp(prefix=f"zjnote-ux-{label}-"))
    lib = home / "lib"
    env = _clean_env()
    env.update({"ZJNOTE_HOME": str(lib), "ZJNOTE_DATA_DIR": str(lib / "data")})
    try:
        p = subprocess.run([PY, "-c", _STARTUP_CODE, str(lib), mode],
                           cwd=str(ROOT), env=env, capture_output=True, text=True,
                           timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return {"ok": False, "mode": mode, "label": label,
                "error": f"启动测量超时（>{timeout_s:g}s）"}
    except Exception as e:                                     # noqa: BLE001
        return {"ok": False, "mode": mode, "label": label,
                "error": f"{type(e).__name__}: {e}"}
    finally:
        shutil.rmtree(home, ignore_errors=True)
    res = None
    for line in (p.stdout or "").splitlines():
        if line.startswith("RESULT "):
            try:
                res = json.loads(line[len("RESULT "):])
            except Exception:                                  # noqa: BLE001
                res = None
    if p.returncode != 0 or res is None:
        return {"ok": False, "mode": mode, "label": label, "rc": p.returncode,
                "error": ((p.stdout or "")[-400:] + (p.stderr or "")[-1200:]).strip()}
    res["ok"] = True
    res["label"] = label
    return res


def _apply_chromium_libs(settings) -> str:
    """复用 G-BROWSER 的 syslibs 自举（`data/vendor/syslibs`），返回失败提示（无则不空）。"""
    ld, err = "", ""
    try:
        from zjnote.qa import browser as _browser_mod
        if settings is not None:
            ld, err = _browser_mod._ensure_libs(settings)
    except Exception as e:                                     # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    if not ld:
        cand = ROOT / "data" / "vendor" / "syslibs"
        if cand.is_dir() and any(cand.glob("libnspr4.so*")):
            ld = str(cand)
    if ld:
        prev = os.environ.get("LD_LIBRARY_PATH") or ""
        os.environ["LD_LIBRARY_PATH"] = ld + (":" + prev if prev else "")
    return err


def _playwright_problem(settings) -> str | None:
    """返回命名问题（无则 None）。**真的起一次 chromium**：导入成功不等于能起。"""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:                                     # noqa: BLE001
        return f"无 Playwright（{type(e).__name__}: {e}）"
    _apply_chromium_libs(settings)
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            b.close()
    except Exception as e:                                     # noqa: BLE001
        note = ""
        try:
            from zjnote.qa import chromepath as _cp
            note = f"；系统 Chrome：{'可用' if _cp.chrome_ok() else _cp.missing_reason()}"
        except Exception:                                      # noqa: BLE001
            pass
        return (f"无可用 Chrome/Chromium（Playwright chromium 起不来："
                f"{type(e).__name__}: {e}{note}）")
    return None


def _service_problem(base: str) -> str | None:
    """服务不可达 / 版本不符 → 命名问题（与 G-BROWSER 的 H4 口径一致）。"""
    try:
        with urllib.request.urlopen(base + "/api/v1/health", timeout=8) as r:
            h = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:                                     # noqa: BLE001
        return f"服务不可达 {base}（{type(e).__name__}: {e}）"
    import zjnote
    want = str(getattr(zjnote, "__version__", "") or "")
    got = str((h or {}).get("version") or "")
    if not got:
        return f"运行实例 health 未给 version（{base}），无法证明量测对象是当前代码"
    if got != want:
        return f"运行实例版本 {got!r} != 当前代码版本 {want!r}（{base}），拒绝对旧 daemon 量测"
    return None


def measure_busy_close(base: str, settings=None) -> dict:
    """真浏览器量"忙时点击 → 关窗"：注入在途延迟，关窗时刻与请求发起时刻同钟比较。"""
    from playwright.sync_api import sync_playwright

    _apply_chromium_libs(settings)
    base = base.rstrip("/")
    out: dict = {"base": base, "injected_latency_ms": BUSY_INJECT_LATENCY_MS,
                 "close_ms": None, "busy_mode": ""}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
        page = ctx.new_page()
        try:
            page.goto(f"{base}/#papers", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_selector("#p-import", state="attached", timeout=30000)
            page.wait_for_selector("#import-mask", state="attached", timeout=10000)
            page.wait_for_timeout(1500)          # 等 papers.js（module）装好导入入口
            page.evaluate(_INSTALL_JS)
            if not page.evaluate(_OPEN_JS):
                raise RuntimeError("导入弹窗打不开（#p-import / #import-mask 缺失或不可见）")
            page.evaluate(_FILL_JS, FAKE_ARXIV)
            page.wait_for_function(
                "() => { const b = document.querySelector('#import-mask [data-x=ok]');"
                " return !!b && !b.disabled; }", timeout=10000)
            # **注入"忙"**：CDP 网络延迟 6 s（等价服务端持写锁/慢任务：请求挂住不回）。
            # 若 CDP 不可用则退化为 route 延迟（同样让请求在途挂住）。
            busy_mode = "cdp_latency"
            try:
                cdp = ctx.new_cdp_session(page)
                cdp.send("Network.enable")
                cdp.send("Network.emulateNetworkConditions", {
                    "offline": False, "latency": BUSY_INJECT_LATENCY_MS,
                    "downloadThroughput": -1, "uploadThroughput": -1})
            except Exception:                                  # noqa: BLE001
                busy_mode = "route_delay"

                def _slow(route):
                    time.sleep(BUSY_INJECT_LATENCY_MS / 1000.0)
                    route.continue_()

                page.route("**/api/v1/import/**", _slow)
            out["busy_mode"] = busy_mode
            click = page.evaluate(_CLICK_JS)
            page.wait_for_timeout(300)
            st = page.evaluate(_STATE_JS)
            hid, clk = click.get("hiddenAt"), click.get("clickAt")
            close_ms = (round(float(hid) - float(clk), 2)
                        if hid is not None and clk is not None else None)
            after = [x for x in (st.get("calls") or [])
                     if float(x.get("at") or 0) >= float(clk or 0)
                     and "/api/v1/import" in str(x.get("url"))]
            out.update({
                "click": {"hidden": click.get("hidden"), "close_ms": close_ms,
                          "toast": str(click.get("toast"))[:120],
                          "pending_at_sync": click.get("pendingAtSync")},
                "hidden_after_300ms": bool(st.get("hidden")),
                "pending_after_300ms": st.get("pending"),
                "close_ms": close_ms,
                "requests_after_click": len(after),
                "requests_with_mask_visible": sum(1 for x in after if not x.get("maskHidden")),
                "pending_at_sync": click.get("pendingAtSync"),
                "request_urls": [str(x.get("url"))[:80] for x in after[:4]],
            })
            if busy_mode == "cdp_latency":
                not_wait = (close_ms is not None and close_ms < BUSY_INJECT_LATENCY_MS / 2.0
                            and int(st.get("pending") or 0) >= 1)
                out["not_waiting_detail"] = (
                    f"关窗 {close_ms} ms 时响应尚未回来（注入延迟 {BUSY_INJECT_LATENCY_MS} ms；"
                    f"关窗后 300 ms 仍有 {st.get('pending')} 个在途请求）")
            else:
                not_wait = close_ms is not None and close_ms < BUSY_INJECT_LATENCY_MS / 2.0
                out["not_waiting_detail"] = (
                    f"关窗 {close_ms} ms < 注入延迟 {BUSY_INJECT_LATENCY_MS} ms 的一半"
                    f"（route 延迟模式下无在途计数）")
            out["not_waiting_for_response"] = bool(not_wait)
            return out
        finally:
            page.close()
            browser.close()


# ---------------------------------------------------------------------------
# 门入口
# ---------------------------------------------------------------------------

def preflight(base: str | None = None, settings=None) -> tuple[list[str], dict]:
    """前置检查：返回（逐项命名的问题列表, 诊断信息）。问题非空 ⇒ 整门 SKIP。"""
    base = (base or BASE_DEFAULT).rstrip("/")
    problems: list[str] = []
    diag: dict = {"base": base}
    pw = _playwright_problem(settings)
    svc = _service_problem(base)
    if pw:
        problems.append(pw)
    if svc:
        problems.append(svc)
    diag.update({"playwright_ok": pw is None, "service_ok": svc is None})
    return problems, diag


def run(*, settings=None, base: str | None = None, timeout_s: float = 180.0) -> dict:
    """跑一遍 G-UX。返回 `{pass, skipped, rc, checks, measure, skip_reason?, seconds}`。

    三档语义（与 `qa accept` 的 rc/pass 双校验一致）：
      pass → `pass=True, skipped=False, rc=0`
      fail → `pass=False, skipped=False, rc=1`
      skip → `pass=False, skipped=True, rc=3` + `skip_reason` 逐项点名
    """
    t0 = time.time()
    base = (base or BASE_DEFAULT).rstrip("/")
    if settings is None:
        try:
            from zjnote.config import load_settings
            settings = load_settings()
        except Exception:                                      # noqa: BLE001
            settings = None
    problems, diag = preflight(base, settings)
    checks: list[dict] = []
    if problems:
        # 前置不满足：启动预算不依赖 Chrome/服务，照样测（信息证据），但整门判 SKIP 点名。
        try:
            idle, busy = startup_budget()
            checks.extend(judge_startup(idle, busy))
        except Exception as e:                                 # noqa: BLE001
            checks.append({"name": "startup_error", "ok": False,
                           "detail": f"{type(e).__name__}: {e}"})
        skip_reason = ("；".join(problems)
                       + "；G-UX 需 Playwright Chromium + 当前代码版本服务 → 显式 SKIP 并点名，"
                         "不计通过证据（启动预算结果见 checks，不当作 pass）")
        return {"pass": False, "skipped": True, "rc": 3, "skip_reason": skip_reason,
                "checks": checks, "measure": diag, "seconds": round(time.time() - t0, 1)}
    try:
        idle, busy = startup_budget()
        checks.extend(judge_startup(idle, busy))
    except Exception as e:                                     # noqa: BLE001
        checks.append({"name": "startup_error", "ok": False,
                       "detail": f"{type(e).__name__}: {e}"})
    try:
        measure = measure_busy_close(base, settings)
    except Exception as e:                                     # noqa: BLE001
        measure = {"base": base, "error": f"{type(e).__name__}: {e}", "close_ms": None}
        checks.append({"name": "busy_close_measured", "ok": False,
                       "detail": f"忙时关窗量测失败：{measure['error']}"})
    checks.extend(judge_busy_close(measure))
    try:
        load1 = float(open("/proc/loadavg").read().split()[0])
    except Exception:                                          # noqa: BLE001
        load1 = None
    ok = all(bool(c.get("ok")) for c in checks) and bool(checks)
    return {"pass": bool(ok), "skipped": False, "rc": 0 if ok else 1,
            "checks": checks, "measure": measure, "load1": load1,
            "seconds": round(time.time() - t0, 1)}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="G-UX 门：忙时导入关窗 ≤1s + 启动预算")
    ap.add_argument("--base", default=None, help="服务地址（默认 ZJNOTE_SERVICE_BASE 或 8788）")
    ap.add_argument("--timeout", type=float, default=180.0)
    args = ap.parse_args(argv)
    r = run(base=args.base, timeout_s=args.timeout)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    if r.get("skipped"):
        print(f"[ux] SKIPPED（前置不满足）：{r.get('skip_reason')}")
        return 0
    return 0 if r.get("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
