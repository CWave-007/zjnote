#!/usr/bin/env python3
"""R52 真实时钟测量的浏览器端采集器。

工作方式：
  1. 页面在 `?perf=1#papers` 下自动翻 4 页，用 `performance.now()`（真实时钟）记录每次
     "点击 → 列表更新完成"的毫秒数，并 POST 到 `/api/v1/diag/client-perf`；
  2. 本脚本启动**无头 Windows Chrome**（不带 --virtual-time-budget，避免假时钟），
     轮询诊断端点直到拿到结果，然后按 profile 标记精确结束该 Chrome 进程；
  3. 输出 JSON（initial/p50/p95/max/samples/api）。

前置：服务以 `ZJNOTE_DIAG=1` 启动（否则端点 404，本脚本会明确报错）。
用法：python3 scripts/r52_perf_browser.py [--out ...] [--timeout 60] [--url ...]
"""
from __future__ import annotations
import argparse, json, subprocess, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.qa import chromepath  # noqa: E402

CHROME = chromepath.chrome_bin()
PROF_WIN = r"E:\Library\.work\r52\perf-prof"
PROF_WSL = Path("<repo>/.work/r52/perf-prof")
BASE = "http://127.0.0.1:8788"  # 可被 --url/--port 覆盖


_BASE = BASE


def _get(path: str):
    with urllib.request.urlopen(_BASE + path, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def _kill_chrome() -> None:
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'chrome.exe' -and "
          "$_.CommandLine -like '*perf-prof*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    subprocess.run(["/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
                    "-NoProfile", "-Command", ps], capture_output=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=".work/r52/perf-idle.json")
    ap.add_argument("--url", default="")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--timeout", type=int, default=90)
    a = ap.parse_args()
    global _BASE
    _BASE = f"http://127.0.0.1:{a.port}"
    if not a.url:
        a.url = _BASE + "/?perf=1#papers"
    try:
        before = _get("/api/v1/diag/client-perf")
    except Exception as e:
        print(json.dumps({"error": "diag endpoint unavailable（用 ZJNOTE_DIAG=1 重启服务）",
                          "detail": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 2
    PROF_WSL.mkdir(parents=True, exist_ok=True)
    args = [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--disable-background-networking",
            f"--user-data-dir={PROF_WIN}", "--window-size=1440,900", a.url]
    t0 = time.time()
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    data = None
    try:
        while time.time() - t0 < a.timeout:
            time.sleep(2)
            try:
                cur = _get("/api/v1/diag/client-perf")
            except Exception:
                continue
            if cur.get("latest") and cur["updated_at"] != (before or {}).get("updated_at"):
                data = cur["latest"]
                break
    finally:
        _kill_chrome()
        try:
            proc.terminate()
        except Exception:
            pass
    if not data:
        print(json.dumps({"error": "no client-perf payload", "waited_s": round(time.time() - t0, 1)},
                         ensure_ascii=False))
        return 1
    s = sorted(data.get("samples") or [])

    def pct(p):
        return None if not s else s[min(len(s) - 1, max(0, int(round((p / 100) * (len(s) - 1)))))]
    _api = sorted(data.get("api") or [])

    def _apct(p):
        return None if not _api else _api[min(len(_api) - 1, max(0, int(round((p / 100) * (len(_api) - 1)))))]
    out = {"initial_ms": data.get("initial_ms"), "samples_ms": data.get("samples"),
           "api_ms": data.get("api"), "api_p50": _apct(50), "api_p95": _apct(95),
           "p50": pct(50), "p95": pct(95),
           "max": max(s) if s else None, "wall_s": round(time.time() - t0, 1)}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("initial_ms", "p50", "p95", "max", "samples_ms")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
