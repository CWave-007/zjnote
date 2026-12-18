#!/usr/bin/env python3
"""cdp_shot.py —— 用 Chrome DevTools Protocol 做"真实渲染 + 断言 + 截图"。

比 `chrome --headless --screenshot` 可靠的地方：
  - 可以**等条件成立**（例如 `window.__readerDiag` 出现、翻译批次跑完）再截图；
  - 可以在页面里执行 JS 取值/断言（几何数据、DOM 计数），失败给非零退出码；
  - 可以抓 console 报错，不再"静默白屏"。

用法：
    python3 scripts/cdp_shot.py --url "http://127.0.0.1:8788/#reader?doc=..&page=2&debug=1" \
        --wait "window.__readerDiag && window.__readerDiag.spans >= 0" \
        --eval "JSON.stringify(window.__readerDiag)" \
        --out .work/shots/x.png [--width 1600 --height 1200 --timeout 60]

退出码：0 = 一切成功；2 = 等待超时；3 = 页面有 JS 报错；4 = 断言失败（--assert 非真）。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

CHROME = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_json(url: str, timeout: float = 25.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return json.loads(r.read().decode())
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"等待 {url} 超时")


class CDP:
    def __init__(self, ws_url: str):
        import websocket            # .pylibs 里的 websocket-client
        self.ws = websocket.create_connection(ws_url, timeout=180)
        self.id = 0
        self.console: list[str] = []

    def send(self, method: str, **params):
        self.id += 1
        self.ws.send(json.dumps({"id": self.id, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("method") == "Runtime.consoleAPICalled":
                args = msg["params"].get("args") or []
                self.console.append(" ".join(str(a.get("value", a.get("description", ""))) for a in args))
            if msg.get("method") == "Runtime.exceptionThrown":
                det = msg["params"].get("exceptionDetails") or {}
                self.console.append("EXCEPTION: " + str(det.get("text") or det.get("exception")))
            if msg.get("id") == self.id:
                if "error" in msg:
                    raise RuntimeError(f"{method} 失败: {msg['error']}")
                return msg.get("result", {})

    def eval(self, expr: str):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            raise RuntimeError(f"页面执行出错: {r['exceptionDetails'].get('text')}")
        return r.get("result", {}).get("value")

    def wait_js(self, expr: str, timeout: float = 60.0, interval: float = 0.4):
        t0 = time.time()
        last = None
        while time.time() - t0 < timeout:
            try:
                last = self.eval(f"(() => {{ try {{ return !!({expr}); }} catch(e) {{ return false; }} }})()")
            except Exception as e:
                last = str(e)
            if last is True:
                return True
            time.sleep(interval)
        raise TimeoutError(f"等待条件超时（最后结果：{last!r}）：{expr}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--wait", default="", help="等到该 JS 表达式为真再截图")
    ap.add_argument("--eval", dest="eval_js", default="", help="截图前后取值的 JS 表达式（结果打印为 JSON）")
    ap.add_argument("--assert", dest="assert_js", default="", help="断言表达式，必须为真，否则退出码 4")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=1200)
    ap.add_argument("--timeout", type=float, default=90)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)

    port = free_port()
    prof = Path(tempfile.mkdtemp(prefix="cdp-prof-"))
    # Chrome 需要 Windows 可写路径；WSL 的 /tmp 在 Windows 侧不可见 → 用工作区路径
    win_prof = Path("E:/Library/.work") / prof.name
    win_prof.mkdir(parents=True, exist_ok=True)
    args = [
        CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--no-first-run", "--no-default-browser-check",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={win_prof}",
        f"--window-size={a.width},{a.height}",
        "about:blank",
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ver = wait_json(f"http://127.0.0.1:{port}/json/version")
        tgt = wait_json(f"http://127.0.0.1:{port}/json/new?{urllib.request.quote(a.url, safe=':/?&=%#')}"
                        if False else f"http://127.0.0.1:{port}/json/list")
        page = None
        for t in tgt if isinstance(tgt, list) else [tgt]:
            if t.get("type") == "page":
                page = t
                break
        if page is None:
            raise RuntimeError("没有可用的 page target")
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        cdp.send("Emulation.setDeviceMetricsOverride", width=a.width, height=a.height,
                 deviceScaleFactor=1, mobile=False)
        cdp.send("Page.navigate", url=a.url)
        time.sleep(1.0)
        if a.wait:
            cdp.wait_js(a.wait, timeout=a.timeout)
        else:
            time.sleep(2.5)
        out: dict = {"url": a.url}
        if a.eval_js:
            out["eval"] = cdp.eval(a.eval_js)
        if a.assert_js:
            ok = cdp.eval(f"(() => {{ try {{ return !!({a.assert_js}); }} catch(e) {{ return String(e); }} }})()")
            out["assert"] = ok
        if a.out:
            shot = cdp.send("Page.captureScreenshot", format="png", captureBeyondViewport=False)
            data = base64.b64decode(shot["data"])
            p = ROOT / a.out
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            out["shot"] = str(p)
            out["bytes"] = len(data)
        errs = [c for c in cdp.console if "EXCEPTION" in c or "error" in c.lower()]
        if errs:
            out["console_errors"] = errs[:6]
        print(json.dumps(out, ensure_ascii=False, indent=1))
        if a.assert_js and out.get("assert") is not True:
            return 4
        if errs:
            return 3
        return 0
    except TimeoutError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 2
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=6)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if not a.keep:
            shutil.rmtree(win_prof, ignore_errors=True)
            shutil.rmtree(prof, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
